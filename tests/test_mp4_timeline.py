"""The MP4 shortcut must be conclusive or defer to ffprobe."""
from __future__ import annotations

import io
import struct
import subprocess
import tempfile
import threading
import unittest
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from unittest.mock import Mock, patch

from format_core import mp4_timeline as mp4
from format_core.model import CoreError, MediaInfo, SourceStamp, Stream
from format_core.probe import discover_tools, probe
from format_core.segments import _count_packets


def _ints(*values):
    return struct.pack(f">{len(values)}I", *values)


def _box(tag, *parts):
    data = b"".join(parts)
    return _ints(len(data) + 8) + tag + data


def _fixture():
    """Two three-sample chunks. Presentation order in the index is 0,2,1,3,5,4."""
    head = _box(b"ftyp", b"isom", _ints(0))
    start = len(head) + 8
    media = _box(b"mdat", b"x" * 60)
    config = _box(b"avcC", b"\x01\x64\0\x28\xff\xe1\x00")
    visual = b"\0" * 7 + b"\1" + b"\0" * 16 + struct.pack(">HH", 96, 64) + b"\0" * 50
    stbl = _box(b"stbl",
                _box(b"stsd", _ints(0, 1), _box(b"avc1", visual, config)),
                _box(b"stts", _ints(0, 1, 6, 40)),
                _box(b"stss", _ints(0, 2, 1, 4)),
                _box(b"ctts", _ints(0, 6), _ints(1, 80, 1, 120, 1, 40) * 2),
                _box(b"stsc", _ints(0, 1, 1, 3, 1)),
                _box(b"stco", _ints(0, 2, start, start + 30)),
                _box(b"stsz", _ints(0, 0, 6), _ints(10) * 6))
    ref = _box(b"dinf", _box(b"dref", _ints(0, 1), _box(b"url ", _ints(1))))
    info = _box(b"minf", _box(b"vmhd", _ints(1, 0, 0)), ref, stbl)
    duration = _ints(0, 0, 0, 1000, 240)
    mdia = _box(b"mdia", _box(b"mdhd", duration, _ints(0)), _box(b"hdlr", _ints(0, 0), b"vide"), info)
    track = _box(b"trak", _box(b"tkhd", _ints(3, 0, 0, 1, 0, 240), b"\0" * 60),
                 _box(b"edts", _box(b"elst", _ints(0, 1, 240, 80, 65536))), mdia)
    return head + media + _box(b"moov", _box(b"mvhd", duration, b"\0" * 80), track)


class Mp4IndexTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "in.mp4"
        self.video = Stream(0, "video", "h264", codec_tag="avc1", width=96, height=64,
                            nb_frames=6, duration=0.24, start_time=0, avg_frame_rate=25, r_frame_rate=25)
        self.data = _fixture()

    def scan(self, data, cuts=(0, 3), cancel=None, **changes):
        self.path.write_bytes(data)
        info = self.path.stat()
        video = replace(self.video, **changes)
        media = MediaInfo(self.path, ("mp4",), (video,), stamp=SourceStamp(info.st_size, info.st_mtime_ns))
        return mp4.scan_index(media, video, Fraction(25), cancel, frozenset(cuts))

    def test_reordered_pts_and_sync_samples(self):
        self.assertEqual(self.scan(self.data), 6)
        self.assertIsNone(self.scan(self.data, cuts=(0, 2)))
        self.assertIsNone(self.scan(self.data, cuts=(0, 6)))
        self.assertIsNone(self.scan(self.data, nb_frames=5))
        self.assertIsNone(self.scan(self.data, start_time=0.04))

    def test_excessive_frame_count_falls_back_before_expanding_any_tables(self):
        with patch.object(mp4, "_MAX_SAMPLES", 5), patch.object(mp4, "_movie") as read:
            self.assertIsNone(self.scan(self.data))
            read.assert_not_called()

    def test_sync_sample_with_leading_pictures_keeps_preroll(self):
        data = bytearray(self.data)
        # Frame two decodes before frame one and cannot be a closed cut.
        struct.pack_into(">I", data, data.index(b"stss") + 16, 2)
        self.assertIsNone(self.scan(data, cuts=()))

    def test_reads_no_mdat_payload(self):
        class ObservedFile(io.BytesIO):
            def read(self, n=-1):
                if self.tell() < 84 and (n < 0 or self.tell() + n > 24):
                    raise AssertionError("Read payload bytes")
                return super().read(n)
        _, extent = mp4._movie(ObservedFile(self.data), len(self.data), None)
        self.assertEqual(extent, (24, 84))

    def test_malformed_tables_fall_back(self):
        for name, word, value in (
            (b"stts", 2, 5), (b"stts", 3, 39), (b"ctts", 1, 2**32 - 1), (b"ctts", 3, 79),
            (b"ctts", 5, 80), (b"elst", 2, 239), (b"elst", 3, 120), (b"elst", 4, 0),
            (b"stss", 3, 0), (b"stss", 3, 1), (b"stss", 3, 7),
            (b"stsc", 3, 0), (b"stsc", 4, 2), (b"stsz", 3, 0), (b"stsz", 8, 11),
            (b"stco", 2, 23), (b"stco", 3, 53), (b"stco", 3, 55), (b"url ", 0, 0),
        ):
            with self.subTest(name=name, word=word, value=value):
                data = bytearray(self.data)
                struct.pack_into(">I", data, data.index(name) + 4 + 4 * word, value)
                self.assertIsNone(self.scan(data))

    def test_ambiguous_containers_and_oversized_index(self):
        for data in (self.data[:-1], self.data + _box(b"moof"), self.data + _box(b"mdat"),
                     self.data.replace(b"avc1", b"encv"), self.data.replace(b"avcC", b"sinf"),
                     self.data.replace(b"stss", b"stps"), self.data[:35]):
            self.assertIsNone(self.scan(data))
        with patch.object(mp4, "_MAX_MOOV", 32):
            self.assertIsNone(self.scan(self.data))

    def test_cancellation_before_and_during_scan(self):
        stop = threading.Event()
        stop.set()
        during = Mock()
        during.is_set.side_effect = [False] * 4 + [True]
        for cancel in (stop, during):
            with self.assertRaises(CoreError) as exc:
                self.scan(self.data, cancel=cancel)
            self.assertEqual(exc.exception.code, "CANCELLED")

    def test_small_interleaved_mp4_matches_packet_scan(self):
        try:
            tools = discover_tools()
        except CoreError:
            self.skipTest("FFmpeg unavailable")
        result = subprocess.run([tools.ffmpeg, "-v", "error", "-nostdin", "-f", "lavfi", "-i",
                                 "testsrc2=size=96x64:rate=25:d=1", "-f", "lavfi", "-i", "sine=r=48000:d=1",
                                 "-c:v", "libx264", "-threads:v", "1", "-g", "10", "-c:a", "aac", str(self.path)],
                                capture_output=True, timeout=15)
        if result.returncode:
            self.skipTest("FFmpeg fixture requires lavfi, libx264 and AAC")
        media = probe(self.path, tools)
        video = media.streams[0]
        cuts = frozenset({0, 10, 20})
        lines = subprocess.check_output([tools.ffprobe, "-v", "error", "-select_streams", "0", "-show_entries",
                                         "packet=pts_time,flags:packet_side_data=", "-of", "compact=p=0", str(self.path)],
                                        timeout=10)
        self.assertEqual(mp4.scan_index(media, video, Fraction(25), None, cuts),
                         _count_packets(lines.splitlines(), video.start_time, 25, None, cuts))
