"""Strict index-only equivalent of the MP4 packet timeline check.

Accept only flat, self-contained, zero-start CFR video with an optional AAC
track. Unknown boxes or ambiguous timestamps defer to the normal ffprobe scan.
"""
from __future__ import annotations

import heapq
import os
import stat
import struct
import threading
from fractions import Fraction

from .model import CoreError, MediaInfo, SourceStamp, Stream

_MAX_MOOV = 16 * 1024 * 1024
_MAX_SAMPLES = 1_000_000
_CODECS = {"h264": (b"avc1",), "hevc": (b"hvc1", b"hev1"), "aac": (b"mp4a",)}


def _require(ok) -> None:
    if not ok:
        raise ValueError("Unsupported MP4 index")


def _check(cancel) -> None:
    if cancel is not None and cancel.is_set():
        raise CoreError("CANCELLED", "任务已取消。")


def _movie(file, size: int, cancel):
    """Skip media bytes, including 64-bit mdat boxes. Never map the whole file."""
    seen = set()
    while file.tell() < size:
        _check(cancel)
        length, tag = struct.unpack(">I4s", file.read(8))
        _require(tag in (b"ftyp", b"free", b"moov", b"mdat") and tag not in seen)
        _require(seen or tag == b"ftyp")
        seen.add(tag)
        if length == 1 and tag == b"mdat":
            length = struct.unpack(">Q", file.read(8))[0] - 8
        end = file.tell() + length - 8
        _require(file.tell() <= end <= size)
        if tag == b"ftyp":
            _require(16 <= length <= 256 and not length % 4)
            _require(file.read(4) in (b"isom", b"iso2", b"mp41", b"mp42"))
        elif tag == b"moov":
            _require(8 < length <= _MAX_MOOV)
            movie = memoryview(file.read(length - 8))
            _require(len(movie) == length - 8)
        elif tag == b"mdat":
            data = file.tell(), end
        file.seek(end)
    _require({b"moov", b"mdat"} <= seen)
    return movie, data


def _boxes(data: memoryview, allowed: bytes, tracks=None) -> dict:
    result = {}
    pos = 0
    tags = allowed.split()
    while pos < len(data):
        length, name = struct.unpack_from(">I4s", data, pos)
        _require(length >= 8 and pos + length <= len(data))
        body = data[pos + 8:pos + length]
        if name == b"trak" and tracks is not None:
            _require(len(tracks) < 2)
            tracks.append(body)
        else:
            _require(name in tags and name not in result)
            result[name] = body
        pos += length
    return result


def _table(data, fmt):
    flags, count = struct.unpack_from(">II", data)
    _require(not flags and 0 < count <= _MAX_SAMPLES and len(data) == 8 + count * struct.calcsize(fmt))
    return struct.iter_unpack(fmt, data[8:])


def _track(data, stream):
    track = _boxes(data, b"tkhd edts mdia")
    mdia = _boxes(track[b"mdia"], b"mdhd hdlr minf")
    video = stream.kind == "video"
    _require(mdia[b"hdlr"][8:12] == (b"vide" if video else b"soun"))
    info = _boxes(mdia[b"minf"], b"vmhd smhd dinf stbl")
    _require((b"vmhd" in info) == video and (b"smhd" in info) != video)
    ref = _boxes(info[b"dinf"], b"dref")[b"dref"]
    _require(ref == struct.pack(">III4sI", 0, 1, 12, b"url ", 1))  # Self-contained.
    tables = _boxes(info[b"stbl"], b"stsd stts stsc stsz stco co64 " +
                    (b"stss ctts sdtp" if video else b"sgpd sbgp"))
    sd = tables[b"stsd"]
    flags, count, size, tag = struct.unpack_from(">III4s", sd)
    _require(not flags and count == 1 and size == len(sd) - 8 and tag in _CODECS[stream.codec])
    _require(tag.decode("ascii") == stream.codec_tag and sd[16:24] == b"\0" * 7 + b"\1")
    if video:
        _require(struct.unpack_from(">HH", sd, 40) == (stream.width, stream.height))
        desc = _boxes(sd[94:], b"avcC hvcC pasp btrt colr fiel")
        conf = desc[b"avcC" if tag == b"avc1" else b"hvcC"]
        _require(len(conf) >= (7 if tag == b"avc1" else 23) and conf[0] == 1)
        _require((conf[4 if tag == b"avc1" else 21] & 3) == 3)  # Four-byte NAL lengths.
    else:
        _require(b"esds" in _boxes(sd[44:], b"esds btrt"))
        for name in (b"sgpd", b"sbgp"):
            if name in tables:
                _require(tables[name][4:8] == b"roll")
    return track, mdia[b"mdhd"], tables


def _chunks(tables, stream, cancel):
    """Generate chunk extents in file order, expanding only bounded sample sizes."""
    sizes = tables[b"stsz"]
    flags, fixed, count = struct.unpack_from(">III", sizes)
    _require(not flags and not fixed and count == stream.nb_frames and 0 < count <= _MAX_SAMPLES)
    _require(len(sizes) == 12 + 4 * count)
    lengths = struct.iter_unpack(">I", sizes[12:])
    _require((b"co64" in tables) != (b"stco" in tables))
    offsets = (_table(tables[b"co64"], ">Q") if b"co64" in tables else _table(tables[b"stco"], ">I"))
    runs = _table(tables[b"stsc"], ">III")
    change = next(runs)
    used = previous = 0
    minimum = 6 if stream.kind == "video" else 1
    for number, (offset,) in enumerate(offsets, 1):
        if change and number == change[0]:
            _, per_chunk, description = change
            _require(per_chunk and description == 1)
            change = next(runs, None)
            _require(not change or change[0] > number)
        elif number == 1:
            raise ValueError("Missing first chunk")
        _require(offset >= previous and used + per_chunk <= count)
        end = offset
        for _ in range(per_chunk):
            if not used % 2048:
                _check(cancel)
            length, = next(lengths)
            _require(length >= minimum)
            end += length
            used += 1
        previous = end
        yield offset, end
    _require(change is None and used == count)


def _timeline(mvhd, track, mdhd, tables, stream, fps, cuts, cancel):
    """Only one full-length, unit-speed edit is understood. All times are ticks."""
    tkhd = track[b"tkhd"]
    _require(len(mvhd) == 100 and len(mdhd) == 24 and len(tkhd) == 84)
    _require(mvhd[:4] == mdhd[:4] == b"\0" * 4 and tkhd[:4] == b"\0\0\0\3")
    movie_scale, movie_duration = struct.unpack_from(">II", mvhd, 12)
    scale, duration = struct.unpack_from(">II", mdhd, 12)
    track_duration, = struct.unpack_from(">I", tkhd, 20)
    _require(movie_scale and scale and 0 < track_duration <= movie_duration)
    _require(len(tables[b"stts"]) == 16)  # One decode-time delta for every sample.
    count, delta = next(_table(tables[b"stts"], ">II"))
    _require(delta and count == stream.nb_frames and count * delta == duration)
    _require(Fraction(scale, delta) == fps and stream.start_time == 0)
    _require(stream.avg_frame_rate == float(fps) and stream.r_frame_rate == float(fps))
    _require(stream.duration is not None and abs(stream.duration - duration / scale) <= 0.000001)
    _require(track_duration == (duration * movie_scale + scale - 1) // scale)
    start = 0
    if b"edts" in track:
        edits = _boxes(track[b"edts"], b"elst")[b"elst"]
        flags, entries, length, start, speed = struct.unpack(">IIIiI", edits)
        _require(not flags and entries == 1 and length == track_duration and start >= 0 and speed == 65536)

    # stss uses one-based decode indices. Compare the requested joins against
    # presentation indices after applying ctts and the edit, including B frames.
    syncs = _table(tables[b"stss"], ">I")
    sync, = next(syncs)
    _require(sync == 1)
    offsets = _table(tables[b"ctts"], ">II") if b"ctts" in tables else ((count, 0),)
    dependencies = tables.get(b"sdtp")
    if dependencies is not None:
        _require(len(dependencies) == count + 4 and dependencies[:4] == b"\0" * 4)
    pending = set()
    decoded = expected = joins = 0
    for amount, offset in offsets:
        _require(0 < amount <= count - decoded and offset < 2**28)
        shift, remainder = divmod(offset - start, delta)
        _require(not remainder)
        for _ in range(amount):
            if not decoded % 2048:
                _check(cancel)
            frame = decoded + shift
            _require(expected <= frame < count and frame <= expected + 1024 and frame not in pending)
            _require(decoded or frame == 0)
            decoded += 1
            if frame in cuts:
                _require(decoded == sync)
                joins += 1
            if dependencies is not None:
                flags = dependencies[decoded + 3]
                _require(flags == 0x20 if decoded == sync else flags in (0x10, 0x18))
            if decoded == sync:
                # A sync sample with leading pictures across a GOP boundary
                # cannot be used as a simple random-access starting point.
                # Keep the packet scanner and preroll for such open GOPs.
                _require(frame == expected and not pending)
                sync, = next(syncs, (None,))
                _require(sync is None or decoded < sync <= count)
            if frame == expected:
                expected += 1
                while expected in pending:
                    pending.remove(expected)
                    expected += 1
            else:
                pending.add(frame)
    _require(decoded == expected == count and not sync and joins == len(cuts))
    return count


def scan_index(media: MediaInfo, stream: Stream, fps: Fraction, cancel: threading.Event | None,
               cuts: frozenset[int], *, padding: tuple[tuple[int, int], ...] = ()) -> int | None:
    """Return the exact packet count or request a full ffprobe scan."""
    _check(cancel)
    try:
        _require("mp4" in media.format_names and media.source.suffix.lower() == ".mp4")
        _require(1 <= len(media.streams) <= 2 and stream.kind == "video" and not stream.attached_pic)
        _require(stream.codec in ("h264", "hevc") and 1 <= fps <= 240)
        # stts can describe a very long video in just one row. Enforce
        # the sample bound before expanding timestamps or reading moov.
        _require(all(s.nb_frames is not None and 0 < s.nb_frames <= _MAX_SAMPLES for s in media.streams))
        _require(stream in media.streams and all(s == stream or (s.kind == "audio" and s.codec == "aac")
                                               for s in media.streams))
        with media.source.open("rb", buffering=0) as file:
            info = os.fstat(file.fileno())
            _require(stat.S_ISREG(info.st_mode) and media.stamp == SourceStamp(info.st_size, info.st_mtime_ns))
            data, (pos, end) = _movie(file, info.st_size, cancel)
            tracks = []
            movie = _boxes(data, b"mvhd udta", tracks)
            _require(len(tracks) == len(media.streams))
            chunks = []
            for index, (raw, s) in enumerate(zip(tracks, media.streams)):
                _require(index == s.index)
                track, mdhd, tables = _track(raw, s)
                if s == stream:
                    frames = _timeline(movie[b"mvhd"], track, mdhd, tables, s, fps, cuts, cancel)
                chunks.append(_chunks(tables, s, cancel))
            # Interleaving must account for every byte in mdat exactly once.
            # Only in-process output verification can supply a list of known
            # fragment headers. Source files still need exact sample coverage.
            if padding:
                chunks.append(iter(padding))
            for first, last in heapq.merge(*chunks):
                _require(first == pos and pos < last <= end)
                pos = last
            after = media.source.stat()
            _require(pos == end and os.path.samestat(info, after))
            _require(media.stamp == SourceStamp(after.st_size, after.st_mtime_ns))
            _check(cancel)
            return frames
    except (OSError, ValueError, KeyError, struct.error):
        _check(cancel)
        return None
