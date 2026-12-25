"""Measured lower bounds may shorten a failed pass, never a published one."""
from dataclasses import replace
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from format_core import CoreError, Plan, Request, Tools, make_plan, run_plan
from format_core.model import Capabilities, MediaInfo, OutputSpec, SourceStamp, Stream, TrackAction
from format_core.video import video_estimate
from format_core.video_execute import SizeForecast, SizeRetry


class SizeFeedback(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        source = Path(tmp.name).resolve() / "source.mp4"
        source.write_bytes(bytes(100_000))
        self.out = source.parent / "out"
        self.media = MediaInfo(source, ("mp4",), (
            Stream(0, "video", "h264", bit_rate=64_000, width=320, height=240),
            Stream(1, "audio", "aac", bit_rate=16_000)), duration=10,
            stamp=SourceStamp(source.stat().st_size, source.stat().st_mtime_ns))
        self.video = TrackAction(0, "video", "h264", "h264", "libx264", video_rate_mode="size",
                                 video_threads=4, video_bitrate_kbps=64)
        self.audio = TrackAction(1, "audio", "aac", "aac")
        self.spec = OutputSpec("mp4", "mp4", (self.video, self.audio), True, video_target_bytes=100_000)
        self.plan = Plan(self.media, Request("transcode", "mp4", video_rate_mode="size",
                                           video_target_bytes=100_000), (self.spec,))

    def test_packet_tables_adjust_tight_targets_only(self):
        video = replace(self.media.streams[0], nb_frames=600, duration=10, avg_frame_rate=60, bit_rate=500_000)
        audio = replace(self.media.streams[1], nb_frames=470, sample_rate=48000, bit_rate=128_000)
        media = replace(self.media, streams=(video, audio), stamp=SourceStamp(300_000, 1))
        unknown = replace(media, streams=(replace(video, nb_frames=None), replace(audio, nb_frames=None)))
        caps = Capabilities(frozenset({"mp4"}), frozenset({"libx264", "aac"}))

        def preview(clip, target):
            req = replace(self.plan.request, video_target_bytes=target)
            plan = make_plan(clip, req, caps)
            self.assertTrue(plan.ready, plan.issues)
            return video_estimate(plan)

        tight, default = preview(media, 300_000), preview(unknown, 300_000)
        self.assertLess(tight["video_kbps"], default["video_kbps"])
        self.assertLessEqual(tight["output_bytes"], 300_000)
        self.assertEqual(preview(media, 2_000_000), preview(unknown, 2_000_000))
        bogus = replace(media, streams=(replace(video, nb_frames=100_000_000), audio))
        self.assertEqual(preview(bogus, 300_000), default)

    def test_verified_aac_counted_once_and_only_real_excess_shortens_pass(self):
        forecast = SizeForecast.first_pass(self.media, self.spec, 300)
        chunks = ((100, 12_000, 0), (3000, 8_000, 4))
        forecast.measure_part(100, 60_000, chunks)  # projection far over, actual below cap
        forecast.measure_part(200, 20_000, chunks)  # exactly at target
        with self.assertRaises(SizeRetry) as retry:
            forecast.measure_part(250, 1, chunks)
        video, audio = retry.exception.spec.tracks
        self.assertIs(audio, self.audio)
        self.assertTrue(10 <= video.video_bitrate_kbps < self.video.video_bitrate_kbps)
        self.assertEqual(video, replace(self.video, video_bitrate_kbps=video.video_bitrate_kbps))
        for mode in ("cbr", "vbr", "quality", "source"):
            spec = replace(self.spec, tracks=(replace(self.video, video_rate_mode=mode), self.audio))
            self.assertIsNone(SizeForecast.first_pass(self.media, spec, 300))

    def test_segmented_retry_never_joins_the_oversized_partial(self):
        video = replace(self.video, video_rate_mode="smart")
        spec = replace(self.spec, tracks=(video, self.audio))
        media = replace(self.media, duration=100, streams=(
            replace(self.media.streams[0], avg_frame_rate=30, nb_frames=3000), self.media.streams[1]))
        plan = Plan(media, Request("transcode", "mp4", video_rate_mode="smart"), (spec,))
        calls = []

        def encode(tools, source, attempt, layout, path, cancel, progress, live, *, gpu, checkpoints):
            calls.append(attempt)
            if len(calls) == 1:
                checkpoints.measure_part(1500, 82_000, ((100, 20_000, 0),))
                self.fail("an already oversized payload should not encode the tail")
            self.assertIsNone(checkpoints.measure_part)
            size = 105_000 if len(calls) == 2 else 97_000
            path.write_bytes(bytes(size))
            return size, replace(self.media, streams=(replace(self.media.streams[0], bit_rate=72_000),
                                                     self.media.streams[1]))

        with patch("format_core.execute.segments.scan_index", return_value=3000), \
                patch("format_core.execute._encode_and_verify", side_effect=encode):
            path, = run_plan(plan, Tools(), self.out)
        self.assertEqual(path.stat().st_size, 97_000)
        rates = [attempt.tracks[0].video_bitrate_kbps for attempt in calls]
        self.assertEqual(len(set(rates)), 3)
        self.assertEqual(rates, sorted(rates, reverse=True))
        self.assertEqual(list(self.out.iterdir()), [path])

    def test_whole_file_requires_both_progress_and_real_written_bytes(self):
        events, calls = [], []

        def run(args, cancel, progress):
            path = Path(args[-1])
            calls.append(path)
            if len(calls) == 1:
                path.write_bytes(bytes(70_000))
                block = {"out_time_us": "7000000", "progress": "continue", "total_size": "103000"}
                progress(block)  # premature size reporting
                path.write_bytes(bytes(103_000))
                progress({**block, "total_size": "70000"})  # stale counter
                progress(block)
                self.fail("skipped tail still encoded")
            self.assertFalse(calls[0].exists())
            path.write_bytes(bytes(95_000))

        with patch("format_core.execute._run_ffmpeg", run), \
                patch("format_core.execute.probe", return_value=self.media) as probe:
            path, = run_plan(self.plan, Tools(), self.out, on_event=events.append)
        self.assertEqual(len(calls), 2)
        self.assertEqual(probe.call_count, 1)
        self.assertEqual([e.output_bytes for e in events if e.kind == "published"], [95_000])
        self.assertEqual(list(self.out.iterdir()), [path])

    def test_cancellation_has_priority_over_early_retry(self):
        stop = threading.Event()

        def run(args, cancel, progress):
            Path(args[-1]).write_bytes(bytes(103_000))
            progress({"out_time_us": "7000000", "progress": "continue", "total_size": "103000"})

        with patch("format_core.execute._run_ffmpeg", side_effect=run) as runner, \
                self.assertRaises(CoreError) as err:
            run_plan(self.plan, Tools(), self.out, cancel=stop,
                     on_event=lambda e: stop.set() if e.output_bytes else None)
        self.assertEqual(err.exception.code, "CANCELLED")
        self.assertEqual(runner.call_count, 1)
        self.assertEqual(list(self.out.iterdir()), [])
