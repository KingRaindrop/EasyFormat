"""Single-write, serial H.264 MP4 conversion.

Each FFmpeg child sends an independently decodable fragmented MP4 to a
bounded writer. Only its sample bytes are referenced by the
final flat-MP4 index. Intermediate headers and commit slots are unreferenced
padding within mdat. The caller still probes and verifies before publishing.
"""
from __future__ import annotations

import hashlib
import os
import struct
import time
from contextlib import suppress
from dataclasses import replace
from pathlib import Path

from . import segments
from .model import CoreError
from .mp4_audio import read_source
from .mp4_flat import build_moov
from .mp4_fragments import parse_part
from .resume import _plain
from .video_sink import fragment_sink

# A commit binds the encoded byte range to its frame range. Cached audio
# bytes must match the corresponding chunks of the rechecked original.
_SLOT = struct.Struct(">QQII32s")
_MDAT = struct.Struct(">I4sQ")
_MAX_PART = 8 * 1024**3


def _write(file, raw):
    if file.write(raw) != len(raw):
        raise OSError("Incomplete MP4 write")


def _digest(src, first, end, start, limit, cancel, dst=None):
    value = hashlib.sha256(struct.pack(">II", first, end))
    src.seek(start)
    left = limit - start
    while left > 0:
        segments._cancelled(cancel)
        block = src.read(min(left, 1024 * 1024))
        if not block:
            raise ValueError("Short checkpoint")
        value.update(block)
        if dst is not None:
            try:
                _write(dst, block)
            except OSError as exc:
                # A full destination is not evidence of a damaged checkpoint.
                raise CoreError("IO_FAILED", "无法读取、写入或发布文件。", detail=str(exc)) from exc
        left -= len(block)
    return value.digest()


def _recover(candidates, part, file, slots, count, cancel):
    """Never write through an old path. A bad slot does not invalidate its neighbours."""
    here = file.tell()
    for path in candidates:
        segments._cancelled(cancel)
        try:
            with path.open("rb", buffering=0) as old:
                info = os.fstat(old.fileno())
                if not os.path.samestat(info, _plain(path)):
                    continue
                old.seek(slots + part.number * _SLOT.size)
                start, limit, first, end, checksum = _SLOT.unpack(old.read(_SLOT.size))
                if ((first, end) != (part.first, part.end) or
                        not slots + count * _SLOT.size <= start < limit <= info.st_size
                        or limit - start > _MAX_PART):
                    continue
                digest = _digest(old, first, end, start, limit, cancel, file)
                if checksum == digest:
                    return digest
        except (ValueError, struct.error, OSError):
            pass
        file.seek(here)
        file.truncate()
    return None


def _audio(src, file, chunks, offsets, until, cancel, *, verify=False):
    # Small reads from interleaved AAC. Coalesce writes without caching the
    # track or forcing one disk write for every compressed audio packet.
    buffer = bytearray()
    pos = file.tell()
    def flush():
        if verify:
            cached = file.read(len(buffer))
            if not buffer.startswith(cached):
                raise ValueError("Checkpoint AAC differs from source")
            if len(cached) < len(buffer):
                raise EOFError("Unfinished checkpoint AAC")
        else:
            _write(file, buffer)
        buffer.clear()

    while len(offsets) < len(chunks):
        start, size, time = chunks[len(offsets)]
        if time >= until:
            break
        if not len(offsets) % 128:
            segments._cancelled(cancel)
        src.seek(start)
        data = src.read(size)
        if len(data) != size:
            raise ValueError("Truncated AAC")
        offsets.append(pos)
        pos += size
        buffer.extend(data)
        if len(buffer) >= 256 * 1024:
            flush()
    if buffer:
        flush()


def _prefix(file, media, source, layout, cancel, notify, checks):
    """Validate every committed byte before modifying an interrupted file."""
    notify({"out_time_us": "0", "_stage": "正在核验已保存的分段"})
    mdat = file.tell()
    size = os.fstat(file.fileno()).st_size
    if file.read(_MDAT.size) != _MDAT.pack(1, b"mdat", 0):
        raise ValueError("Already finalized")
    slots = [file.read(_SLOT.size) for _ in layout.parts]
    while slots and slots[-1] == bytes(_SLOT.size):
        slots.pop()
    if not slots:
        raise ValueError("No committed parts")
    kept, offsets = [], []
    duration = media.duration or float(layout.frames / layout.fps)
    with media.source.open("rb", buffering=0) as src:
        for part, raw in zip(layout.parts, slots):
            segments._cancelled(cancel)
            start, limit, first, end, checksum = _SLOT.unpack(raw)
            if (start != file.tell() or (first, end) != (part.first, part.end)
                    or not 0 < limit - start <= _MAX_PART or limit > size
                    or _digest(file, first, end, start, limit, cancel) != checksum):
                raise ValueError("Invalid checkpoint range")
            index = parse_part(file, start, limit, layout.fps, end - first)
            file.seek(limit)
            before = len(offsets)
            until = float(end / layout.fps) if end < layout.frames else float("inf")
            try:
                _audio(src, file, source.chunks, offsets, until, cancel, verify=True)
            except EOFError:
                # Commits precede audio. A cancellation at the last committed
                # frame may leave that part's AAC missing or half written.
                if len(kept) + 1 != len(slots):
                    raise ValueError("Missing intermediate AAC") from None
                del offsets[before:]
                file.seek(limit)
            kept.append((limit, index, checksum, file.tell()))
            checks.saved = checks.reused = len(kept)
            notify({"out_time_us": str(int(950_000 * duration * end / layout.frames)),
                    "total_size": str(file.tell()), "_stage": "正在核验已保存的分段"})
            segments._cancelled(cancel)
    file.seek(mdat)
    return kept, offsets


def _open_prefix(store, previous, media, source, layout, cancel, progress, checks):
    if len(previous) != 1:
        return None, None
    file = store.reopen_append(previous[0], source.ftyp)
    if file is None:
        return None, None
    try:
        prefix = _prefix(file, media, source, layout, cancel, progress, checks)
        store.guard_append(previous[0], file)
        return file, prefix
    except (OSError, ValueError, OverflowError, struct.error):
        file.close()
        checks.saved = checks.reused = 0
        return None, None  # Rebuild a new file and salvage individual valid slots.
    except BaseException:
        file.close()
        raise


def _encode(head, media, track, layout, part, file, progress, run, cancel, heartbeat):
    args = segments._part_args(head, media, track, layout, part, Path("."))
    # The encoder and trim arguments are identical to a conventional segment.
    # FFmpeg sees a non-seekable sink and cannot overwrite a previous segment.
    args[args.index("-progress") + 1] = "pipe:2"
    args[-3:] = ["-movflags", "+frag_keyframe+empty_moov+default_base_moof+skip_trailer",
                 "-f", "mp4", "pipe:1"]
    length = part.end - part.first
    frames = 0
    start = file.tell()

    def update(block):
        nonlocal frames
        n = block.get("frame", "").strip()
        if n.isdecimal():
            frames = min(length, int(n))
        progress(part.first + frames, start + max(0, int(block["total_size"]))
                 if block.get("total_size", "").isdecimal() else start)

    with fragment_sink(file, part.first, part.end) as (writer, checksum):
        run(args, cancel, update, media_file=writer, heartbeat=heartbeat)
    if frames != length:
        raise ValueError("Incomplete fragment")
    return checksum.digest()


def _assemble(head, media, track, layout, file, source, previous, cancel, run, notify, checks, live,
              *, prefix=None):
    count = len(layout.parts)
    duration = media.duration or float(layout.frames / layout.fps)
    mdat = file.tell()
    slots = mdat + _MDAT.size
    if prefix:
        kept, offsets = prefix
        file.seek(slots + count * _SLOT.size)
    else:
        kept, offsets = [], []
        _write(file, _MDAT.pack(1, b"mdat", 0) + bytes(count * _SLOT.size))
    parts = []
    gaps = [(slots, file.tell())]
    if live:
        # Preserve the worker budget's origin locally, as in encode_parts.
        track = replace(track, video_cpu_auto=True)
        live.begin()
        live.parts = count
    started = time.monotonic()
    resumed = 0
    if previous and not kept:
        notify({"out_time_us": "0", "_stage": "正在核验已保存的分段"})

    def progress(frames, size):
        seconds = (frames - resumed) / float(layout.fps)
        notify({"out_time_us": str(int(950_000 * duration * frames / layout.frames)),
                "total_size": str(size),
                "speed": f"{seconds / max(time.monotonic() - started, 0.01):.2f}x" if seconds else "",
                "_stage": f"分段编码 · 已完成 {checks.saved}/{count} 段"})

    with media.source.open("rb", buffering=0) as src:
        for part in layout.parts:
            segments._cancelled(cancel)
            start = file.tell()
            existing = part.number < len(kept)
            if existing:
                limit, index, digest, audio_end = kept[part.number]
            elif kept:
                checks.store.guard_append(previous[0], file)
                digest = None
            else:
                digest = _recover(previous, part, file, slots, count, cancel)
            if live:
                live.pending = part.number + 1 < count
            reused = digest is not None
            if not reused:
                if live:
                    live.active = 1
                try:
                    digest = _encode(head, media, track, layout, part, file, progress, run, cancel,
                                     live.poll if live else None)
                finally:
                    if live:
                        live.active = 0
            if not existing:
                limit = file.seek(0, os.SEEK_END)
                if not 0 < limit - start <= _MAX_PART:
                    raise ValueError("Unsupported part length")
                index = parse_part(file, start, limit, layout.fps, part.end - part.first)
            if parts and (index.stsd != parts[0].stsd or index.cts[0] != parts[0].cts[0]):
                raise ValueError("Encoder configuration changed")
            if reused:
                if not existing:
                    checks.reused += 1
                resumed += part.end - part.first
            # Record exactly which ranges should NOT be referenced by the
            # final index. No unaccounted gap or extra byte is accepted.
            pos, used = start, 0
            for at, size in index.chunks:
                gaps.append((pos, at))
                pos = at + sum(index.sizes[used:used+size])
                used += size
            if pos != limit:
                raise ValueError("Unexpected fragment trailer")
            parts.append(index)
            if existing:
                file.seek(audio_end)
            else:
                if kept:
                    checks.store.guard_append(previous[0], file)
                file.seek(slots + part.number * _SLOT.size)
                _write(file, _SLOT.pack(start, limit, part.first, part.end, digest))
                file.seek(limit)
                checks.saved += 1
                progress(part.end, limit)
            segments._cancelled(cancel)
            if checks.measure_part is not None:
                checks.measure_part(part.end, sum(index.sizes), source.chunks)
            if existing and part.number + 1 < len(kept):
                continue
            if kept:
                # An open handle prevents replacement on Windows, but the link
                # count can still change while the progress callback is running.
                info = checks.store.guard_append(previous[0], file)
                if existing and info.st_size > audio_end:
                    file.truncate()  # Drop only the uncommitted tail.
            until = float(part.end / layout.fps) if part.end < layout.frames else float("inf")
            _audio(src, file, source.chunks, offsets, until, cancel)

    notify({"out_time_us": str(int(duration * 960_000)), "_stage": "合并分段与原始轨道"})
    segments._cancelled(cancel)
    end = file.tell()
    movie = build_moov(source, parts, offsets, layout.fps)
    # Keep the unsealed checkpoint appendable if cancelled during indexing.
    segments._cancelled(cancel)
    if kept:
        checks.store.guard_append(previous[0], file)
    file.seek(mdat)
    _write(file, _MDAT.pack(1, b"mdat", end - mdat))
    file.seek(end)
    _write(file, movie)
    return replace(layout, padding=tuple(gaps))


def _retain_progress(store, previous, cache, slots, count, checks):
    """Keep earlier work when cancelled during restore."""
    if cache in previous:
        return  # An in-place restore must retain the original cache.
    if checks.saved == checks.reused:
        # No new encoded frames, including cancellation during the first part.
        store.drop_append(cache)
        return
    for path in previous:
        with suppress(OSError):
            with path.open("rb", buffering=0) as old:
                if not os.path.samestat(os.fstat(old.fileno()), _plain(path)):
                    continue
                old.seek(slots + checks.saved * _SLOT.size)
                remaining = old.read((count - checks.saved) * _SLOT.size)
            if not any(remaining):
                store.drop_append(path)


def _stage(cache, identity, path, cancel):
    """Keep checkpoints until validation, even on volumes without hard links."""
    if not os.path.samestat(identity, _plain(cache)):
        raise ValueError("Changed append file")
    try:
        os.link(cache, path)
    except FileExistsError:
        raise
    except OSError:
        # A non-linkable volume needs one extra copy, never another encode.
        with cache.open("rb") as src:
            if not os.path.samestat(identity, os.fstat(src.fileno())):
                raise ValueError("Changed append file")
            with path.open("xb") as dst:
                while data := src.read(1024 * 1024):
                    segments._cancelled(cancel)
                    _write(dst, data)
    else:
        if not os.path.samestat(identity, _plain(path)):
            raise ValueError("Changed output link")


def try_append(head, media, spec, layout, path, cancel, run, progress, checks, live):
    """Return None to use the original segment writer, including all legacy checkpoints."""
    if (spec.format != "mp4" or len(spec.tracks) != 2 or layout.output != 0
            or layout.offset or layout.frames > 262144 or not layout.serial or not layout.indexed):
        return None
    track, audio = spec.tracks
    original = media.streams[0]
    if (track.index != 0 or track.encoder not in ("libx264", "h264_nvenc", "h264_qsv", "h264_amf")
            or audio.index != 1 or audio.kind != "audio" or audio.encoder or audio.output_codec != "aac"
            or track.video_width or track.video_height or track.video_fps
            or original.sample_aspect_ratio != "1:1" or original.pix_fmt != "yuv420p"
            or original.field_order not in ("progressive", None, "unknown")):
        return None
    store = checks.store
    variant = "cpu" if not layout.gpu else ("hybrid" if layout.gpu.reason else "gpu")
    checks.select(spec, layout.frames, layout.fps, variant, len(layout.parts))
    if not checks.enabled or checks.ranges():
        return None

    cache = None
    try:
        source = read_source(media)
        previous = store.append_paths()
        file, prefix = _open_prefix(store, previous, media, source, layout, cancel, progress, checks)
        if file is None:
            cache, file = store.new_append(source.ftyp)
        else:
            cache = previous[0]
        with file:
            identity = os.fstat(file.fileno())
            slots = file.tell() + _MDAT.size
            joined = _assemble(head, media, track, layout, file, source, previous,
                               cancel, run, progress, checks, live, prefix=prefix)
            store.seal_append(cache, file, source.ftyp)
        segments._cancelled(cancel)
        _stage(cache, identity, path, cancel)
        progress({"out_time_us": str(int(990_000 * (media.duration or 0))),
                  "_stage": "检查接缝与视频帧数"})
        return joined
    except CoreError as exc:
        if exc.code != "FFMPEG_FAILED":
            if cache is not None:
                _retain_progress(store, previous, cache, slots, len(layout.parts), checks)
            raise
    except OSError:
        if cache is not None and checks.saved:
            _retain_progress(store, previous, cache, slots, len(layout.parts), checks)
            raise
    except (ValueError, struct.error, OverflowError):
        pass
    if cache is not None:
        _retain_progress(store, previous, cache, slots, len(layout.parts), checks)
    return None
