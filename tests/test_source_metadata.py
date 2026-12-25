"""Additive static ffprobe media details, desktop and CLI parity and bounded capture regressions."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from format_core import CoreError, Request, capabilities, discover_tools, make_plan, probe
from format_core.cli import _media, _plan
from format_core.model import Capabilities, MediaInfo, SourceStamp, Stream
from format_core.probe import _capture_probe, parse_probe
from format_core.workbench import serialize_media, serialize_plan


SOURCE = Path('样片.mp4')
STAMP = SourceStamp(123, 456789)
_LEGACY_STREAM = {
    'index': 0, 'kind': 'video', 'codec': 'h264', 'language': None, 'title': None,
    'channels': None, 'sample_rate': None, 'channel_layout': None, 'width': None, 'height': None,
    'dispositions': (), 'codec_tag': None, 'codec_long_name': None, 'profile': None, 'bit_rate': None,
    'avg_frame_rate': None, 'pix_fmt': None, 'bits_per_sample': None, 'attached_pic': False,
}


class StaticSourceFieldsTests(unittest.TestCase):
    def test_video_timing_geometry_colors_and_raw_fields_are_independent(self):
        media = parse_probe({'format': {'format_name': 'mov,mp4', 'start_time': '-0.125', 'duration': '12'}, 'streams': [
            {'index': 3, 'codec_type': 'video', 'codec_name': 'h264', 'width': 1920, 'height': 1080,
             'coded_width': 1920, 'coded_height': 1088, 'level': 41, 'pix_fmt': 'yuv420p',
             'sample_aspect_ratio': '1:1', 'display_aspect_ratio': '16:9', 'field_order': 'progressive',
             'color_range': 'tv', 'color_space': 'bt709', 'color_transfer': 'bt709', 'color_primaries': 'bt709',
             'chroma_location': 'left', 'codec_tag_string': 'avc1', 'codec_tag': '0x31637661',
             'avg_frame_rate': '24000/1001', 'r_frame_rate': '30000/1001', 'duration': '11.75', 'start_time': '0',
             'nb_frames': '281', 'bits_per_raw_sample': '8', 'sample_fmt': 'invented',
             'tags': {'TITLE': '源视频', 'arbitrary_secret': 'never serialized'}, 'side_data_list': [{'x': 25}]},
            {'index': 4, 'codec_type': 'audio', 'codec_name': 'flac', 'sample_fmt': 's32',
             'bits_per_raw_sample': '24', 'bits_per_sample': 32, 'field_order': 'never audio'},
            {'index': 5, 'codec_type': 'audio', 'codec_name': 'aac', 'sample_fmt': 'fltp',
             'bits_per_sample': 0, 'bits_per_raw_sample': 'N/A'},
            {'index': 6, 'codec_type': 'audio', 'codec_name': 'pcm_s24le', 'bits_per_sample': 24},
        ]}, SOURCE, STAMP)
        self.assertEqual(media.start_time, -.125)
        expected = {'coded_width': 1920, 'coded_height': 1088, 'level': 41,
                    'sample_aspect_ratio': '1:1', 'display_aspect_ratio': '16:9', 'field_order': 'progressive',
                    'color_range': 'tv', 'color_space': 'bt709', 'color_transfer': 'bt709', 'color_primaries': 'bt709',
                    'chroma_location': 'left', 'codec_tag': 'avc1', 'codec_tag_hex': '0x31637661',
                    'avg_frame_rate': 24000 / 1001, 'r_frame_rate': 30000 / 1001, 'duration': 11.75,
                    'start_time': 0, 'nb_frames': 281, 'bits_per_raw_sample': 8, 'title': '源视频'}
        for serialize in (_media, serialize_media):
            wire = serialize(media)
            self.assertEqual(wire['start_time'], -.125)
            video, flac, aac, pcm = wire['streams']
            for key, value in expected.items():
                self.assertEqual(video[key], value, key)
            for key in ('tags', 'sample_fmt', 'side_data_list', 'renderer', 'live_frame_rate', 'output_pix_fmt'):
                self.assertNotIn(key, video)
            self.assertEqual((flac['bits_per_sample'], flac['bits_per_raw_sample'], flac['reported_bits_per_sample']), (24, 24, 32))
            self.assertNotIn('field_order', flac)
            self.assertEqual(aac['sample_fmt'], 'fltp')
            self.assertIsNone(aac['bits_per_sample'])
            self.assertNotIn('bits_per_raw_sample', aac)
            self.assertNotIn('reported_bits_per_sample', aac)
            self.assertEqual((pcm['bits_per_sample'], pcm['reported_bits_per_sample']), (24, 24))
            self.assertNotIn('bits_per_raw_sample', pcm)

    def test_invalid_sentinels_are_omitted_without_guessing_and_zero_can_be_known(self):
        media = parse_probe({'format': {'start_time': 'INF'}, 'streams': [
            {'index': 0, 'codec_type': 'video', 'codec_name': 'hevc', 'pix_fmt': 'yuv420p10le',
             'width': 3840, 'height': 2160, 'codec_tag': '0x0000', 'level': -99, 'coded_width': 0,
             'coded_height': 2**70, 'avg_frame_rate': '0/0', 'r_frame_rate': '0/1',
             'sample_aspect_ratio': '0:1', 'display_aspect_ratio': '16:0', 'field_order': 'unknown',
             'color_range': 'unspecified', 'color_space': 'reserved', 'color_transfer': 'a' * 65,
             'color_primaries': 'bt 709', 'chroma_location': 'N/A', 'nb_frames': '9007199254740992',
             'duration': -1, 'start_time': 'nan'},
            {'index': 1, 'codec_type': 'video', 'codec_name': 'av1', 'level': 0, 'nb_frames': '0', 'start_time': '-1.25'},
        ]}, SOURCE)
        wire = serialize_media(media)
        self.assertNotIn('start_time', wire)
        absent = wire['streams'][0]
        self.assertEqual(set(absent), set(_LEGACY_STREAM))
        self.assertIsNone(absent['avg_frame_rate'])
        self.assertEqual(absent['pix_fmt'], 'yuv420p10le')
        explicit = wire['streams'][1]
        self.assertEqual((explicit['level'], explicit['nb_frames'], explicit['start_time']), (0, 0, -1.25))
        self.assertNotIn('duration', explicit)

    def test_legacy_wire_shape_and_fingerprint_are_unchanged(self):
        media = MediaInfo(SOURCE, ('mp4',), (Stream(0, 'video', 'h264'),), stamp=STAMP)
        legacy = {'source': str(SOURCE), 'stamp': {'size': 123, 'mtime_ns': '456789'}}
        self.assertEqual(_media(media), {**legacy, 'format_names': ('mp4',), 'duration': None,
                                       'chapters': [], 'streams': [_LEGACY_STREAM]})
        self.assertEqual(serialize_media(media), {**legacy, 'format_names': ['mp4'], 'format_long_name': None,
                                                 'bit_rate': None, 'duration': None, 'chapters': [],
                                                 'streams': [_LEGACY_STREAM]})
        enriched = parse_probe({'format': {'format_name': 'mp4', 'start_time': '0'}, 'streams': [
            {'index': 0, 'codec_type': 'video', 'codec_name': 'h264', 'level': 31,
             'avg_frame_rate': '24/1', 'r_frame_rate': '25/1', 'color_range': 'tv', 'duration': '10'},
        ]}, SOURCE, STAMP)
        expected_preimage = {
            'v': 1, **legacy, 'request': {'mode': 'remux', 'target': 'mkv', 'indices': None, 'encode_audio': False},
            'ready': True, 'excluded': [], 'issues': [], 'outputs': [
                {'format': 'mkv', 'muxer': 'matroska', 'keep_chapters': True, 'name_suffix': '', 'tracks': [
                    {'index': 0, 'kind': 'video', 'input_codec': 'h264', 'codec': 'h264', 'action': 'copy', 'encoder': None},
                ]},
            ],
        }
        expected_hash = hashlib.sha256(json.dumps(expected_preimage, ensure_ascii=True, sort_keys=True,
                                                  separators=(',', ':'), allow_nan=False).encode('ascii')).hexdigest()
        caps = Capabilities(frozenset({'matroska'}), frozenset())
        for item in (media, enriched):
            plan = make_plan(item, Request('remux', 'mkv'), caps)
            self.assertEqual(_plan(plan)['plan_id'], expected_hash)
            self.assertEqual(serialize_plan(plan)['plan_id'], expected_hash)

    def test_bounded_ffprobe_capture_kills_overflow_and_retains_diagnostic_tail(self):
        command = [sys.executable, '-B', '-c', 'import sys,time; '
                   'sys.stderr.buffer.write(b"prefix"+b"x"*60000+b"tail"); sys.stderr.flush(); '
                   'sys.stdout.buffer.write(b"!"*65536); sys.stdout.flush(); time.sleep(15)']
        popen = subprocess.Popen
        with patch('format_core.probe._PROBE_OUTPUT_LIMIT', 1024), \
             patch('format_core.probe.subprocess.Popen', wraps=popen) as spawned, self.assertRaises(CoreError) as cm:
            _capture_probe(command, 5)
        self.assertEqual(cm.exception.code, 'PROBE_FAILED')
        self.assertIn('大小限制', str(cm.exception))
        self.assertTrue(cm.exception.detail.endswith('tail'))
        self.assertNotIn('prefix', cm.exception.detail)
        self.assertLessEqual(len(cm.exception.detail), 2400)
        self.assertIs(spawned.call_args.kwargs['shell'], False)
        self.assertEqual(spawned.call_args.kwargs['stdin'], subprocess.DEVNULL)
        if os.name == 'nt':
            self.assertEqual(spawned.call_args.kwargs['creationflags'], subprocess.CREATE_NO_WINDOW)

    def test_bounded_ffprobe_timeout_reaps_and_does_not_lose_warning(self):
        command = [sys.executable, '-B', '-c', 'import sys,time; sys.stderr.write("warning"); '
                   'sys.stderr.flush(); time.sleep(15)']
        with self.assertRaises(subprocess.TimeoutExpired) as cm:
            _capture_probe(command, 1)
        self.assertEqual(cm.exception.stderr, b'warning')


class RealStaticMetadataTests(unittest.TestCase):
    def test_ffprobe_reports_actual_mp4_and_pcm_details(self):
        folder = os.environ.get('FORMAT_FACTORY_FFMPEG_DIR')
        try:
            tools = discover_tools(folder)
        except CoreError as exc:
            if not folder and exc.code == 'TOOLS_MISSING':
                self.skipTest('Set FORMAT_FACTORY_FFMPEG_DIR to run the actual FFprobe test.')
            raise
        if not {'libx264', 'aac', 'pcm_s24le'} <= capabilities(tools).encoders:
            self.skipTest('FFmpeg build lacks fixtures encoders.')
        with tempfile.TemporaryDirectory(prefix='easyformat-source-') as tmp:
            root = Path(tmp)
            video_file = root / '静态详情.mp4'
            audio_file = root / '逐字段位深.wav'

            def ffmpeg(*args):
                result = subprocess.run([tools.ffmpeg, '-v', 'error', '-nostdin', '-n', *map(str, args)],
                                        capture_output=True, timeout=20)
                self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', 'replace'))

            ffmpeg('-f', 'lavfi', '-i', 'testsrc2=size=96x64:rate=24000/1001:duration=0.25',
                   '-f', 'lavfi', '-i', 'sine=sample_rate=48000:duration=0.25', '-map', '0:v:0', '-map', '1:a:0',
                   '-vf', 'setsar=4/3', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-level:v', '3.1',
                   '-x264-params', 'colorprim=bt709:transfer=bt709:colormatrix=bt709',
                   '-c:a', 'aac', '-metadata:s:a:0', 'language=jpn', video_file)
            ffmpeg('-f', 'lavfi', '-i', 'sine=sample_rate=48000:duration=0.15', '-c:a', 'pcm_s24le', audio_file)
            media = probe(video_file, tools)
            video, aac = media.streams
            self.assertEqual((video.level, video.coded_width, video.coded_height), (31, 96, 64))
            self.assertEqual((video.sample_aspect_ratio, video.display_aspect_ratio), ('4:3', '2:1'))
            self.assertAlmostEqual(video.avg_frame_rate, 24000 / 1001)
            self.assertAlmostEqual(video.r_frame_rate, 24000 / 1001)
            self.assertEqual((video.color_range, video.color_space, video.color_transfer, video.color_primaries),
                             ('tv', 'bt709', 'bt709', 'bt709'))
            self.assertEqual((video.codec_tag, video.codec_tag_hex), ('avc1', '0x31637661'))
            self.assertEqual((aac.codec_tag, aac.codec_tag_hex, aac.sample_fmt, aac.language),
                             ('mp4a', '0x6134706d', 'fltp', 'jpn'))
            self.assertIsNone(aac.bits_per_sample)
            self.assertGreater(video.nb_frames, 0)
            self.assertEqual(media.start_time, 0)
            pcm, = probe(audio_file, tools).streams
            self.assertEqual((pcm.bits_per_sample, pcm.bits_per_raw_sample, pcm.reported_bits_per_sample, pcm.sample_fmt),
                             (24, 24, 24, 's32'))


if __name__ == '__main__':
    unittest.main()
