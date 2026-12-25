"""Real-media acceptance tests. Set FORMAT_FACTORY_FFMPEG_DIR if the tools aren't on PATH."""
import hashlib
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from format_core import CoreError, Request, capabilities, discover_tools, make_plan, probe, run_plan


class RealMediaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = os.environ.get('FORMAT_FACTORY_FFMPEG_DIR')
        try:
            cls.tools = discover_tools(folder)
        except CoreError as e:
            if folder or e.code != 'TOOLS_MISSING':
                raise
            cls.tools = None
            return
        cls.caps = capabilities(cls.tools)

    def setUp(self):
        if self.tools is None:
            self.skipTest('需要真实的 ffmpeg + ffprobe；可设置 FORMAT_FACTORY_FFMPEG_DIR')
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def ffmpeg(self, *args):
        result = subprocess.run([self.tools.ffmpeg, '-hide_banner', '-loglevel', 'error', '-nostdin', '-n', *map(str, args)],
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=30, shell=False)
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', 'replace'))
        return result.stdout

    def require_encoders(self, *names):
        missing = set(names) - self.caps.encoders
        if missing:
            self.skipTest('此工具构建缺少测试所需编码器：' + ', '.join(sorted(missing)))

    def test_h264_aac_mp4_mkv_mp4_round_trip_without_encoders(self):
        self.require_encoders('libx264', 'aac')  # only needed to synthesize the input
        source = self.root / '原 片.mp4'
        self.ffmpeg('-f', 'lavfi', '-i', 'color=c=blue:s=64x64:r=10:d=0.6', '-f', 'lavfi', '-i',
                    'sine=frequency=440:sample_rate=48000:duration=0.6', '-map', '0:v', '-map', '1:a',
                    '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-shortest', source)
        original_hash = hashlib.sha256(source.read_bytes()).digest()
        path = source
        for fmt in ('mkv', 'mp4'):
            media = probe(path, self.tools)
            plan = make_plan(media, Request('remux', fmt), self.caps)
            self.assertTrue(plan.ready, plan.issues)
            self.assertTrue(all(t.action == 'copy' for t in plan.outputs[0].tracks))
            path, = run_plan(plan, self.tools, self.root)
            self.assertEqual([s.codec for s in probe(path, self.tools).streams], ['h264', 'aac'])
        self.assertNotEqual(path, source)
        self.assertEqual(original_hash, hashlib.sha256(source.read_bytes()).digest())

    def test_selected_flac_track_has_identical_decoded_samples(self):
        self.require_encoders('flac', 'pcm_s32le')
        source = self.root / '两种不同频率.mkv'
        self.ffmpeg('-f', 'lavfi', '-i', 'sine=frequency=220:sample_rate=48000:duration=0.5',
                    '-f', 'lavfi', '-i', 'sine=frequency=880:sample_rate=48000:duration=0.5',
                    '-map', '0:a', '-map', '1:a', '-c:a', 'flac',
                    '-metadata:s:a:0', 'language=eng', '-metadata:s:a:1', 'language=jpn', source)
        media = probe(source, self.tools)
        idx = next(s.index for s in media.streams if s.language == 'jpn')
        plan = make_plan(media, Request('extract', indices=(idx,)), self.caps)
        self.assertTrue(plan.ready, plan.issues)
        out, = run_plan(plan, self.tools)

        def samples(path, index):
            raw = self.ffmpeg('-i', path, '-map', f'0:{index}', '-c:a', 'pcm_s32le', '-f', 's32le', 'pipe:1')
            return len(raw) // 4, hashlib.sha256(raw).digest()  # both generated tracks are mono

        expected = samples(source, idx)
        self.assertGreater(expected[0], 0)
        self.assertNotEqual(expected, samples(source, media.streams[0].index))
        self.assertEqual(samples(out, 0), expected)

    def test_aac_to_mp3_requires_explicit_transcode(self):
        self.require_encoders('aac', 'libmp3lame')
        source = self.root / '声音.m4a'
        self.ffmpeg('-f', 'lavfi', '-i', 'sine=duration=0.5', '-c:a', 'aac', source)
        media = probe(source, self.tools)
        self.assertFalse(make_plan(media, Request('extract', 'mp3'), self.caps).ready)
        plan = make_plan(media, Request('transcode', 'mp3'), self.caps)
        self.assertTrue(plan.ready, plan.issues)
        self.assertEqual(plan.outputs[0].tracks[0].encoder, 'libmp3lame')
        out, = run_plan(plan, self.tools)
        self.assertEqual(probe(out, self.tools).streams[0].codec, 'mp3')
