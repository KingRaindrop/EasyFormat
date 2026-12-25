"""Build a flat movie index over append-only AVC parts and relocated AAC chunks."""
from __future__ import annotations

import struct
from fractions import Fraction

from .model import Stream
from .mp4_audio import SourceInfo, _box, relocate_audio
from .mp4_fragments import VideoPart, _avcc
from .mp4_timeline import _MAX_MOOV, _MAX_SAMPLES, _boxes, _require, _table, _timeline, _track

_MAX_PARTS = 1024
_MAX_VIDEO_CHUNKS = 262_144


def _packed(name, body, stride):
    """A version-zero full box with an entry count and fixed-size records."""
    return _box(name, struct.pack(">II", 0, len(body) // stride) + body)


def _video_tables(parts, offsets, audio_chunks, first_byte, delta, scale):
    """Rebase sample numbers and clock ticks, never the absolute payload offsets."""
    desc = parts[0].stsd
    delay = parts[0].cts[0]
    _require(0 <= delay <= 16 * delta and delay % delta == 0)
    _require(0 < len(desc) <= 65536)
    description = _boxes(memoryview(desc)[94:], b"avcC pasp btrt colr")
    _avcc(description[b"avcC"])
    if b"pasp" in description:
        _require(struct.unpack(">II", description[b"pasp"]) == (1, 1))

    sizes, shifts, syncs, runs, positions = (bytearray() for _ in range(5))
    wide = parts[-1].chunks[-1][0] >= 1 << 32
    offset_type = ">Q" if wide else ">I"
    previous_end, audio_index = first_byte, 0
    samples = chunks = previous_count = repeated = 0
    last = None
    for part in parts:
        _require(part.stsd == desc and part.cts[0] == delay)
        _require((part.width, part.height) == (parts[0].width, parts[0].height))
        _require(len(part.cts) == len(part.sizes) and len(part.sync) == len(part.chunks) > 0)
        used = 0
        for (offset, count), key in zip(part.chunks, part.sync):
            _require(type(offset) is int and offset >= previous_end and key == used + 1)
            _require(type(count) is int and 0 < count <= len(part.sizes) - used)
            chunks += 1
            positions.extend(struct.pack(offset_type, offset))
            syncs.extend(struct.pack(">I", samples + key))
            if count != previous_count:
                runs.extend(struct.pack(">III", chunks, count, 1))
                previous_count = count

            end = offset
            for i in range(used, used + count):
                size, shift = part.sizes[i], part.cts[i]
                _require(type(size) is int and size >= 6)
                _require(type(shift) is int and 0 <= shift < 1 << 28 and shift % delta == 0)
                end += size
                sizes.extend(struct.pack(">I", size))
                if shift != last:
                    if repeated:
                        shifts.extend(struct.pack(">II", repeated, last * scale))
                    last, repeated = shift, 0
                repeated += 1
            used += count
            _require(end < 1 << 64)
            # Extra bytes between payloads belong to fragment headers. No
            # video sample may reference audio bytes or a preceding chunk.
            while audio_index < len(offsets) and offsets[audio_index] < end:
                _require(offsets[audio_index] + audio_chunks[audio_index][1] <= offset)
                audio_index += 1
            previous_end = end
        _require(used == len(part.sizes))
        samples += used
    shifts.extend(struct.pack(">II", repeated, last * scale))
    return b"".join((
        _box(b"stsd", desc),
        _box(b"stts", struct.pack(">4I", 0, 1, samples, delta * scale)),
        _packed(b"stss", syncs, 4),
        _packed(b"ctts", shifts, 8),
        _packed(b"stsc", runs, 12),
        _box(b"stsz", struct.pack(">III", 0, 0, samples) + sizes),
        _packed(b"co64" if wide else b"stco", positions, 8 if wide else 4),
    ))


def build_moov(source: SourceInfo, parts: list[VideoPart], offsets: list[int], fps: Fraction) -> bytes:
    """Return one complete moov box or raise ValueError for the FFmpeg fallback."""
    try:
        _require(isinstance(fps, Fraction) and 1 <= fps <= 240)
        _require(0 < len(parts) <= _MAX_PARTS and len(source.mvhd) == 100)
        _require(len(source.video_trak) <= _MAX_MOOV and len(source.udta) <= 65544)
        _require(len(offsets) == len(source.chunks) > 0 and offsets[0] >= len(source.ftyp) + 8)
        count = sum(len(part.sizes) for part in parts)
        _require(0 < count <= _MAX_SAMPLES and sum(len(p.chunks) for p in parts) <= _MAX_VIDEO_CHUNKS)
        width, height = parts[0].width, parts[0].height
        _require(0 < width <= 65535 and 0 < height <= 65535)
        video = Stream(0, "video", "h264", codec_tag="avc1", width=width, height=height,
                       nb_frames=count, start_time=0, duration=float(count / fps),
                       avg_frame_rate=float(fps), r_frame_rate=float(fps))
        track, mdhd, old = _track(memoryview(source.video_trak), video)
        tkhd = track[b"tkhd"]
        _require(len(tkhd) == 84 and struct.unpack_from(">I", tkhd, 12)[0] == 1)
        _require(struct.unpack_from(">II", tkhd, 76) == (width << 16, height << 16))
        movie_duration, = struct.unpack_from(">I", tkhd, 20)
        # mdhd and stts count media ticks. Preserve that clock, which may
        # be a multiple of the fragments' timescale even for integer fps.
        timescale, duration = struct.unpack_from(">II", mdhd, 12)
        factor, remainder = divmod(timescale, fps.numerator)
        _require(factor > 0 and not remainder and duration == count * fps.denominator * factor)
        _require(len(old[b"stts"]) == 16 and next(_table(old[b"stts"], ">II")) == (count, fps.denominator * factor))
        mdia = _boxes(track[b"mdia"], b"mdhd hdlr minf")
        info = _boxes(mdia[b"minf"], b"vmhd dinf stbl")
        audio = relocate_audio(source.audio_trak, offsets)
        tables = _video_tables(parts, offsets, source.chunks, len(source.ftyp) + 8, fps.denominator, factor)
        # elst uses movie ticks for segment_duration, media ticks for media_time.
        edit = _box(b"elst", struct.pack(">IIIiI", 0, 1, movie_duration, parts[0].cts[0] * factor, 65536))
        minf = _box(b"vmhd", info[b"vmhd"]) + _box(b"dinf", info[b"dinf"]) + _box(b"stbl", tables)
        media = _box(b"mdhd", mdhd) + _box(b"hdlr", mdia[b"hdlr"]) + _box(b"minf", minf)
        visual = _box(b"tkhd", tkhd) + _box(b"edts", edit) + _box(b"mdia", media)
        _require(132 + len(visual) + len(audio) + len(source.udta) <= _MAX_MOOV)
        # Verify every presentation timestamp and closed sync boundary in
        # the rebuilt tables before the caller appends any of the index.
        rebuilt, clock, tables = _track(memoryview(visual), video)
        _timeline(source.mvhd, rebuilt, clock, tables, video, fps, frozenset(), None)
        return _box(b"moov", _box(b"mvhd", source.mvhd) + _box(b"trak", visual)
                    + _box(b"trak", audio) + source.udta)
    except (AttributeError, KeyError, IndexError, TypeError, OverflowError, struct.error, StopIteration) as exc:
        raise ValueError("Unsupported flat MP4 movie") from exc
