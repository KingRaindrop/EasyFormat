"""Bounded reader for EasyFormat's video-only, append-only FFmpeg MP4 parts."""
from __future__ import annotations

import os
import struct
from dataclasses import dataclass
from fractions import Fraction
from typing import BinaryIO

from .mp4_timeline import _boxes

_MAX_FRAMES = 131072
_MAX_CHUNKS = 4096
_MAX_INIT = 65536
_MAX_INDEX = 4 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class VideoPart:
    stsd: bytes
    width: int
    height: int
    chunks: tuple[tuple[int, int], ...]  # Absolute payload offsets and sample counts.
    sizes: tuple[int, ...]
    cts: tuple[int, ...]  # Unsigned PTS - DTS ticks. The first value is the edit offset.
    sync: tuple[int, ...]  # One-based sample numbers within this part.


def _require(ok) -> None:
    if not ok:
        raise ValueError("Unsupported or inconsistent MP4 fragment")


def _avcc(data) -> None:
    # Exactly one length-prefixed SPS and PPS, with four-byte NAL lengths.
    _require(len(data) >= 7 and data[0] == 1 and data[4:6] == b"\xff\xe1")
    pos = 6
    for kind in (7, 8):
        if kind == 8:
            _require(data[pos] == 1)
            pos += 1
        length, = struct.unpack_from(">H", data, pos)
        pos += 2
        _require(length >= 2 and pos + length <= len(data) and data[pos] & 31 == kind)
        pos += length
    if pos != len(data):
        # Optional high-profile extension without additional parameter sets.
        _require(len(data) == pos + 4 and data[pos] >= 0xfc and data[pos + 1] >= 0xf8
                 and data[pos + 2] >= 0xf8 and data[pos + 3] == 0)


def _init(data, fps):
    movie = _boxes(data, b"mvhd trak mvex udta")
    mvhd = movie[b"mvhd"]
    _require(len(mvhd) == 100 and mvhd[:4] == bytes(4) and mvhd[16:20] == bytes(4))
    _require(struct.unpack_from(">I", mvhd, 12)[0] > 0)
    trex = _boxes(movie[b"mvex"], b"trex")[b"trex"]
    _require(struct.unpack(">6I", trex) == (0, 1, 1, 0, 0, 0))
    track = _boxes(movie[b"trak"], b"tkhd mdia")
    tkhd = track[b"tkhd"]
    _require(len(tkhd) == 84 and tkhd[:4] == b"\0\0\0\3" and struct.unpack_from(">3I", tkhd, 12) == (1, 0, 0))
    mdia = _boxes(track[b"mdia"], b"mdhd hdlr minf")
    mdhd = mdia[b"mdhd"]
    _require(len(mdhd) == 24 and mdhd[:4] == bytes(4)
             and struct.unpack_from(">II", mdhd, 12) == (fps.numerator, 0))
    _require(mdia[b"hdlr"][:12] == bytes(8) + b"vide")
    info = _boxes(mdia[b"minf"], b"vmhd dinf stbl")
    _require(struct.unpack(">3I", info[b"vmhd"]) == (1, 0, 0))
    ref = _boxes(info[b"dinf"], b"dref")[b"dref"]
    _require(ref == struct.pack(">III4sI", 0, 1, 12, b"url ", 1))
    tables = _boxes(info[b"stbl"], b"stsd stts stsc stsz stco")
    _require(tables[b"stts"] == tables[b"stsc"] == tables[b"stco"] == bytes(8)
             and tables[b"stsz"] == bytes(12))
    sd = tables[b"stsd"]
    _require(struct.unpack_from(">III4s", sd) == (0, 1, len(sd) - 8, b"avc1"))
    _require(sd[16:24] == bytes(7) + b"\1")
    width, height = struct.unpack_from(">HH", sd, 40)
    _require(width and height and struct.unpack_from(">II", tkhd, 76) == (width << 16, height << 16))
    desc = _boxes(sd[94:], b"avcC pasp btrt colr")
    _avcc(desc[b"avcC"])
    if b"pasp" in desc:
        _require(struct.unpack(">II", desc[b"pasp"]) == (1, 1))
    if b"btrt" in desc:
        _require(len(desc[b"btrt"]) == 12)
    if b"colr" in desc:
        _require(len(desc[b"colr"]) == 11 and desc[b"colr"][:4] == b"nclx")
    return bytes(sd), width, height


def _run(moof, sequence, offset, decoded, remaining, delta):
    fragment = _boxes(moof, b"mfhd traf")
    _require(struct.unpack(">II", fragment[b"mfhd"]) == (0, sequence))
    traf = _boxes(fragment[b"traf"], b"tfhd tfdt trun")
    # default-base-is-moof + sample duration, size and non-sync defaults.
    flags, track, duration, default_size, default_flags = struct.unpack(">5I", traf[b"tfhd"])
    _require((flags, track, duration, default_flags) == (0x020038, 1, delta, 0x01010000))
    _require(struct.unpack(">IQ", traf[b"tfdt"]) == (0x01000000, decoded * delta))
    run = traf[b"trun"]
    flags, count, data_offset, first_flags = struct.unpack_from(">IIiI", run)
    # FFmpeg starts each moof on a sync sample. Other frames use tfhd defaults.
    _require(flags in (0x005, 0x205, 0x805, 0xa05) and data_offset == offset and first_flags == 0x02000000)
    sizes, cts = bool(flags & 0x200), bool(flags & 0x800)
    _require(0 < count <= remaining and len(run) == 16 + count * 4 * (sizes + cts))
    fields = struct.iter_unpack(">I", run[16:])
    for index in range(count):
        size = next(fields)[0] if sizes else default_size
        shift = next(fields)[0] if cts else 0
        _require(size >= 6 and (index or size == default_size) and shift < 2**28 and shift % delta == 0)
        yield size, shift


def parse_part(file: BinaryIO, start: int, end: int, fps: Fraction, frames: int) -> VideoPart:
    """Inspect a complete [start, end) range. Never read payloads or trust pointers into other parts."""
    try:
        _require(type(start) is int and type(end) is int and type(frames) is int and isinstance(fps, Fraction))
        _require(0 <= start < end <= file.seek(0, os.SEEK_END))
        _require(0 < frames <= _MAX_FRAMES and 1 <= fps <= 240)
        file.seek(start)
        budget = _MAX_INDEX

        def box(expected):
            nonlocal budget
            _require(file.tell() + 8 <= end)
            length, tag = struct.unpack(">I4s", file.read(8))
            _require(tag == expected and length > 8 and file.tell() + length - 8 <= end)
            if tag == b"mdat":
                return length - 8
            budget -= length
            _require(budget >= 0 and (tag == b"moof" or length <= _MAX_INIT))
            payload = file.read(length - 8)
            _require(len(payload) == length - 8)
            return memoryview(payload)

        _require(box(b"ftyp") == b"iso5\0\0\2\0iso5iso6mp41")
        stsd, width, height = _init(box(b"moov"), fps)
        sizes, cts, chunks, sync = [], [], [], []
        pending = set()
        expected = 0
        while file.tell() < end:
            _require(len(chunks) < _MAX_CHUNKS)
            base = file.tell()
            moof = box(b"moof")
            length = box(b"mdat")
            offset = file.tell()
            first = len(sizes)
            total = 0
            for size, shift in _run(moof, len(chunks) + 1, offset - base, first, frames - first, fps.denominator):
                # The leading edit compensates for AVC picture reordering.
                _require(cts or shift <= 16 * fps.denominator)
                cts.append(shift)
                frame = len(sizes) + (shift - cts[0]) // fps.denominator
                _require(expected <= frame < frames and frame <= expected + 1024 and frame not in pending)
                _require(len(sizes) != first or frame == first)
                pending.add(frame)
                while expected in pending:
                    pending.remove(expected)
                    expected += 1
                total += size
                sizes.append(size)
            _require(total == length and expected == len(sizes))
            sync.append(first + 1)
            chunks.append((offset, len(sizes) - first))
            file.seek(offset + length)
        _require(expected == frames and file.tell() == end)
        return VideoPart(stsd, width, height, tuple(chunks), tuple(sizes), tuple(cts), tuple(sync))
    except (KeyError, IndexError, OSError, OverflowError, struct.error) as exc:
        raise ValueError("Invalid or truncated MP4 fragment") from exc
