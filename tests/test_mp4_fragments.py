"""Append-only AVC parts must be self-contained and must never expose payload bytes to the parser."""
from __future__ import annotations

import io
import struct
import subprocess
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch

from format_core import mp4_fragments as fragments
from format_core.model import CoreError
from format_core.probe import discover_tools


def _u(*values):
    return struct.pack(f">{len(values)}I", *values)


def _box(tag, *parts):
    return _u(sum(map(len, parts)) + 8) + tag + b"".join(parts)


def _header():
    avcc = _box(b"avcC", bytes.fromhex("01640014ffe100046764001401000468eb8f2cfdf8f800"))
    desc = bytes(7) + b"\1" + bytes(16) + struct.pack(">HH", 320, 180) + bytes(50)
    tables = _box(b"stbl", _box(b"stsd", _u(0, 1), _box(b"avc1", desc, avcc)),
                  _box(b"stts", bytes(8)), _box(b"stsc", bytes(8)),
                  _box(b"stsz", bytes(12)), _box(b"stco", bytes(8)))
    dinf = _box(b"dinf", _box(b"dref", _u(0, 1), _box(b"url ", _u(1))))
    info = _box(b"minf", _box(b"vmhd", _u(1, 0, 0)), dinf, tables)
    mdia = _box(b"mdia", _box(b"mdhd", _u(0, 0, 0, 30000, 0, 0)),
                _box(b"hdlr", _u(0, 0), b"vide"), info)
    tkhd = _box(b"tkhd", _u(3, 0, 0, 1, 0, 0), bytes(52), _u(320 << 16, 180 << 16))
    movie = _box(b"moov", _box(b"mvhd", _u(0, 0, 0, 1000), bytes(84)),
                 _box(b"trak", tkhd, mdia), _box(b"mvex", _box(b"trex", _u(0, 1, 1, 0, 0, 0))))
    return _box(b"ftyp", b"iso5", _u(512), b"iso5iso6mp41") + movie


def _group(sequence, first_sample, shifts):
    tfhd = _box(b"tfhd", _u(0x020038, 1, 1001, 10, 0x01010000))
    tfdt = _box(b"tfdt", _u(0x01000000, 0, first_sample * 1001))
    entries = b"".join(_u(10, n * 1001) for n in shifts)
    trun = _box(b"trun", _u(0xa05, len(shifts), 112 + len(entries), 0x02000000), entries)
    moof = _box(b"moof", _box(b"mfhd", _u(0, sequence)), _box(b"traf", tfhd, tfdt, trun))
    return moof + _box(b"mdat", b"x" * (10 * len(shifts)))


class FragmentTests(unittest.TestCase):
    def setUp(self):
        self.fps = Fraction(30000, 1001)
        self.first = _header() + _group(1, 0, [3, 6, 3, 1, 2])
        self.data = self.first + _group(2, 5, [3, 3])

    def test_offsets_reorder_and_no_payload_read(self):
        prefix = bytes(171)
        first = len(prefix) + len(self.first)
        end = len(prefix) + len(self.data)

        class IndexReader(io.BytesIO):
            def read(self, n=-1):
                for left, right in ((first - 50, first), (end - 20, end)):
                    if n < 0 or (self.tell() < right and self.tell() + n > left):
                        raise AssertionError("Attempted to read video payload")
                return super().read(n)

        reader = IndexReader(prefix + self.data + self.data)
        part = fragments.parse_part(reader, len(prefix), end, self.fps, 7)
        self.assertEqual(part.chunks, ((first - 50, 5), (end - 20, 2)))
        self.assertEqual((part.width, part.height), (320, 180))
        self.assertEqual(part.stsd[:8], _u(0, 1))
        self.assertEqual(part.sync, (1, 6))
        self.assertEqual(part.sizes, (10,) * 7)
        self.assertEqual(part.cts, (3003, 6006, 3003, 1001, 2002, 3003, 3003))
        self.assertEqual(reader.tell(), end)

    def test_invalid_timing_offsets_and_flags(self):
        for tag, word, value in (
            (b"mfhd", 1, 2), (b"tfhd", 0, 0x38), (b"tfhd", 1, 2), (b"tfhd", 2, 1000),
            (b"tfhd", 4, 0), (b"tfdt", 2, 1001), (b"trun", 0, 0x01000a05),
            (b"trun", 1, 2**32 - 1), (b"trun", 2, 151), (b"trun", 3, 0x01010000),
            (b"trun", 6, 9), (b"trun", 7, 3003), (b"trun", 7, 6005),
            (b"mdhd", 3, 3000), (b"trex", 1, 2), (b"stco", 1, 1), (b"url ", 0, 0),
        ):
            with self.subTest(tag=tag, word=word):
                data = bytearray(self.data)
                struct.pack_into(">I", data, data.index(tag) + 4 + 4 * word, value)
                with self.assertRaises(ValueError):
                    fragments.parse_part(io.BytesIO(data), 0, len(data), self.fps, 7)

    def test_invalid_bounds_and_layout(self):
        for data, delta, frames in (
            (self.data, 1, 7), (self.data, -1, 7), (self.data, 0, 6), (self.data, 0, 8),
            (self.data.replace(b"avc1", b"encv"), 0, 7), (self.data.replace(b"avcC", b"sinf"), 0, 7),
            (self.data + _box(b"mfra", bytes(16)), 0, 7), (self.first + _group(2, 5, [4, 2]), 0, 7),
        ):
            with self.assertRaises(ValueError):
                fragments.parse_part(io.BytesIO(data), 0, len(data) + delta, self.fps, frames)
        with patch.object(fragments, "_MAX_INDEX", 20), self.assertRaises(ValueError):
            fragments.parse_part(io.BytesIO(self.data), 0, len(self.data), self.fps, 7)

    def test_real_ffmpeg_fragmented_pipe(self):
        try:
            tools = discover_tools()
        except CoreError:
            self.skipTest("FFmpeg unavailable")
        with tempfile.TemporaryDirectory() as directory:
            with (Path(directory) / "appended.mp4").open("w+b", buffering=0) as target:
                start = target.write(bytes(100))
                result = subprocess.run([
                    tools.ffmpeg, "-v", "error", "-nostdin", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=30",
                    "-map", "0:0", "-c:0", "libx264", "-threads:0", "1", "-g", "10", "-frames:0", "21",
                    "-fps_mode:0", "passthrough", "-enc_time_base:0", "1/30", "-video_track_timescale", "30",
                    "-map_metadata", "-1", "-map_chapters", "-1", "-movflags",
                    "+frag_keyframe+empty_moov+default_base_moof+skip_trailer", "-f", "mp4", "pipe:1"],
                    stdout=target, stderr=subprocess.PIPE, timeout=12)
                if result.returncode:
                    self.skipTest("FFmpeg fixture needs lavfi and libx264")
                part = fragments.parse_part(target, start, target.tell(), Fraction(30), 21)
                self.assertEqual(len(part.sizes), 21)
                self.assertEqual(part.sync, (1, 11, 21))
                self.assertGreaterEqual(part.chunks[0][0], start)
