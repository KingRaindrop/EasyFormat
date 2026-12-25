"""Small deterministic MP4 indexes. No external tools or compressed media."""
from __future__ import annotations

import struct
import tempfile
import unittest
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch

from format_core.mp4_audio import read_source, relocate_audio
from format_core.mp4_timeline import _table, _track, scan_index
from format_core.model import MediaInfo, SourceStamp, Stream


def _ints(*values):
    return struct.pack(f">{len(values)}I", *values)


def _box(name, *parts):
    body = b"".join(parts)
    return _ints(len(body) + 8) + name + body


def _desc(tag, data):
    return bytes((tag, len(data))) + data


def _source():
    """Six video samples, thirteen AAC samples with priming and a short tail."""
    ftyp = _box(b"ftyp", b"isom", _ints(512), b"isomavc1")
    start = len(ftyp) + 8
    mdat = _box(b"mdat", b"v" * 30, b"a" * 3, b"v" * 30, b"a" * 36)
    matrix = _ints(65536, 0, 0, 0, 65536, 0, 0, 0, 1 << 30)
    mvhd = _box(b"mvhd", _ints(0, 0, 0, 1000, 240), bytes(16), matrix, bytes(24), _ints(3))
    reference = _box(b"dinf", _box(b"dref", _ints(0, 1), _box(b"url ", _ints(1))))

    def track(number, kind, tick_rate, duration, delay, tables):
        header = _box(b"tkhd", _ints(3, 0, 0, number, 0, 240), bytes(16), matrix,
                      _ints(96 << 16, 64 << 16) if number == 1 else bytes(8))
        clock = _box(b"mdhd", _ints(0, 0, 0, tick_rate, duration, 0))
        edit = _box(b"edts", _box(b"elst", _ints(0, 1, 240, delay, 65536)))
        info = _box(b"minf", _box(b"vmhd" if number == 1 else b"smhd", bytes(8)), reference, tables)
        return _box(b"trak", header, edit, _box(b"mdia", clock, _box(b"hdlr", bytes(8), kind), info))

    video = _box(b"avc1", bytes(7), b"\1", bytes(16), struct.pack(">HH", 96, 64), bytes(50),
                 _box(b"avcC", b"\1\x64\0\x28\xff\xe1\0"))
    video_track = track(1, b"vide", 1000, 240, 0, _box(
        b"stbl", _box(b"stsd", _ints(0, 1), video), _box(b"stts", _ints(0, 1, 6, 40)),
        _box(b"stss", _ints(0, 2, 1, 4)), _box(b"stsc", _ints(0, 1, 1, 3, 1)),
        _box(b"stco", _ints(0, 2, start, start + 33)), _box(b"stsz", _ints(0, 0, 6), _ints(10) * 6)))
    config = _desc(4, b"\x40\x15" + bytes(11) + _desc(5, b"\x11\x88"))
    esds = _box(b"esds", bytes(4), _desc(3, b"\0\2\0" + config + _desc(6, b"\2")))
    audio = _box(b"mp4a", bytes(7), b"\1", bytes(8), struct.pack(">HHII", 1, 16, 0, 48000 << 16), esds)
    audio_track = track(2, b"soun", 48000, 12544, 1024, _box(
        b"stbl", _box(b"stsd", _ints(0, 1), audio), _box(b"stts", _ints(0, 2, 12, 1024, 1, 256)),
        _box(b"stsc", _ints(0, 2, 1, 1, 1, 2, 12, 1)), _box(b"stco", _ints(0, 2, start + 30, start + 63)),
        _box(b"stsz", _ints(0, 0, 13), _ints(3) * 13)))
    udta = _box(b"udta", _box(b"meta", bytes(4), _box(b"hdlr", bytes(8), b"mdir"),
                              _box(b"ilst", _box(b"\xa9too", _box(b"data", _ints(1, 0), b"Lavf")))))
    return ftyp + mdat + _box(b"moov", mvhd, video_track, audio_track, udta)


class Mp4Audio(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "example.mp4"
        self.video = Stream(0, "video", "h264", codec_tag="avc1", width=96, height=64, nb_frames=6,
                            start_time=0, duration=.24, avg_frame_rate=25, r_frame_rate=25)
        self.audio = Stream(1, "audio", "aac", codec_tag="mp4a", nb_frames=13, start_time=0,
                            duration=.24, sample_rate=48000, channels=1, profile="LC")

    def media(self, data):
        self.path.write_bytes(data)
        info = self.path.stat()
        return MediaInfo(self.path, ("mp4",), (self.video, self.audio), duration=.24, start_time=0,
                         stamp=SourceStamp(info.st_size, info.st_mtime_ns))

    def test_chunk_offsets_and_priming(self):
        data = _source()
        media = self.media(data)
        self.assertEqual(scan_index(media, self.video, Fraction(25), None, frozenset()), 6)
        src = read_source(media)
        self.assertEqual(src.ftyp, data[:24])
        self.assertEqual(src.udta, data[data.index(b"udta") - 4:])
        self.assertEqual(src.chunks, ((62, 3, -1024 / 48000), (95, 36, 0.0)))
        self.assertEqual(b"".join(data[p:p+n] for p, n, _ in src.chunks), b"a" * 39)
        self.assertEqual(relocate_audio(src.audio_trak, [62, 95]), src.audio_trak)

    def test_relocation_updates_ancestors_and_preserves_all_other_tables(self):
        track = read_source(self.media(_source())).audio_trak
        wide = relocate_audio(track, [100, 2**32])
        self.assertEqual(len(wide), len(track) + 8)
        _, _, tables = _track(memoryview(wide), self.audio)
        self.assertEqual(list(_table(tables[b"co64"], ">Q")), [(100,), (2**32,)])
        self.assertNotIn(b"stco", tables)
        again = relocate_audio(wide, [200, 300])
        self.assertEqual(again, wide.replace(struct.pack(">QQ", 100, 2**32), struct.pack(">QQ", 200, 300)))
        self.assertEqual(relocate_audio(track, [400, 500]), track.replace(_ints(62, 95), _ints(400, 500)))

    def test_bad_relocations_fail(self):
        track = read_source(self.media(_source())).audio_trak
        for offsets in ([], [200], [100, 200, 300], [-1, 200], [300, 200], [200, 202], [100, 2**64]):
            with self.subTest(offsets=offsets), self.assertRaises(ValueError):
                relocate_audio(track, offsets)
        with self.assertRaises(ValueError):
            relocate_audio(track[:-1], [100, 200])

    def test_unsupported_or_inconsistent_index(self):
        original = _source()
        for old, replacement in (
            (b"mp4a", b"enca"), (b"mdat", b"moof"), (b"mdir", b"abcd"),
            (b"\x11\x88", b"\x11\x90"), (_ints(12, 1024), _ints(12, 960)),
            (_ints(240, 1024, 65536), _ints(240, 512, 65536)),
            (_ints(48000, 12544), _ints(44100, 12544)), (_ints(62, 95), _ints(62, 96)),
            (_ints(3, 0, 0, 2, 0, 240), _ints(3, 0, 0, 1, 0, 240)),
        ):
            with self.subTest(old=old), self.assertRaises(ValueError):
                read_source(self.media(original.replace(old, replacement)))
        media = self.media(original)
        with patch("format_core.mp4_audio._MAX_CHUNKS", 1), self.assertRaises(ValueError):
            read_source(media)
        with self.assertRaises(ValueError):
            read_source(replace(media, streams=(replace(self.video, display_transform=True), self.audio)))
        with self.assertRaises(ValueError):
            read_source(replace(media, stamp=SourceStamp(0, 0)))
