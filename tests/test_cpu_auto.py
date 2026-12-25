"""Runtime CPU choice, concurrency limits, automatic split recovery and cancellation."""
from __future__ import annotations

import subprocess
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from format_core import CoreError, Request, build_argv, capabilities, discover_tools, make_plan, probe, run_plan
from format_core import cpu_auto
from format_core.cpu_auto import CpuSampler, choose
from format_core.model import MediaInfo, OutputSpec, Plan, SourceStamp, Stream, Tools, TrackAction
from format_core.winload import Load


IDLE = Load(cpu=8, memory=32, free_bytes=12 * 1024 ** 3)
VIDEO = Stream(0, "video", "h264", width=1280, height=720, avg_frame_rate=30, r_frame_rate=30)
MEDIA = MediaInfo(Path("input.mp4"), ("mp4",), (VIDEO,), duration=60)
TRACK = TrackAction(0, "video", "h264", "hevc", "libx265", video_cpu_auto=True)
SPEC = OutputSpec("mp4", "mp4", (TRACK,), True)
REQUEST = Request("transcode", "mp4", video_codec="hevc", video_acceleration="cpu", video_cpu_auto=True)


class AutoCpuRules(unittest.TestCase):
    def test_affinity_uses_restricted_mask_only_for_a_single_processor_group(self):
        with (patch.object(cpu_auto, "os") as platform,
              patch.object(cpu_auto.ct, "WinDLL", create=True) as win):
            platform.name = "nt"
            platform.process_cpu_count.return_value = 14
            kernel = win.return_value
            kernel.GetActiveProcessorGroupCount.return_value = 1
            full = (1 << 14) - 1

            def masks(handle, current, system):
                current._obj.value, system._obj.value = mask, full
                return True

            kernel.GetProcessAffinityMask.side_effect = masks
            for mask in (0, full, 1 << 17):
                self.assertEqual(cpu_auto.process_budget(), (14, True))
            mask = 0b10000010
            self.assertEqual(cpu_auto.process_budget(), (2, False))
            h264 = replace(SPEC, tracks=(replace(TRACK, encoder="libx264", output_codec="h264"),))
            choice = choose(MEDIA, h264, IDLE)
            self.assertEqual((choice.threads, choice.segments), (2, 1))
            fixed = replace(h264, tracks=(replace(h264.tracks[0], video_cpu_auto=None, video_threads=9),))
            self.assertEqual(choice.apply(fixed), fixed)
            mask = 0b110011
            self.assertEqual(choose(MEDIA, h264, IDLE).threads, 4)
            kernel.GetActiveProcessorGroupCount.return_value = 2
            self.assertEqual(cpu_auto.process_budget(), (14, True))
            kernel.GetActiveProcessorGroupCount.return_value = 1
            kernel.GetProcessAffinityMask.side_effect = OSError()
            self.assertEqual(cpu_auto.process_budget(), (14, True))

    def test_decision_uses_duration_output_dimensions_and_codec(self):
        short = choose(replace(MEDIA, duration=2), SPEC, IDLE, 14)
        hd = choose(MEDIA, SPEC, IDLE, 14)
        uhd = replace(MEDIA, streams=(replace(VIDEO, width=3840, height=2160),))
        scaled = replace(SPEC, tracks=(replace(TRACK, video_width=1280, video_height=720),))
        self.assertEqual((short.segments, hd.segments), (1, 2))
        self.assertEqual(choose(uhd, SPEC, IDLE, 14).segments, 1)
        self.assertEqual(choose(uhd, scaled, IDLE, 14).segments, 2)
        h264 = replace(SPEC, tracks=(replace(TRACK, encoder="libx264", output_codec="h264"),))
        self.assertEqual(choose(MEDIA, h264, IDLE, 14).segments, 1)
        small = replace(MEDIA, streams=(replace(VIDEO, width=640, height=360),))
        self.assertGreater(choose(small, h264, IDLE, 14).segments, 1)
        self.assertEqual(choose(replace(small, duration=3), h264, IDLE, 14).segments, 1)

    def test_busy_low_memory_missing_and_single_core(self):
        low = choose(MEDIA, SPEC, IDLE, 14)
        for pressure in (Load(), replace(IDLE, cpu=83), replace(IDLE, memory=85),
                         replace(IDLE, free_bytes=512 * 1024 ** 2)):
            choice = choose(MEDIA, SPEC, pressure, 14)
            self.assertEqual(choice.segments, 1)
            self.assertLess(choice.threads, low.threads)
        self.assertIsNone(choose(MEDIA, SPEC, Load(), 14).load)
        self.assertEqual(choose(MEDIA, SPEC, IDLE, 1).threads, 1)
        for codec in ("libx264", "libx265", "libvpx-vp9", "libaom-av1"):
            for cores in (1, 2, 6, 14, 32, 128):
                for busy in (0, 24, 38, 50, 80, 100):
                    with self.subTest(codec=codec, cores=cores, busy=busy):
                        choice = choose(MEDIA, replace(SPEC, tracks=(replace(TRACK, encoder=codec),)),
                                        replace(IDLE, cpu=busy), cores)
                        self.assertTrue(1 <= choice.segments <= 8)
                        self.assertTrue(choice.segments <= choice.threads <= 64)
                        self.assertEqual(choice.threads % choice.segments, 0)
                        self.assertEqual(choice.load, busy)

    def test_no_unsafe_split_or_mutation(self):
        for media, spec in (
            (MEDIA, replace(SPEC, cpu_whole_only=True)),
            (MEDIA, replace(SPEC, tracks=(replace(TRACK, video_fps=24),))),
            (replace(MEDIA, duration=None), SPEC),
            (replace(MEDIA, streams=(replace(VIDEO, r_frame_rate=60),)), SPEC),
            (replace(MEDIA, streams=(VIDEO, replace(VIDEO, index=2))),
             replace(SPEC, tracks=(TRACK, replace(TRACK, index=2)))),
        ):
            self.assertEqual(choose(media, spec, IDLE, 14).segments, 1)
        with self.assertRaises(CoreError):
            build_argv(Tools(), MEDIA, SPEC, Path("dst.mp4"))
        choice = choose(MEDIA, SPEC, IDLE, 14)
        actual = choice.apply(SPEC).tracks[0]
        self.assertEqual((actual.video_threads, actual.video_segments), (14, 2))
        self.assertIsNone(actual.video_cpu_auto)
        self.assertIsNone(TRACK.video_threads)
        self.assertIsNone(TRACK.video_segments)
        self.assertTrue(TRACK.video_cpu_auto)

    def test_sampler_cancel_before_read(self):
        cancel = threading.Event()
        cancel.set()
        with patch("format_core.cpu_auto.LoadMeter") as meter:
            sample = CpuSampler()
            with self.assertRaises(CoreError) as err:
                sample.read(cancel)
            sample.close()
            self.assertEqual(err.exception.code, "CANCELLED")
            meter.return_value.sample.assert_not_called()
            meter.return_value.close.assert_called_once()


class AutoCpuRecovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        src = self.folder / "input.mp4"
        src.write_bytes(b"test source")
        stat = src.stat()
        m = replace(MEDIA, source=src, stamp=SourceStamp(stat.st_size, stat.st_mtime_ns))
        self.plan = Plan(m, REQUEST, (SPEC,))
        self.events = []
        self.out = self.folder / "out"

    def whole(self, argv, cancel, report, **runtime):
        self.assertIn("-threads:0", argv)
        self.assertIn("libx265", argv)
        self.assertFalse(Path(argv[-1]).exists())
        Path(argv[-1]).write_bytes(b"whole")
        report({"out_time_us": "5000000"})

    def test_run_plan_preserves_dynamic_worker_identity_and_excludes_restored_frames(self):
        from format_core.checkpoints import Checkpoints
        from format_core.live_cpu import LiveCpu

        stream = replace(VIDEO, width=3840, height=2160, nb_frames=1800)
        media = replace(self.plan.media, streams=(stream,))
        request = replace(REQUEST, video_codec="h264", video_rate_mode="quality", video_quality=19)
        track = replace(TRACK, encoder="libx264", output_codec="h264", video_rate_mode="quality",
                        video_quality=19, video_preset="balanced")
        plan = Plan(media, request, (replace(SPEC, tracks=(track,)),))
        commands, measured = [], []
        original = LiveCpu.observe

        def observe(live, frames, workers, remaining, *, completed):
            measured.append(frames)
            original(live, frames, workers, remaining, completed=completed)

        def restored(store, first, end, path):
            path.write_bytes(b"cached")
            store.reused = store.saved = 1
            return True

        def run(args, cancel, report, **runtime):
            Path(args[-1]).write_bytes(b"encoded")
            if "-frames:0" in args:
                commands.append(args)
                report({"frame": args[args.index("-frames:0") + 1]})

        with (patch("format_core.cpu_auto.os.process_cpu_count", return_value=14, create=True),
              patch("format_core.segments.scan_index", return_value=1800),
              patch("format_core.execute.probe", return_value=media),
              patch("format_core.execute._run_ffmpeg", side_effect=run),
              patch.object(Checkpoints, "ranges", return_value=[(0, 240)]),
              patch.object(Checkpoints, "restore", restored),
              patch.object(LiveCpu, "observe", observe)):
            run_plan(plan, Tools(), self.out, cpu_load=IDLE, on_event=self.events.append)
        self.assertGreater(len(commands), 1)
        for args in commands:
            self.assertEqual(args[args.index("-threads:0", args.index("-i")) + 1], "21")
            self.assertIn("sync-lookahead=8", args)
            self.assertEqual(args[args.index("-crf:0") + 1], "19")
            self.assertEqual(args[args.index("-preset:0") + 1], "medium")
        self.assertEqual((min(measured), max(measured)), (0, 1800 - 240))
        self.assertEqual(self.events[-1].resume["reused"], 1)

    def test_only_automatic_split_recovers_and_keeps_the_same_encoder(self):
        actual = replace(MEDIA, streams=(replace(VIDEO, codec="hevc"),))
        def bad_part(tools, media, spec, layout, path, cancel, progress, live, checkpoints):
            path.write_bytes(b"invalid join")
            raise CoreError("VERIFY_FAILED", "bad join")
        for early in (True, False):
            self.events.clear()
            with (self.subTest(prepare_failed=early),
                  patch("format_core.cpu_auto.os.process_cpu_count", return_value=14, create=True),
                  patch("format_core.execute.segments.prepare",
                        side_effect=CoreError("SEGMENT_UNSUPPORTED", "VFR") if early else None),
                  patch("format_core.execute._run_segments", side_effect=bad_part) as split,
                  patch("format_core.execute._run_ffmpeg", side_effect=self.whole) as run,
                  patch("format_core.execute.probe", return_value=actual)):
                dst, = run_plan(self.plan, Tools(), self.out, cpu_load=IDLE, on_event=self.events.append)
                self.assertEqual(dst.read_bytes(), b"whole")
                self.assertEqual(split.call_count, int(not early))
                run.assert_called_once()
                self.assertEqual(self.events[0].cpu_choice["segments"], 2)
                self.assertEqual(self.events[-1].cpu_choice["segments"], 1)
                self.assertIn("整片", self.events[-1].cpu_choice["reason"])
                self.assertEqual(self.plan.outputs, (SPEC,))

    def test_cancellation_and_source_errors_do_not_restart(self):
        for code in ("CANCELLED", "SOURCE_CHANGED"):
            with (self.subTest(code=code),
                  patch("format_core.cpu_auto.os.process_cpu_count", return_value=14, create=True),
                  patch("format_core.execute.segments.prepare", side_effect=CoreError(code, "stop")),
                  patch("format_core.execute._run_ffmpeg") as run):
                with self.assertRaises(CoreError) as err:
                    run_plan(self.plan, Tools(), self.out, cpu_load=IDLE)
                self.assertEqual(err.exception.code, code)
                run.assert_not_called()
                self.assertFalse(any(self.out.iterdir()))

    def test_size_retry_keeps_layout_and_cpu_snapshot(self):
        track = replace(TRACK, video_rate_mode="size", video_bitrate_kbps=600)
        spec = replace(SPEC, tracks=(track,), video_target_bytes=30000)
        plan = replace(self.plan, outputs=(spec,))
        actual = replace(MEDIA, streams=(replace(VIDEO, codec="hevc"),))
        sizes = iter((42000, 27500))

        def encode(tools, media, attempt, layout, path, cancel, progress, live, *, gpu=None, checkpoints=None):
            self.assertIsNone(gpu)
            size = next(sizes)
            path.write_bytes(b"x" * size)
            return size, actual

        with (patch("format_core.cpu_auto.os.process_cpu_count", return_value=14, create=True),
              patch("format_core.execute.CpuSampler") as sampler,
              patch("format_core.execute.segments.prepare") as prepare,
              patch("format_core.execute._encode_and_verify", side_effect=encode) as run):
            sampler.return_value.read.return_value = IDLE
            output, = run_plan(plan, Tools(), self.out, on_event=self.events.append)
            self.assertEqual(output.stat().st_size, 27500)
            prepare.assert_called_once()
            sampler.return_value.read.assert_called_once()
            sampler.return_value.close.assert_called_once()
            attempts = [c.args[2].tracks[0] for c in run.call_args_list]
            self.assertEqual([(t.video_threads, t.video_segments) for t in attempts], [(14, 2), (14, 2)])
            self.assertLess(attempts[1].video_bitrate_kbps, attempts[0].video_bitrate_kbps)
            self.assertEqual(self.events[-1].cpu_choice, self.events[0].cpu_choice)
            self.assertEqual(list(self.out.iterdir()), [output])

    def test_unselected_mode_does_not_sample_load(self):
        fixed = replace(SPEC, tracks=(replace(TRACK, video_cpu_auto=None, video_threads=4),))
        req = replace(REQUEST, video_cpu_auto=None, video_threads=4)
        with (patch("format_core.execute.CpuSampler") as sample,
              patch("format_core.execute._run_ffmpeg", side_effect=self.whole) as launch,
              patch("format_core.execute.probe", return_value=replace(MEDIA, streams=(replace(VIDEO, codec="hevc"),)))):
            run_plan(Plan(self.plan.media, req, (fixed,)), Tools(), self.out, on_event=self.events.append)
            sample.assert_not_called()
            args = launch.call_args.args[0]
            self.assertIn("pools=3", args)
            self.assertTrue(all(e.cpu_choice is None for e in self.events))


class RealCpuAuto(unittest.TestCase):
    def test_one_preview_two_loads_and_unchanged_audio(self):
        try:
            tools = discover_tools()
            caps = capabilities(tools, probe_hardware=False)
        except CoreError as exc:
            raise unittest.SkipTest(str(exc)) from exc
        if not {"aac", "libx264", "libx265"} <= caps.encoders:
            self.skipTest("requires AAC, x264 and x265")
        def ff(*args):
            return subprocess.run([tools.ffmpeg, "-nostdin", "-v", "error", "-xerror", *map(str, args)],
                                  capture_output=True, check=True, timeout=40).stdout
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "clip.mp4"
            ff("-f", "lavfi", "-i", "testsrc2=s=160x112:r=30:d=15", "-f", "lavfi", "-i", "sine=duration=15",
               "-c:v", "libx264", "-c:a", "aac", source)
            plan = make_plan(probe(source, tools), replace(REQUEST, video_rate_mode="quality"), caps)
            self.assertTrue(plan.ready, plan.issues)
            copy = ("-map", "0:a:0", "-c:a", "copy", "-f", "adts", "pipe:1")
            audio = ff("-i", source, *copy)
            for cpu, expected in ((5, 2), (85, 1)):
                seen = []
                with patch("format_core.cpu_auto.os.process_cpu_count", return_value=14, create=True):
                    path, = run_plan(plan, tools, cpu_load=replace(IDLE, cpu=cpu), on_event=seen.append)
                self.assertEqual((seen[0].cpu_choice["load"], seen[0].cpu_choice["segments"]), (cpu, expected))
                self.assertIn("adjustments", seen[-1].cpu_choice)
                self.assertEqual(probe(path, tools).streams[0].nb_frames, 450)
                self.assertEqual(audio, ff("-i", path, *copy))
                ff("-i", path, "-f", "null", "-")
