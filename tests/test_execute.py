import io
import subprocess
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from format_core.execute import _run_ffmpeg, build_argv, run_plan, verify_output
from format_core.model import (Chapter, CoreError, Issue, MediaInfo, OutputSpec, Plan, Request,
                               SourceStamp, Stream, Tools, TrackAction)


class ExecutorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = self.root / '电影 & 两轨.mkv'
        self.src.write_bytes(b'original bytes')
        st = self.src.stat()
        self.media = MediaInfo(self.src, ('matroska', 'webm'), (
            Stream(0, 'video', 'h264'), Stream(2, 'audio', 'aac', channels=2, sample_rate=48000),
            Stream(5, 'audio', 'flac', channels=1, sample_rate=44100)),
            2.0, (), SourceStamp(st.st_size, st.st_mtime_ns))
        self.aac = OutputSpec('m4a', 'ipod', (TrackAction(2, 'audio', 'aac', 'aac'),), False, '.a2')
        self.flac = OutputSpec('flac', 'flac', (TrackAction(5, 'audio', 'flac', 'flac'),), False, '.a5')
        self.plan = Plan(self.media, Request('extract'), (self.aac, self.flac), excluded=(0,))
        self.out = self.root / '输出 空格'
        self.tools = Tools()

    def fake_run(self, argv, cancel, progress):
        Path(argv[-1]).write_bytes(b'product')
        progress({'out_time_ms': '1500000', 'speed': '2x', 'total_size': '123'})
        progress({'out_time_us': '2200000', 'progress': 'end'})

    def fake_probe(self, path, tools):
        if path.suffix == '.flac':
            return MediaInfo(path, ('flac',), (replace(self.media.streams[2], index=0),))
        return MediaInfo(path, ('mov', 'mp4', 'm4a'), (replace(self.media.streams[1], index=0),))

    def test_argv_explicit_mapping_and_no_audio_change(self):
        dest = self.out / '语音 & 配乐.m4a'
        args = build_argv(self.tools, self.media, self.aac, dest)
        for a, b in [('-map', '0:2'), ('-c:0', 'copy'), ('-f', 'ipod'), ('-map_chapters', '-1'),
                     ('-protocol_whitelist', 'file'), ('-i', str(self.src))]:
            self.assertEqual(args[args.index(a) + 1], b)
        self.assertEqual(args[-1], str(dest))
        self.assertIn('-n', args)
        self.assertTrue({'-ac', '-ar', '-af', '-b:a', '-y'}.isdisjoint(args))

    def test_multi_output_index_scope_for_video_encode_audio_copy(self):
        spec = OutputSpec('mp4', 'mp4', (TrackAction(0, 'video', 'h264', 'h264', 'libx264'),
                                        self.aac.tracks[0]), True)
        args = build_argv(self.tools, self.media, spec, Path('tmp.mp4'))
        self.assertEqual([args[i+1] for i, v in enumerate(args) if v == '-map'], ['0:0', '0:2'])
        self.assertEqual(args[args.index('-c:0')+1], 'libx264')
        self.assertEqual(args[args.index('-c:1')+1], 'copy')

    def test_verify_then_publish_progress_and_collision(self):
        self.out.mkdir()
        old = self.out / f'{self.src.stem}.a2.m4a'
        old.write_bytes(b'existing')
        events = []
        with patch('format_core.execute._run_ffmpeg', self.fake_run), patch('format_core.execute.probe', self.fake_probe):
            files = run_plan(self.plan, self.tools, self.out, on_event=events.append)
        self.assertEqual(old.read_bytes(), b'existing')
        self.assertEqual(files[0].name, f'{self.src.stem}.a2 (2).m4a')
        self.assertEqual(files[1].name, f'{self.src.stem}.a5.flac')
        self.assertEqual([p.read_bytes() for p in files], [b'product'] * 2)
        self.assertFalse(list(self.out.glob('.format-core-*')))
        self.assertEqual([e.kind for e in events if e.output_index == 0], ['started', 'progress', 'progress', 'published'])
        self.assertEqual(events[1].fraction, .75)
        self.assertEqual(events[1].output_bytes, 123)
        self.assertLess(events[2].fraction, 1)
        self.assertEqual(events[3].path, files[0])

    def test_unknown_duration_has_no_fabricated_fraction(self):
        events = []
        plan = replace(self.plan, media=replace(self.media, duration=None), outputs=(self.aac,))
        with patch('format_core.execute._run_ffmpeg', self.fake_run), patch('format_core.execute.probe', self.fake_probe):
            run_plan(plan, self.tools, self.out, on_event=events.append)
        self.assertTrue(all(e.fraction is None for e in events if e.kind == 'progress'))

    def test_cancellation_between_outputs_returns_published_prefix(self):
        cancel = threading.Event()
        events = []

        def handler(event):
            events.append(event)
            if event.kind == 'published':
                cancel.set()

        with patch('format_core.execute._run_ffmpeg', self.fake_run), patch('format_core.execute.probe', self.fake_probe):
            with self.assertRaises(CoreError) as err:
                run_plan(self.plan, self.tools, self.out, on_event=handler, cancel=cancel)
        self.assertEqual(err.exception.code, 'CANCELLED')
        self.assertEqual(tuple(self.out.iterdir()), err.exception.published)
        self.assertEqual(len(err.exception.published), 1)
        self.assertEqual(events[-1].kind, 'cancelled')
        self.assertEqual(self.src.read_bytes(), b'original bytes')

    def test_verification_rejects_wrong_channels_and_leaves_no_final_file(self):
        wrong = MediaInfo(Path('out.m4a'), ('mov',), (Stream(0, 'audio', 'aac', channels=1, sample_rate=48000),))
        with patch('format_core.execute._run_ffmpeg', self.fake_run), patch('format_core.execute.probe', return_value=wrong):
            with self.assertRaises(CoreError) as err:
                run_plan(self.plan, self.tools, self.out)
        self.assertEqual(err.exception.code, 'VERIFY_FAILED')
        self.assertEqual(list(self.out.iterdir()), [])

    def test_blocked_source_changed_and_early_cancel_never_launch(self):
        cancel = threading.Event()
        cancel.set()
        with patch('format_core.execute._run_ffmpeg') as launch:
            for plan, flag, code in [(replace(self.plan, issues=(Issue('ERR', '不兼容'),)), None, 'PLAN_BLOCKED'),
                                     (self.plan, cancel, 'CANCELLED'),
                                     (replace(self.plan, media=replace(self.media, stamp=None)), None, 'UNPROBED_SOURCE')]:
                with self.subTest(code=code), self.assertRaises(CoreError) as err:
                    run_plan(plan, self.tools, self.out, cancel=flag)
                self.assertEqual(err.exception.code, code)
            self.src.write_bytes(b'changed input')
            with self.assertRaises(CoreError) as err:
                run_plan(self.plan, self.tools, self.out)
            self.assertEqual(err.exception.code, 'SOURCE_CHANGED')
            launch.assert_not_called()
        self.assertFalse(self.out.exists())

    def test_ffmpeg_failure_removes_partial_stage_not_source(self):
        def fail(argv, cancel, progress):
            Path(argv[-1]).write_bytes(b'partial')
            raise CoreError('FFMPEG_FAILED', '写入错误')
        with patch('format_core.execute._run_ffmpeg', fail), self.assertRaises(CoreError) as err:
            run_plan(self.plan, self.tools, self.out)
        self.assertEqual(err.exception.code, 'FFMPEG_FAILED')
        self.assertEqual(list(self.out.iterdir()), [])
        self.assertEqual(self.src.read_bytes(), b'original bytes')

    def test_only_known_quicktime_chapter_track_can_be_extra(self):
        src = replace(self.media, chapters=(Chapter(0, 2, '第一章'),))
        spec = OutputSpec('mp4', 'mp4', self.aac.tracks, True)
        data = Stream(1, 'data', 'bin_data', codec_tag='text')
        actual = MediaInfo(self.out, ('mov',), (self.media.streams[1], data), chapters=src.chapters)
        verify_output(src, spec, actual)
        with self.assertRaises(CoreError):
            verify_output(src, spec, replace(actual, streams=(self.media.streams[1], replace(data, codec_tag='gpmd'))))


class SimulatedProcess:
    def __init__(self, code=0):
        self.stdout = io.BytesIO(b'out_time_us=1000\nprogress=continue\nprogress=end\n')
        self.stderr = io.BytesIO(b'x' * 30000 + b'diagnostic-tail')
        self.returncode = None
        self.code = code
        self.terminated = False

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        self.returncode = self.code
        return self.code

    def terminate(self):
        self.terminated = True
        self.code = -1


class ProcessTests(unittest.TestCase):
    def test_pipe_blocks_stderr_tail_and_code(self):
        proc = SimulatedProcess(code=1)
        seen = []
        with patch.object(subprocess, 'Popen', return_value=proc) as start, self.assertRaises(CoreError) as err:
            _run_ffmpeg(['ffmpeg'], None, seen.append)
        self.assertFalse(start.call_args.kwargs['shell'])
        self.assertEqual(seen[0]['out_time_us'], '1000')
        self.assertEqual(err.exception.code, 'FFMPEG_FAILED')
        self.assertTrue(err.exception.detail.endswith('diagnostic-tail'))
        self.assertLessEqual(len(err.exception.detail), 16384)
        self.assertTrue(proc.stdout.closed and proc.stderr.closed)

    def test_cancel_active_child_and_reap_it(self):
        proc = SimulatedProcess()
        cancel = threading.Event()
        with patch.object(subprocess, 'Popen', return_value=proc), self.assertRaises(CoreError) as err:
            _run_ffmpeg(['ffmpeg'], cancel, lambda p: cancel.set())
        self.assertEqual(err.exception.code, 'CANCELLED')
        self.assertTrue(proc.terminated)
        self.assertIsNotNone(proc.poll())
