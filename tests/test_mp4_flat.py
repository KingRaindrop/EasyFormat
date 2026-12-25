"""Flat AVC/AAC index reconstruction from small in-memory sample tables."""
from __future__ import annotations

import struct
import tempfile
import unittest
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch

from format_core.model import MediaInfo, SourceStamp, Stream
from format_core.mp4_audio import read_source
from format_core.mp4_flat import build_moov
from format_core.mp4_fragments import VideoPart
from format_core.mp4_timeline import _boxes, _table, _track, scan_index
from tests.test_mp4_audio import _box, _ints, _source


class FlatMovieTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "movie.mp4"
        self.video = Stream(0, "video", "h264", codec_tag="avc1", width=96, height=64, nb_frames=6,
                            start_time=0, duration=.24, avg_frame_rate=25, r_frame_rate=25)
        self.audio = Stream(1, "audio", "aac", codec_tag="mp4a", nb_frames=13, start_time=0,
                            duration=.24, sample_rate=48000, channels=1, profile="LC")
        self.source = read_source(self.media(_source()))
        avcc = _box(b"avcC", bytes.fromhex("01640014ffe100046764001401000468eb8f2cfdf8f800"))
        desc = bytes(7) + b"\1" + bytes(16) + struct.pack(">HH", 96, 64) + bytes(50)
        sd = _ints(0, 1) + _box(b"avc1", desc, avcc)
        self.first = VideoPart(sd, 96, 64, ((32, 3),), (10, 10, 10), (1, 2, 0), (1,))
        self.last = replace(self.first, chunks=((65, 3),))
        self.fps = Fraction(25)

    def media(self, data):
        self.path.write_bytes(data)
        stat = self.path.stat()
        return MediaInfo(self.path, ("mp4",), (self.video, self.audio), duration=.24, start_time=0,
                         stamp=SourceStamp(stat.st_size, stat.st_mtime_ns))

    def tracks(self, box):
        tracks = []
        moov = _boxes(memoryview(box), b"moov")[b"moov"]
        movie = _boxes(moov, b"mvhd udta", tracks)
        self.assertEqual(movie[b"mvhd"], self.source.mvhd)
        self.assertTrue(box.endswith(self.source.udta))
        return tracks

    def test_joins_preserve_presentation_order_and_movie_clock(self):
        box = build_moov(self.source, [self.first, self.last], [62, 95], self.fps)
        video, audio = self.tracks(box)
        self.assertEqual(audio, self.source.audio_trak)
        track, mdhd, tables = _track(video, self.video)
        self.assertEqual(struct.unpack_from(">II", mdhd, 12), (1000, 240))
        self.assertEqual(_boxes(track[b"edts"], b"elst")[b"elst"], _ints(0, 1, 240, 40, 65536))
        self.assertEqual(tables[b"stsd"], self.first.stsd)
        self.assertEqual(tables[b"stss"], _ints(0, 2, 1, 4))
        self.assertEqual(tables[b"ctts"], _ints(0, 6) + _ints(1, 40, 1, 80, 1, 0) * 2)
        self.assertEqual(tables[b"stsc"], _ints(0, 1, 1, 3, 1))
        self.assertEqual(tables[b"stsz"], _ints(0, 0, 6) + _ints(10) * 6)
        rebuilt = self.media(_source()[:131] + box)
        self.assertEqual(scan_index(rebuilt, self.video, self.fps, None, frozenset((0, 3))), 6)
        self.assertEqual(read_source(rebuilt).chunks, self.source.chunks)

    def test_fractional_fps_and_different_movie_and_media_clocks(self):
        # 6 frames at 30000/1001 occupy 201 movie ticks (rounded up)
        # but exactly 12,012 media ticks at a timescale of 60,000.
        raw = bytearray(self.source.video_trak)
        struct.pack_into(">I", raw, raw.index(b"tkhd") + 24, 201)
        struct.pack_into(">I", raw, raw.index(b"elst") + 12, 201)
        struct.pack_into(">II", raw, raw.index(b"mdhd") + 16, 60000, 12012)
        struct.pack_into(">I", raw, raw.index(b"stts") + 16, 2002)
        parts = [replace(p, cts=(1001, 2002, 0)) for p in (self.first, self.last)]
        box = build_moov(replace(self.source, video_trak=bytes(raw)), parts, [62, 95], Fraction(30000, 1001))
        track, clock, tables = _track(self.tracks(box)[0], self.video)
        self.assertEqual(struct.unpack_from(">II", clock, 12), (60000, 12012))
        self.assertEqual(_boxes(track[b"edts"], b"elst")[b"elst"], _ints(0, 1, 201, 2002, 65536))
        self.assertEqual(tables[b"stts"], _ints(0, 1, 6, 2002))

    def test_co64_offsets_and_variable_chunk_sizes(self):
        pos = 2**32
        last = replace(self.last, chunks=((pos, 1), (pos + 64, 2)), sync=(1, 2), cts=(1, 1, 1))
        box = build_moov(self.source, [self.first, last], [100, pos + 100], self.fps)
        video, audio = self.tracks(box)
        _, _, tables = _track(video, self.video)
        self.assertEqual(list(_table(tables[b"co64"], ">Q")), [(32,), (pos,), (pos + 64,)])
        self.assertEqual(tables[b"stsc"], _ints(0, 3, 1, 3, 1, 2, 1, 1, 3, 2, 1))
        self.assertEqual(tables[b"stss"], _ints(0, 3, 1, 4, 5))
        _, _, sound = _track(audio, self.audio)
        self.assertEqual(list(_table(sound[b"co64"], ">Q")), [(100,), (pos + 100,)])

    def test_unsupported_layout_or_timing_fails_closed(self):
        for changes in (dict(width=128), dict(height=32), dict(cts=(0, 0, 0)), dict(cts=(1, 0, 1)),
                        dict(cts=(1, 1)), dict(sync=(2,)), dict(sizes=(10, 10)), dict(sizes=(1, 10, 10)),
                        dict(stsd=self.last.stsd[:-1]), dict(chunks=((65, 4),)), dict(chunks=((31, 3),)),
                        dict(chunks=((2**64 - 5, 3),)), dict(chunks=((66, 3),))):
            with self.subTest(**changes), self.assertRaises(ValueError):
                build_moov(self.source, [self.first, replace(self.last, **changes)], [62, 95], self.fps)
        for parts, offsets, fps in (([], [62, 95], self.fps), ([self.first], [62, 95], self.fps),
                                    ([self.first, self.last], [62], self.fps),
                                    ([self.first, self.last], [62, 95], Fraction(30))):
            with self.assertRaises(ValueError):
                build_moov(self.source, parts, offsets, fps)
        with patch("format_core.mp4_flat._MAX_SAMPLES", 5), self.assertRaises(ValueError):
            build_moov(self.source, [self.first, self.last], [62, 95], self.fps)
