"""Real FFmpeg stream-selection, container-compatibility and explicit-transcode tests."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from format_core import CoreError, Request, capabilities, discover_tools, make_plan, probe, run_plan


_FFMETADATA = ''';FFMETADATA1
[CHAPTER]
TIMEBASE=1/1000
START=0
END=250
title=Part 1
[CHAPTER]
TIMEBASE=1/1000
START=250
END=500
title=Part 2
'''


_ASS = '''[Script Info]
ScriptType: v4.00+
PlayResX: 64
PlayResY: 64
[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,10,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,1,0,2,0,0,0,1
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.00,0:00:00.40,Default,,0,0,0,,Caption
'''


def _core(fn, *args, **kwargs):
    """Include the tool's diagnostic tail in unittest failures (not just CoreError.message)."""
    try:
        return fn(*args, **kwargs)
    except CoreError as exc:
        raise AssertionError(f'{fn.__name__}: [{exc.code}] {exc}\n{exc.detail}') from exc


def _tone(hz):
    return f'sine=frequency={hz}:sample_rate=48000:duration=0.5'


class RealTrackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = os.environ.get('FORMAT_FACTORY_FFMPEG_DIR')
        cls.skip_reason = None
        try:
            cls.tools = discover_tools(folder)
        except CoreError as exc:
            if folder is None and exc.code == 'TOOLS_MISSING':
                cls.skip_reason = f'PATH 中无完整的 FFmpeg/ffprobe；可设置 FORMAT_FACTORY_FFMPEG_DIR。{exc}'
                return
            # Even an explicitly configured empty/incorrect directory is an error, NOT a skip.
            raise AssertionError(f'FORMAT_FACTORY_FFMPEG_DIR={folder!r}: [{exc.code}] {exc}\n{exc.detail}') from exc
        cls.caps = _core(capabilities, cls.tools)

    def setUp(self):
        if self.skip_reason is not None:
            self.skipTest(self.skip_reason)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def _require(self, *, encoders, muxers):
        missing = ([f'encoder:{n}' for n in encoders if n not in self.caps.encoders] +
                   [f'muxer:{n}' for n in muxers if n not in self.caps.muxers])
        if missing:
            self.skipTest('当前 FFmpeg 构建缺少本用例所需能力：' + ', '.join(missing))

    def _command(self, *args):
        argv = list(map(str, args))
        try:
            p = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=30, shell=False)
        except subprocess.TimeoutExpired as exc:
            self.fail(f'命令超时：{argv!r}\n{(exc.stderr or b"").decode("utf-8", "replace")}')
        self.assertEqual(p.returncode, 0, f'{argv!r}\n{p.stderr.decode("utf-8", "replace")}')
        return p.stdout

    def _ffmpeg(self, *args):
        self._command(self.tools.ffmpeg, '-hide_banner', '-loglevel', 'error', '-nostdin', '-n', *args)

    def _subtitle(self):
        path = self.root / 'caption.ass'
        path.write_text(_ASS, encoding='utf-8')
        return path

    def _h264_aac(self, *, subtitle=False):
        path = self.root / 'source.mkv'
        extra_input = ['-f', 'ass', '-i', self._subtitle()] if subtitle else []
        extra_map = ['-map', '2:s:0', '-c:s', 'copy'] if subtitle else []
        self._ffmpeg('-f', 'lavfi', '-i', 'color=c=blue:s=64x64:r=8:d=0.5',
                     '-f', 'lavfi', '-i', _tone(440), *extra_input, '-map', '0:v:0', '-map', '1:a:0', *extra_map,
                     '-c:v', 'libx264', '-preset', 'ultrafast', '-threads:v', '1', '-pix_fmt', 'yuv420p',
                     '-c:a', 'aac', '-f', 'matroska', path)
        return _core(probe, path, self.tools)

    def _packet_hashes(self, path, index):
        # Bare numeric stream specifier = absolute index. Ignore PTS, muxer headers and side data.
        data = self._command(self.tools.ffprobe, '-v', 'error', '-select_streams', str(index), '-show_packets',
                             '-show_data_hash', 'sha256', '-show_entries', 'packet=stream_index,data_hash,size',
                             '-of', 'json', '-i', path)
        packets = json.loads(data)['packets']
        self.assertTrue(packets, f'{path.name} 的轨道 #{index} 没有包，不能据此判断复制成功')
        hashes = []
        for packet in packets:
            self.assertEqual(packet['stream_index'], index)
            self.assertGreater(int(packet['size']), 0, packet)
            digest = packet.get('data_hash', '').lower()
            self.assertRegex(digest, r'^sha256:[0-9a-f]{64}$', packet)
            hashes.append(digest)
        return hashes

    def _assert_copy_blocked(self, plan, index):
        self.assertFalse(plan.ready)
        self.assertEqual(plan.outputs, ())
        self.assertIn(('COPY_UNVERIFIED', index), [(i.code, i.index) for i in plan.issues], plan.issues)

    def _publish_one(self, plan):
        paths = _core(run_plan, plan, self.tools, self.root / 'output')
        self.assertEqual(len(paths), 1, paths)
        return paths[0], _core(probe, paths[0], self.tools)

    def test_second_language_aac_keeps_every_compressed_packet(self):
        self._require(encoders=('aac',), muxers=('matroska', 'ipod'))
        source = self.root / '双语.mkv'
        # Map a subtitle first, so the second audio ordinal (1) is NOT its absolute input index.
        self._ffmpeg('-f', 'lavfi', '-i', _tone(311), '-f', 'lavfi', '-i', _tone(937),
                     '-f', 'ass', '-i', self._subtitle(), '-map', '2:s:0', '-map', '0:a:0', '-map', '1:a:0',
                     '-c:s', 'copy', '-c:a', 'aac', '-b:a', '80k', '-metadata:s:a:0', 'language=ita',
                     '-metadata:s:a:1', 'language=jpn', '-f', 'matroska', source)
        media = _core(probe, source, self.tools)
        audio = [s for s in media.streams if s.kind == 'audio']
        self.assertEqual([(s.language, s.codec) for s in audio], [('ita', 'aac'), ('jpn', 'aac')])
        chosen = next(s for s in audio if s.language == 'jpn')
        self.assertNotEqual(chosen.index, audio.index(chosen))
        plan = make_plan(media, Request('extract', indices=(chosen.index,)), self.caps)
        self.assertTrue(plan.ready, plan.issues)
        spec, = plan.outputs
        self.assertEqual((spec.format, spec.muxer), ('m4a', 'ipod'))
        self.assertEqual([(t.index, t.action) for t in spec.tracks], [(chosen.index, 'copy')])
        out, actual = self._publish_one(plan)
        self.assertEqual(out.suffix, '.m4a')
        self.assertEqual([(s.kind, s.codec) for s in actual.streams], [('audio', 'aac')])
        expected = self._packet_hashes(source, chosen.index)
        self.assertNotEqual(self._packet_hashes(source, audio[0].index), expected, '对照轨道不应具有相同的 AES/AAC 包')
        self.assertEqual(self._packet_hashes(out, actual.streams[0].index), expected)

    def test_mp4_remux_rejects_ass_until_explicit_exclusion(self):
        self._require(encoders=('libx264', 'aac'), muxers=('matroska', 'mp4'))
        media = self._h264_aac(subtitle=True)
        self.assertEqual([(s.kind, s.codec) for s in media.streams], [('video', 'h264'), ('audio', 'aac'), ('subtitle', 'ass')])
        video, audio, subtitle = media.streams
        self._assert_copy_blocked(make_plan(media, Request('remux', 'mp4'), self.caps), subtitle.index)
        plan = make_plan(media, Request('remux', 'mp4', indices=(video.index, audio.index)), self.caps)
        self.assertTrue(plan.ready, plan.issues)
        self.assertEqual(plan.excluded, (subtitle.index,))
        self.assertEqual([(t.index, t.action) for t in plan.outputs[0].tracks], [(video.index, 'copy'), (audio.index, 'copy')])
        out, actual = self._publish_one(plan)
        self.assertEqual(out.suffix, '.mp4')
        self.assertTrue({'mov', 'mp4'}.intersection(actual.format_names), actual.format_names)
        self.assertEqual([(s.kind, s.codec) for s in actual.streams], [('video', 'h264'), ('audio', 'aac')])

    def test_webm_requires_explicit_audio_transcode_and_publishes_vp9_opus(self):
        self._require(encoders=('libx264', 'aac', 'libvpx-vp9', 'libopus'), muxers=('matroska', 'webm'))
        media = self._h264_aac()
        self.assertEqual([(s.kind, s.codec) for s in media.streams], [('video', 'h264'), ('audio', 'aac')])
        video, audio = media.streams
        self._assert_copy_blocked(make_plan(media, Request('transcode', 'webm'), self.caps), audio.index)
        plan = make_plan(media, Request('transcode', 'webm', encode_audio=True), self.caps)
        self.assertTrue(plan.ready, plan.issues)
        spec, = plan.outputs
        self.assertEqual(spec.muxer, 'webm')
        self.assertEqual([(t.index, t.encoder, t.output_codec) for t in spec.tracks],
                         [(video.index, 'libvpx-vp9', 'vp9'), (audio.index, 'libopus', 'opus')])
        out, actual = self._publish_one(plan)
        self.assertEqual(out.suffix, '.webm')
        self.assertTrue({'matroska', 'webm'}.intersection(actual.format_names), actual.format_names)
        self.assertEqual([(s.kind, s.codec) for s in actual.streams], [('video', 'vp9'), ('audio', 'opus')])
        for s in actual.streams:
            self._packet_hashes(out, s.index)  # not just two empty stream headers

    def test_chapters_survive_mkv_to_mp4_remux(self):
        self._require(encoders=('libx264', 'aac'), muxers=('matroska', 'mp4'))
        meta = self.root / 'chapters.txt'
        meta.write_text(_FFMETADATA, encoding='utf-8')
        source = self.root / '带章节.mkv'
        self._ffmpeg('-f', 'lavfi', '-i', 'color=c=blue:s=64x64:r=8:d=0.5',
                     '-f', 'lavfi', '-i', _tone(440), '-f', 'ffmetadata', '-i', meta,
                     '-map', '0:v:0', '-map', '1:a:0', '-map_chapters', '2',
                     '-c:v', 'libx264', '-preset', 'ultrafast', '-threads:v', '1', '-pix_fmt', 'yuv420p',
                     '-c:a', 'aac', '-f', 'matroska', source)
        media = _core(probe, source, self.tools)
        self.assertEqual(len(media.chapters), 2, media.chapters)
        plan = make_plan(media, Request('remux', 'mp4'), self.caps)
        self.assertTrue(plan.ready, plan.issues)
        out, actual = self._publish_one(plan)
        self.assertEqual(out.suffix, '.mp4')
        self.assertEqual(len(actual.chapters), 2, actual.chapters)

    def test_mp4_cover_art_preserved_on_remux_and_video_transcode(self):
        self._require(encoders=('libx264', 'aac', 'mjpeg'), muxers=('mp4',))
        cover = self.root / 'cover.jpg'
        self._ffmpeg('-f', 'lavfi', '-i', 'color=c=red:s=32x32:d=0.1', '-frames:v', '1', '-c:v', 'mjpeg', cover)
        source = self.root / '带封面.mp4'
        self._ffmpeg('-f', 'lavfi', '-i', 'color=c=blue:s=64x64:r=8:d=0.5',
                     '-f', 'lavfi', '-i', _tone(440), '-i', cover,
                     '-map', '0:v:0', '-map', '1:a:0', '-map', '2:v:0',
                     '-c:v:0', 'libx264', '-preset', 'ultrafast', '-threads:v', '1', '-pix_fmt', 'yuv420p',
                     '-c:a:0', 'aac', '-c:v:1', 'copy', '-disposition:v:1', 'attached_pic',
                     '-f', 'mp4', source)
        media = _core(probe, source, self.tools)
        self.assertEqual([(s.kind, s.codec, s.attached_pic) for s in media.streams],
                         [('video', 'h264', False), ('audio', 'aac', False), ('video', 'mjpeg', True)])
        for mode, expected_encoders in (('remux', [None, None, None]), ('transcode', ['libx264', None, None])):
            with self.subTest(mode=mode):
                plan = make_plan(media, Request(mode, 'mp4'), self.caps)
                self.assertTrue(plan.ready, plan.issues)
                self.assertEqual([t.encoder for t in plan.outputs[0].tracks], expected_encoders)
                _, actual = self._publish_one(plan)
                self.assertEqual([(s.kind, s.codec, s.attached_pic) for s in actual.streams],
                                 [('video', 'h264', False), ('audio', 'aac', False), ('video', 'mjpeg', True)])

    def test_opus_extract_keeps_compressed_packets_and_audio_transcode_presets_work(self):
        self._require(encoders=('libvpx-vp9', 'libopus', 'flac', 'pcm_s16le'), muxers=('webm', 'opus', 'flac', 'wav'))
        source = self.root / '网页视频.webm'
        self._ffmpeg('-f', 'lavfi', '-i', 'color=c=green:s=64x64:r=8:d=0.4',
                     '-f', 'lavfi', '-i', _tone(523), '-map', '0:v:0', '-map', '1:a:0',
                     '-c:v', 'libvpx-vp9', '-b:v', '0', '-crf', '40', '-c:a', 'libopus', '-f', 'webm', source)
        media = _core(probe, source, self.tools)
        audio = next(s for s in media.streams if s.kind == 'audio')
        extract_plan = make_plan(media, Request('extract'), self.caps)
        self.assertTrue(extract_plan.ready, extract_plan.issues)
        self.assertEqual((extract_plan.outputs[0].format, extract_plan.outputs[0].muxer), ('opus', 'opus'))
        out_opus, actual_opus = self._publish_one(extract_plan)
        self.assertEqual(out_opus.suffix, '.opus')
        self.assertEqual([(s.kind, s.codec) for s in actual_opus.streams], [('audio', 'opus')])
        self.assertEqual(self._packet_hashes(out_opus, actual_opus.streams[0].index),
                         self._packet_hashes(source, audio.index))

        for fmt, expected_codec in (('flac', 'flac'), ('wav', 'pcm_s16le')):
            with self.subTest(fmt=fmt):
                plan = make_plan(media, Request('transcode', fmt), self.caps)
                self.assertTrue(plan.ready, plan.issues)
                out, actual = self._publish_one(plan)
                self.assertEqual(out.suffix, f'.{fmt}')
                self.assertEqual([(s.kind, s.codec) for s in actual.streams], [('audio', expected_codec)])

    def _run_cli(self, *args):
        tools_dir = str(Path(self.tools.ffmpeg).parent)
        p = subprocess.run([sys.executable, '-B', '-m', 'format_core', *args[:1], '--tools-dir', tools_dir, *args[1:]],
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=60, shell=False)
        text = p.stdout.decode('utf-8')
        rows = [json.loads(line) for line in text.splitlines() if line]
        return p.returncode, rows, p.stderr.decode('utf-8', 'replace')

    def test_cli_end_to_end_probe_plan_expect_plan_and_batch(self):
        self._require(encoders=('libx264', 'aac'), muxers=('matroska', 'mp4', 'ipod'))
        blocked_src = self._h264_aac(subtitle=True).source
        clean_src = self.root / '中文 样片.mkv'
        self._ffmpeg('-f', 'lavfi', '-i', 'color=c=blue:s=64x64:r=8:d=0.4',
                     '-f', 'lavfi', '-i', _tone(660), '-map', '0:v:0', '-map', '1:a:0',
                     '-c:v', 'libx264', '-preset', 'ultrafast', '-threads:v', '1', '-pix_fmt', 'yuv420p',
                     '-c:a', 'aac', '-f', 'matroska', clean_src)

        code, tool_rows, stderr = self._run_cli('tools')
        self.assertEqual(code, 0, stderr)
        self.assertEqual(tool_rows[0]['type'], 'tools')
        self.assertIn('mp4', tool_rows[0]['muxers'])
        self.assertIn('libx264', tool_rows[0]['encoders'])

        code, rows, stderr = self._run_cli('probe', str(clean_src))
        self.assertEqual(code, 0, stderr)
        self.assertEqual(rows[0]['type'], 'media')
        self.assertEqual([s['codec'] for s in rows[0]['streams']], ['h264', 'aac'])

        code, plan_rows, stderr = self._run_cli('plan', '--mode', 'extract', str(clean_src))
        self.assertEqual(code, 0, stderr)
        token = plan_rows[0]['plan_id']
        out_dir = self.root / 'cli输出'

        code, run_rows, stderr = self._run_cli('run', '--mode', 'extract', '--out-dir', str(out_dir),
                                               '--expect-plan', token, str(clean_src))
        self.assertEqual(code, 0, stderr)
        result = run_rows[-1]
        self.assertTrue(result['ok'], result)
        self.assertEqual(len(result['published']), 1)
        published_file = Path(result['published'][0])
        self.assertTrue(published_file.is_file())
        self.assertEqual(published_file.suffix, '.m4a')

        # Mutate the source mtime so the cached preview plan_id is stale.
        st = clean_src.stat()
        os.utime(clean_src, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
        code, stale_rows, _ = self._run_cli('run', '--mode', 'extract', '--out-dir', str(out_dir),
                                            '--expect-plan', token, str(clean_src))
        self.assertEqual(code, 1)
        self.assertEqual(stale_rows[-1]['error']['code'], 'PLAN_CHANGED')
        self.assertEqual(list(out_dir.iterdir()), [published_file])

        # Batch: blocked MKV (ASS -> MP4) + valid MKV -> MP4.
        batch_dir = self.root / 'batch输出'
        code, batch_rows, _ = self._run_cli('run', '--mode', 'remux', '--target', 'mp4', '--out-dir', str(batch_dir),
                                            str(blocked_src), str(clean_src))
        self.assertEqual(code, 1)
        results = [r for r in batch_rows if r['type'] == 'result']
        self.assertEqual([(r['input_index'], r['ok']) for r in results], [(0, False), (1, True)])
        self.assertEqual(results[0]['error']['code'], 'PLAN_BLOCKED')
        self.assertTrue(Path(results[1]['published'][0]).is_file())
