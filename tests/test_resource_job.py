"""Batch-wide process settings, automatic CPU budgets and Windows job lifetime."""
from __future__ import annotations

import ctypes as ct
import os
import subprocess
import sys
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from format_core.execute import _run_ffmpeg, run_plan
from format_core.live_cpu import LiveCpu
from format_core.model import CoreError, MediaInfo, OutputSpec, Plan, Request, SourceStamp, Stream, Tools, TrackAction
from format_core.resource_job import ResourceJob
from format_core.segments import Layout
from format_core.winload import Load


class ResourceControls(unittest.TestCase):
    def test_validates_settings_and_skips_unlimited_job(self):
        for limit, priority in ((-1, "normal"), (101, "normal"), (True, "normal"),
                                (1.5, "normal"), (50, "realtime"), (50, "high")):
            with self.subTest(limit=limit, priority=priority), self.assertRaises(CoreError) as error:
                ResourceJob(limit, priority)
            self.assertEqual(error.exception.code, "INVALID_OPTION")
        with patch("format_core.resource_job.WindowsJob") as create:
            for limit in (0, 100):
                with ResourceJob(limit) as job:
                    self.assertEqual(job.cpu_limit, 0)
            create.assert_not_called()

    def test_setup_failure_does_not_fall_back_to_uncapped_execution(self):
        with (patch("format_core.resource_job.os", SimpleNamespace(name="nt")),
              patch("format_core.resource_job.WindowsJob", side_effect=OSError("unsupported")),
              self.assertRaises(CoreError) as error):
            ResourceJob(45)
        self.assertEqual(error.exception.code, "RESOURCE_LIMIT_UNAVAILABLE")
        self.assertEqual(error.exception.detail, "unsupported")

    def test_assignment_error_reaps_one_child_without_closing_other_workers(self):
        proc = Mock()
        proc.poll.return_value = None
        with (patch("format_core.resource_job.os", SimpleNamespace(name="nt")),
              patch("format_core.resource_job.WindowsJob") as create,
              patch.object(subprocess, "Popen", return_value=proc) as launch,
              ResourceJob(30, "below_normal") as job):
            create.return_value.assign.side_effect = OSError("denied")
            with self.assertRaises(CoreError) as error:
                _run_ffmpeg(["ffmpeg"], None, lambda _: None, resource_job=job)
            self.assertEqual(error.exception.code, "RESOURCE_LIMIT_UNAVAILABLE")
            self.assertTrue(launch.call_args.kwargs["creationflags"] & 0x4000)
            proc.terminate.assert_called_once()
            proc.wait.assert_called_once()
            proc.stdout.close.assert_called_once()
            proc.stderr.close.assert_called_once()
            create.return_value.close.assert_not_called()
        create.return_value.close.assert_called_once()
        with self.assertRaises(CoreError):
            job.attach(proc)

    def test_auto_budget_scales_chunks_and_threads_without_changing_the_source_plan(self):
        stream = Stream(0, "video", "h264", width=640, height=360, avg_frame_rate=30)
        media = MediaInfo(Path("source.mp4"), ("mp4",), (stream,), duration=180)
        track = TrackAction(0, "video", "h264", "h264", "libx264", video_cpu_auto=True)
        spec = OutputSpec("mp4", "mp4", (track,), False)
        idle = Load(cpu=0, memory=20, free_bytes=16 * 1024**3)
        with (patch("format_core.live_cpu.os.process_cpu_count", return_value=16, create=True),
              patch("format_core.live_cpu.os.cpu_count", return_value=16)):
            for limit, expected in ((0, 16), (10, 2), (1, 1)):
                live = LiveCpu(media, spec, idle, cpu_limit=limit)
                self.addCleanup(live.close)
                self.assertEqual(live.cores, expected)
                if limit:
                    self.assertEqual((live.choice.threads, live.choice.segments), (expected, 1))
                else:
                    self.assertGreater(live.choice.segments, 1)
        self.assertTrue(track.video_cpu_auto)

    def test_segment_merge_and_whole_file_retry_share_one_job(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        src = folder / "source.mp4"
        src.write_bytes(b"video")
        stat = src.stat()
        stream = Stream(0, "video", "h264", width=640, height=360, avg_frame_rate=30)
        media = MediaInfo(src, ("mp4",), (stream,), duration=60,
                          stamp=SourceStamp(stat.st_size, stat.st_mtime_ns))
        spec = OutputSpec("mp4", "mp4", (TrackAction(0, "video", "h264", "h264", "libx264"),), False)
        plan = Plan(media, Request("transcode", "mp4"), (spec,))
        layout = Layout(0, Fraction(30), 0.0, 1800, (), serial=True)
        calls = []

        def parts(head, media, spec, layout, folder, cancel, run, progress, live, checkpoints):
            run(["part"], cancel, progress)
            return folder / "manifest", layout

        def encode(argv, cancel, progress, *, resource_job):
            calls.append(resource_job)
            if "concat" in argv:
                raise CoreError("FFMPEG_FAILED", "merge failed")
            if argv != ["part"]:
                Path(argv[-1]).write_bytes(b"whole")

        with (ResourceJob() as job,
              patch("format_core.execute.segments.prepare", return_value=layout),
              patch("format_core.execute.segments.encode_parts", side_effect=parts),
              patch("format_core.execute.Checkpoints.open", return_value=None),
              patch("format_core.execute._run_ffmpeg", side_effect=encode),
              patch("format_core.execute.probe", return_value=media)):
            dst, = run_plan(plan, Tools(), folder / "out", resource_job=job)
        self.assertEqual(dst.read_bytes(), b"whole")
        self.assertEqual(calls, [job, job, job])

    @unittest.skipUnless(os.name == "nt", "Windows job object")
    def test_windows_shared_hard_cap_priority_and_kill_on_close(self):
        for priority, flag in (("idle", subprocess.IDLE_PRIORITY_CLASS),
                               ("below_normal", subprocess.BELOW_NORMAL_PRIORITY_CLASS),
                               ("normal", subprocess.NORMAL_PRIORITY_CLASS),
                               ("above_normal", subprocess.ABOVE_NORMAL_PRIORITY_CLASS)):
            with ResourceJob(priority=priority) as priority_job:
                self.assertEqual(priority_job.creationflags, flag)

        with ResourceJob(33, "below_normal") as job:
            windows = job._job
            kernel = windows.kernel
            info = (ct.c_uint32 * 2)()
            self.assertTrue(kernel.QueryInformationJobObject(windows.handle, 15, ct.byref(info),
                                                             ct.sizeof(info), None))
            self.assertEqual(tuple(info), (0x1 | 0x4, 3300))
            workers = []
            try:
                for _ in range(2):
                    child = subprocess.Popen([sys.executable, "-B", "-c", "import time; time.sleep(30)"],
                                             creationflags=job.creationflags | subprocess.CREATE_NO_WINDOW)
                    workers.append(child)
                    self.assertIsNone(job.attach(child))
                    handle = ct.c_void_p(child._handle)
                    member = ct.c_int()
                    self.assertTrue(kernel.IsProcessInJob(handle, windows.handle, ct.byref(member)))
                    self.assertTrue(member.value)
                    self.assertEqual(kernel.GetPriorityClass(handle), subprocess.BELOW_NORMAL_PRIORITY_CLASS)
                workers[0].terminate()
                workers[0].wait(timeout=5)
                self.assertIsNone(workers[1].poll())
                job.close()
                self.assertIsNotNone(workers[1].wait(timeout=5))
            finally:
                for child in workers:
                    if child.poll() is None:
                        child.kill()
                        child.wait()
