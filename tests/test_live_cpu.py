"""Live CPU control, delayed worker admission, resource cleanup and real HEVC joins."""
from __future__ import annotations

import subprocess
import sys
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from format_core import CoreError, Request, capabilities, discover_tools, make_plan, probe, run_plan
from format_core.execute import _run_ffmpeg
from format_core.live_cpu import LiveCpu
from format_core.model import MediaInfo, OutputSpec, Stream, TrackAction
from format_core.winload import Load


IDLE = Load(5, 40, 8 * 1024**3)
SOURCE = Stream(0, "video", "h264", width=1280, height=720, avg_frame_rate=30, r_frame_rate=30)
MEDIA = MediaInfo(Path("test.mp4"), ("mp4",), (SOURCE,), duration=90)
TRACK = TrackAction(0, "video", "h264", "hevc", "libx265", video_cpu_auto=True)
SPEC = OutputSpec("mp4", "mp4", (TRACK,), True)


class LiveRules(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.meter = Mock()
        self.meter.set_limit.side_effect = lambda n: n or 14
        for p in (patch("format_core.live_cpu.os.process_cpu_count", return_value=14, create=True),
                  patch("format_core.live_cpu.WorkerMeter", return_value=self.meter),
                  patch("format_core.live_cpu.time.monotonic", side_effect=lambda: self.now)):
            p.start()
            self.addCleanup(p.stop)
        self.control = LiveCpu(MEDIA, SPEC, IDLE)
        self.addCleanup(self.control.close)

    def sample(self, total, own, **fields):
        self.now += 0.51
        self.meter.sample.return_value = replace(IDLE, cpu=total, **fields), own
        self.assertTrue(self.control.poll())
        return self.control.snapshot()

    def test_high_encoder_utilization_does_not_throttle_itself(self):
        c = self.control
        self.assertEqual((c.choice.threads, c.choice.segments), (14, 2))
        self.assertFalse(c.poll())
        self.meter.sample.assert_not_called()
        for _ in range(6):
            state = self.sample(99, 95)
            self.assertEqual((state["load"], state["other_load"]), (99, 4))
            self.assertEqual(state["adjustments"], 0)
        self.assertEqual(self.sample(92, 35)["adjustments"], 0)  # isolated spike
        self.assertEqual(self.sample(98, 94)["adjustments"], 0)
        self.meter.set_limit.assert_not_called()

    def test_affinity_bounds_auto_budget_and_intersects_the_job_limit(self):
        with (patch("format_core.cpu_auto._affinity_limit", return_value=2) as affinity,
              patch("format_core.live_cpu.os.cpu_count", return_value=14)):
            c = self.uhd()
            self.assertEqual((c.cores, c.choice.threads, c.capacity, c.units), (2, 2, 1, 1))
            self.assertEqual(self.uhd(cpu_limit=70).choice.threads, 2)
            self.assertEqual(self.uhd(cpu_limit=5).choice.threads, 1)
            affinity.return_value = 10
            c = self.uhd()
            self.assertEqual((c.cores, c.choice.threads), (10, 10))
            for _ in range(8):
                self.assertLessEqual(self.sample(45, 42)["threads"], 10)
            self.assertLessEqual(c.next_threads(0), 10)

    def test_pressure_shrinks_admission_then_recovers_without_killing_inflight_parts(self):
        self.control.active = 2
        self.assertEqual(self.sample(90, 37)["adjustments"], 0)
        reduced = self.sample(92, 39)
        self.assertEqual(reduced["segments"], 1)
        self.assertEqual(reduced["active_segments"], 2)
        self.assertLess(reduced["threads"], 14)
        self.assertEqual(reduced["core_limit"], 5)
        self.assertEqual(self.control.next_threads(7), 0)
        # A bad counter read is not evidence that other applications are idle.
        unknown = self.sample(96, None)
        self.assertIsNone(unknown["other_load"])
        self.assertEqual(unknown["core_limit"], 5)
        for _ in range(5):
            recovered = self.sample(70, 65)
        self.assertEqual((recovered["threads"], recovered["segments"], recovered["adjustments"]), (14, 2, 2))
        self.assertIsNone(recovered["core_limit"])
        self.meter.set_limit.assert_called_with(None)

    def test_memory_and_low_start_recovery(self):
        self.control = LiveCpu(MEDIA, SPEC, replace(IDLE, cpu=84))
        self.addCleanup(self.control.close)
        self.assertGreater(self.control.units, 2)
        self.assertEqual(self.control.choice.segments, 1)
        for _ in range(4):
            free = self.sample(23, 18)
        self.assertEqual(free["segments"], 2)
        urgent = self.sample(34, 31, memory=92, free_bytes=512 * 1024**2)
        self.assertEqual((urgent["core_limit"], urgent["segments"]), (4, 1))
        self.assertGreaterEqual(self.control.next_threads(0), 3)

    def test_whole_file_only_changes_affinity_and_not_encoder_arguments(self):
        self.control = LiveCpu(MEDIA, replace(SPEC, tracks=(replace(TRACK, video_fps=24),)), IDLE)
        self.addCleanup(self.control.close)
        initial = self.control.snapshot()
        busy = self.sample(95, 19)
        self.assertEqual(busy["threads"], initial["threads"])
        self.assertEqual((busy["parts"], busy["segments"], busy["core_limit"]), (1, 1, 2))
        for _ in range(5):
            restored = self.sample(95, 88)
        self.assertIsNone(restored["core_limit"])
        self.assertEqual(restored["threads"], initial["threads"])

    def test_fallback_stays_whole_and_preserves_telemetry(self):
        self.control.whole("回退")
        for _ in range(5):
            state = self.sample(30, 24)
        self.assertEqual((state["segments"], state["parts"], state["reason"]), (1, 1, "回退"))

    def uhd(self, *, cpu_limit=0):
        media = replace(MEDIA, streams=(replace(SOURCE, width=3840, height=2160),), duration=300)
        spec = replace(SPEC, tracks=(replace(TRACK, encoder="libx264", output_codec="h264"),))
        self.control = LiveCpu(media, spec, IDLE, cpu_limit=cpu_limit)
        self.addCleanup(self.control.close)
        self.meter.sample.return_value = IDLE, 0
        self.control.begin()
        self.frames = 0
        return self.control

    def window(self, rate, *, load=60, remaining=28):
        c = self.control
        workers = (c.next_threads(0),) * c.choice.segments
        c.observe(self.frames, workers, remaining, completed=False)
        for _ in workers:
            self.now += 1.49
            self.sample(load, load - 5)
            self.frames += 2 * rate
            c.observe(self.frames, workers, remaining, completed=True)
        return c.snapshot()

    def test_long_parts_measure_progress_before_first_completion(self):
        c = self.uhd()
        c.observe(0, (21,), 14, completed=False)
        for n in range(1, 17):
            self.sample(60, 55)
            c.observe(25 * n, (21,), 14, completed=False)
            if n == 8:
                self.assertAlmostEqual(c.snapshot()["measured_fps"], 49.02)
                self.assertEqual(c.snapshot()["fps_trials"], 0)
        self.assertEqual(c.snapshot()["fps_trials"], 1)
        self.assertEqual(c.next_threads(21), 0)  # wait for the old worker
        self.assertEqual(c.next_threads(0), 10)
        self.assertEqual(c.choice.segments, 2)

    def test_trial_measures_total_fps_and_rejects_one_fast_window(self):
        c = self.uhd()
        self.assertEqual((c.choice.segments, c.choice.threads), (1, 21))
        self.assertEqual(self.window(50)["fps_trials"], 0)
        trial = self.window(50)
        self.assertTrue(trial["fps_trial_active"])
        self.assertEqual((trial["segments"], trial["threads"]), (2, 20))
        self.assertEqual(c.group_size(20), 2)
        self.assertEqual(self.window(62)["measured_fps"], 62)
        result = self.window(51)
        self.assertEqual((result["segments"], result["threads"]), (1, 21))
        self.assertFalse(result["fps_trial_active"])
        self.assertEqual(result["fps_rollbacks"], 1)
        for _ in range(6):
            self.assertEqual(self.window(50)["fps_trials"], 1)

    def test_stable_gain_persists_but_pressure_overrides_it(self):
        c = self.uhd()
        for fps in (40, 42, 49, 47, 48):
            result = self.window(fps)
        self.assertEqual((result["segments"], result["threads"]), (2, 20))
        self.assertFalse(result["fps_trial_active"])
        self.assertEqual(result["fps_rollbacks"], 0)
        self.assertEqual(c.group_size(20), 2)
        limited = self.sample(95, 20)
        self.assertEqual((limited["segments"], limited["core_limit"]), (1, 2))

    def test_measurement_ignores_mixed_workers_and_pressure_can_abort_second_trial(self):
        c = self.uhd()
        self.window(60)
        self.window(60)
        self.now += 4
        c.observe(2000, (21, 10), 19, completed=True)
        self.assertEqual(c.snapshot()["measured_fps"], 60)
        urgent = self.sample(53, 50, memory=92)
        self.assertFalse(urgent["fps_trial_active"])
        self.assertEqual((urgent["core_limit"], urgent["segments"]), (4, 1))
        for _ in range(6):
            self.sample(60, 55)
        for _ in range(6):
            if self.window(60)["fps_trial_active"]:
                break
        self.assertEqual(c.snapshot()["fps_trials"], 2)
        self.assertTrue(c.snapshot()["fps_trial_active"])
        self.assertTrue(self.window(48)["fps_trial_active"])
        self.assertEqual(self.window(48)["fps_rollbacks"], 1)
        self.assertEqual(c.choice.segments, 1)

    def test_saturated_encoder_tests_fewer_threads_and_skips_trials_under_cap(self):
        c = self.uhd()
        self.window(50, load=97)
        self.window(50, load=97)
        self.assertEqual((c.choice.segments, c.choice.threads), (1, 14))
        self.window(58, load=97)
        self.window(55, load=97)
        self.assertEqual((c.choice.threads, c.snapshot()["fps_rollbacks"]), (14, 0))
        with patch("format_core.live_cpu.os.cpu_count", return_value=14):
            capped = self.uhd(cpu_limit=70)
            for _ in range(6):
                self.assertEqual(self.window(35)["fps_trials"], 0)
            self.assertEqual(capped.choice.segments, 1)

    def test_short_tail_and_missing_counters_do_not_admit_a_trial(self):
        c = self.uhd()
        self.window(50, remaining=4)
        self.window(52, remaining=2)
        self.assertEqual(c.snapshot()["fps_trials"], 0)
        self.window(50)
        self.sample(60, None)
        self.window(50)
        self.assertEqual(c.snapshot()["fps_trials"], 0)

    def test_incomplete_trial_never_survives_the_last_worker(self):
        c = self.uhd()
        self.window(45)
        self.assertTrue(self.window(45)["fps_trial_active"])
        self.sample(65, None)
        c.observe(self.frames + 5, (10,), 0, completed=True)
        self.assertFalse(c.snapshot()["fps_trial_active"])
        self.assertEqual(c.snapshot()["fps_rollbacks"], 1)
        self.assertEqual((c.choice.threads, c.choice.segments), (21, 1))

class ChildLifetime(unittest.TestCase):
    def test_poll_with_silent_child_and_cancel(self):
        meter = Mock()
        cancel = threading.Event()
        def tick():
            cancel.set()
            return True
        seen = []
        with self.assertRaises(CoreError) as exc:
            _run_ffmpeg([sys.executable, "-B", "-c", "import time; time.sleep(3)"],
                        cancel, seen.append, meter=meter, heartbeat=tick)
        self.assertEqual(exc.exception.code, "CANCELLED")
        self.assertEqual(seen, [{"out_time_us": "0"}])
        child = meter.register.call_args.args[0]
        meter.unregister.assert_called_once_with(child)
        self.assertIsNotNone(child.returncode)


class ChangingLoadVideo(unittest.TestCase):
    def test_real_encode_different_worker_sizes_and_coalesced_cuts(self):
        try:
            tools = discover_tools()
            caps = capabilities(tools, probe_hardware=False)
        except CoreError as exc:
            raise unittest.SkipTest(str(exc)) from exc
        if not {"aac", "libx264", "libx265"} <= caps.encoders:
            self.skipTest("requires AAC and x264/x265")
        def ff(*args):
            return subprocess.run([tools.ffmpeg, "-v", "error", "-nostdin", "-xerror", *map(str, args)],
                                  capture_output=True, check=True, timeout=40).stdout

        from format_core import segments
        original_args, original_poll = segments._part_args, LiveCpu.poll
        launched = []
        lock = threading.Lock()
        events = []

        def record(head, media, track, layout, part, folder):
            args = original_args(head, media, track, layout, part, folder)
            with lock:
                launched.append((part, args[args.index("-x265-params:0") + 1]))
            return args

        def scripted_poll(live):
            # Advance a deterministic clock only after actual workers are admitted.
            # Three initial workers must drain before the next unit is coalesced.
            if not live.active:
                return False
            if live.adjustments == 0:
                reading = replace(IDLE, cpu=95), 12
            elif live.adjustments == 1 and live.parts < live.units:
                reading = replace(IDLE, cpu=40), 35
            else:
                return False
            with patch.object(live.meter, "sample", return_value=reading):
                for _ in range(5):
                    live._next = live._adjust_after = 0
                    original_poll(live)
            return True

        with tempfile.TemporaryDirectory(prefix="easyformat-live-") as folder:
            source = Path(folder) / "原视频.mp4"
            ff("-f", "lavfi", "-i", "testsrc2=s=128x96:r=30:d=56", "-f", "lavfi", "-i", "sine=duration=56",
               "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", source)
            req = Request("transcode", "mp4", video_codec="hevc", video_rate_mode="quality",
                          video_acceleration="cpu", video_cpu_auto=True)
            plan = make_plan(probe(source, tools), req, caps)
            self.assertTrue(plan.ready, plan.issues)
            with (patch("format_core.live_cpu.os.process_cpu_count", return_value=14, create=True),
                  patch.object(LiveCpu, "poll", scripted_poll), patch.object(segments, "_part_args", record)):
                dst, = run_plan(plan, tools, on_event=events.append, cpu_load=IDLE)

            parts = sorted(launched, key=lambda record: record[0].first)
            sizes = [p.end - p.first for p, _ in parts]
            pools = {pool for _, pool in parts}
            self.assertEqual(len(parts), 7)
            self.assertEqual(sizes.count(420), 1)
            self.assertEqual(sum(sizes), 1680)
            self.assertEqual(pools, {"pools=2", "pools=3"})
            self.assertTrue(all(a[0].end == b[0].first for a, b in zip(parts, parts[1:])))
            self.assertTrue(any(e.cpu_choice["segments"] == 1 for e in events))
            self.assertEqual(events[-1].cpu_choice["segments"], 3)
            self.assertEqual(events[-1].cpu_choice["adjustments"], 2)
            self.assertEqual(events[-1].cpu_choice["parts"], 7)
            fractions = [e.fraction for e in events if e.fraction is not None]
            self.assertEqual(fractions, sorted(fractions))
            self.assertEqual(probe(dst, tools).streams[0].nb_frames, 1680)
            ff("-i", dst, "-f", "null", "-")
            audio = ("-map", "0:a:0", "-c:a", "copy", "-f", "adts", "pipe:1")
            self.assertEqual(ff("-i", source, *audio), ff("-i", dst, *audio))
