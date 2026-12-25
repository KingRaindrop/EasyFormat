"""Synthetic timelines and short real FFmpeg samples. No system Recycle Bin calls."""
from dataclasses import replace
from pathlib import Path
import subprocess
import tempfile
import unittest

from format_core import discover_tools, probe
from format_core.execute import _ffmpeg_head, _run_ffmpeg, verify_output
from format_core.media_verify import replacement_notice
from format_core.model import CoreError, MediaInfo, OutputSpec, Stream, TrackAction


class TimelineTests(unittest.TestCase):
    def setUp(self):
        self.video = Stream(0, "video", "h264", nb_frames=3600, duration=120, avg_frame_rate=30, r_frame_rate=30)
        self.audio = Stream(1, "audio", "aac", duration=115, sample_rate=48000, channels=2)
        self.source = MediaInfo(Path("input.mkv"), ("matroska",), (self.video, self.audio), 120)
        self.actual = replace(self.source, source=Path("output.mp4"), format_names=("mp4",))
        self.v = TrackAction(0, "video", "h264", "h264", "libx264")
        self.a = TrackAction(1, "audio", "aac", "aac")
        self.spec = OutputSpec("mp4", "mp4", (self.v, self.a), True)

    def test_missing_video_or_audio_hidden_by_an_intact_other_track(self):
        for i in (0, 1):
            streams = list(self.actual.streams)
            streams[i] = replace(streams[i], duration=1)
            with self.subTest(i=i), self.assertRaises(CoreError) as err:
                verify_output(self.source, self.spec, replace(self.actual, streams=tuple(streams)))
            self.assertEqual(err.exception.code, "VERIFY_FAILED")
            self.assertIn("时长", str(err.exception))

    def test_container_only_durations_apply_to_complete_outputs(self):
        streams = tuple(replace(s, duration=None) for s in self.source.streams)
        with self.assertRaises(CoreError):
            verify_output(replace(self.source, streams=streams), self.spec,
                          replace(self.actual, streams=streams, duration=1))

    def test_identical_duration_does_not_mask_lost_cfr_frames(self):
        short = replace(self.video, nb_frames=30)
        with self.assertRaisesRegex(CoreError, "帧数"):
            verify_output(self.source, self.spec, replace(self.actual, streams=(short, self.audio)))

    def test_variable_or_explicit_frame_rate_and_resampling(self):
        adjusted = replace(self.video, nb_frames=2880, avg_frame_rate=24, r_frame_rate=24)
        a = replace(self.audio, sample_rate=44100, duration=115.08, nb_frames=4955)
        spec = replace(self.spec, tracks=(replace(self.v, video_fps=24),
                                         replace(self.a, encoder="aac", audio_sample_rate=44100)))
        verify_output(self.source, spec, replace(self.actual, streams=(adjusted, a)))
        vfr = replace(self.video, nb_frames=2867, avg_frame_rate=23.895)
        verify_output(self.source, self.spec, replace(self.actual, streams=(vfr, self.audio)))

    def test_audio_extraction_ignores_video_cover_and_other_languages(self):
        cover = Stream(2, "video", "mjpeg", duration=120, dispositions=("attached_pic",))
        shorter = replace(self.audio, index=3, duration=None)
        source = replace(self.source, streams=(*self.source.streams, cover, shorter))
        single = replace(self.spec, tracks=(replace(self.a, index=3),))
        actual = replace(self.actual, duration=7, streams=(replace(shorter, index=0, duration=7),))
        verify_output(source, single, actual)

    def test_cover_art_does_not_require_a_timeline_or_decoding(self):
        cover = Stream(0, "video", "mjpeg", dispositions=("attached_pic",))
        source = replace(self.source, streams=(cover, self.audio))
        target = replace(self.actual, streams=(cover, self.audio))
        spec = replace(self.spec, tracks=(TrackAction(0, "video", "mjpeg", "mjpeg"), self.a))
        commands = []
        self.assertIsNone(replacement_notice(source, spec, target, target.source, False, [], commands.append))
        self.assertEqual(len(commands), 2)
        for args in commands:
            self.assertNotIn("0:0", args)
            self.assertIn("0:1", args)

    def test_each_dub_is_checked_at_its_own_end(self):
        dub = replace(self.audio, index=2, duration=40, start_time=2)
        source = replace(self.source, streams=(*self.source.streams, dub))
        actual = replace(self.actual, streams=(*self.actual.streams, dub))
        spec = replace(self.spec, tracks=(*self.spec.tracks, replace(self.a, index=2)))
        commands = []
        self.assertIsNone(replacement_notice(source, spec, actual, actual.source, False, [], commands.append))
        seeks = [float(args[args.index("-ss") + 1]) for args in commands if "-ss" in args]
        self.assertCountEqual(seeks, [119, 114, 2, 41])

    def test_real_head_and_tail_reject_empty_decode_even_when_header_claims_longer(self):
        try:
            tools = discover_tools()
        except CoreError as exc:
            self.skipTest(str(exc))
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "样片.mp4"
            subprocess.run([tools.ffmpeg, "-nostdin", "-v", "error", "-n",
                            "-f", "lavfi", "-i", "testsrc2=s=160x96:r=30:d=4",
                            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=4",
                            "-c:v", "libx264", "-threads:v", "2", "-c:a", "aac", str(path)],
                           check=True, timeout=20, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            actual = probe(path, tools)
            calls = []

            def decode(args):
                calls.append(args)
                _run_ffmpeg(args, None, lambda _: None)

            self.assertIsNone(replacement_notice(actual, self.spec, actual, path, False, _ffmpeg_head(tools), decode))
            self.assertEqual(len(calls), 2)
            claimed = replace(actual, streams=tuple(replace(s, duration=60) for s in actual.streams), duration=60)
            reason = replacement_notice(claimed, self.spec, claimed, path, False, _ffmpeg_head(tools), decode)
            self.assertIn("首尾", reason)
            self.assertIn("保留原文件", reason)
