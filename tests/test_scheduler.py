"""Deterministic admission and batch tests, independent of the host GPU."""
from __future__ import annotations

import os
import threading
import unittest
from dataclasses import replace
from itertools import islice
from pathlib import Path
from unittest.mock import Mock, patch

from format_core import scheduler, workbench
from format_core.model import Capabilities, CoreError, Event, MediaInfo, Request, SourceStamp, Stream, Tools
from format_core.scheduler import Workload, _can_start, _next_limit, run_batch, workload
from format_core.winload import Load, _CounterItem, _CounterValue, _encode_load


FREE = Load(cpu=20, memory=50, free_bytes=8 * 1024 ** 3, gpu_encode=10)
BUSY = replace(FREE, cpu=96)
CAPS = Capabilities(frozenset({"ipod", "mp4"}), frozenset({"aac", "libx264", "h264_nvenc"}),
                    frozenset({"h264_nvenc"}))


class SchedulerTests(unittest.TestCase):
    def test_early_samples_are_limited_to_light_batch_startup(self):
        tasks = [Workload(str(i), "light") for i in range(8)]
        self.assertEqual(list(islice(scheduler._sampling_intervals(tasks, 12), 5)), [.1, .1, .1, .5, .5])
        for jobs, cores in ((tasks[:2], 12), (tasks, 4)):
            self.assertEqual(list(islice(scheduler._sampling_intervals(jobs, cores), 3)), [.1, .5, .5])
        self.assertEqual(next(scheduler._sampling_intervals(tasks, 2)), .5)
        for kind in ("video", "gpu", "image", "exclusive"):
            mixed = [*tasks, Workload("other", kind)]
            self.assertEqual(next(scheduler._sampling_intervals(mixed, 12)), .5)

    def test_cancel_during_load_sample_does_not_start_another_file(self):
        cancel = threading.Event()
        started = []

        def sample():
            cancel.set()
            return FREE

        def work(index):
            started.append(index)
            self.assertTrue(cancel.wait(3))

        with (patch.object(scheduler, "LoadMeter") as meter,
              patch.object(scheduler, "_INTERVAL", .01),
              patch.object(os, "process_cpu_count", return_value=8, create=True)):
            meter.return_value.sample.side_effect = sample
            run_batch([1, 2, 3], work, lambda i: Workload(str(i), "light"), cancel)
        self.assertEqual(started, [1])
        meter.return_value.close.assert_called_once()

    def test_slow_ramp_and_pressure_limits(self):
        self.assertEqual([_next_limit(FREE, n, 12) for n in range(1, 5)], [2, 3, 4, 4])
        self.assertEqual(_next_limit(FREE, 2, 4), 2)
        self.assertEqual(_next_limit(replace(FREE, cpu=73), 4, 12), 3)
        for load in (Load(), BUSY, replace(FREE, memory=90), replace(FREE, free_bytes=1024)):
            self.assertEqual(_next_limit(load, 4, 12), 1)

    def test_busiest_physical_encode_engine_combines_processes(self):
        def row(pid, adapter, load, kind="VideoEncode", status=0):
            return _CounterItem(f"pid_{pid}_luid_{adapter}_phys_0_eng_5_engtype_{kind}",
                                _CounterValue(status, load))

        self.assertEqual(_encode_load([row(1, 1, 40), row(2, 1, 45), row(3, 2, 51),
                                       row(1, 1, 95, "3D"), row(4, 2, 99, status=4)]), 85)
        self.assertIsNone(_encode_load([row(1, 0, 10, "Copy")]))

    def test_classes_and_headroom(self):
        auto = Request("transcode", "mp4", video_acceleration="auto")
        task = workload("Movie.mov", auto, CAPS)
        self.assertEqual(task, Workload("movie", "gpu"))
        self.assertEqual(workload("Movie.mov", replace(auto, video_acceleration="cpu"), CAPS).kind, "video")
        other = [Workload("other", "gpu")]
        self.assertTrue(_can_start(task, other, 4, FREE))
        for gpu in (None, 95):
            load = replace(FREE, gpu_encode=gpu)
            self.assertFalse(_can_start(task, other, 4, load))
            self.assertTrue(_can_start(task, [], 1, load))
        self.assertFalse(_can_start(task, other * 2, 4, FREE))
        self.assertFalse(_can_start(task, [Workload("movie", "light")], 4, FREE))
        for name, target in (("source.pdf", "jpg"), ("source.docx", "txt"), ("source.mp4", "gif")):
            exclusive = workload(name, Request("transcode", target), CAPS)
            self.assertFalse(_can_start(exclusive, other, 4, FREE))
            self.assertFalse(_can_start(task, [exclusive], 4, FREE))
        image = workload("scan.jpg", Request("transcode", "png"), CAPS)
        low_memory = replace(FREE, free_bytes=3 * 1024 ** 3)
        self.assertFalse(_can_start(image, other, 4, low_memory))
        self.assertFalse(_can_start(task, [image], 4, low_memory))

    def test_pressure_does_not_kill_workers_or_refill_slots(self):
        pressure, first_done, both_started = threading.Event(), threading.Event(), threading.Event()
        started = []

        def work(index):
            started.append(index)
            if index == 1:
                self.assertTrue(both_started.wait(3))
                self.assertTrue(pressure.wait(3))
                # Several high-load readings while item 2 has finished.
                self.assertFalse(first_done.wait(.05))
                self.assertEqual(started, [1, 2])
                first_done.set()
            elif index == 2:
                both_started.set()
                self.assertTrue(pressure.wait(3))
            else:
                self.assertTrue(first_done.is_set())

        def sample():
            if not both_started.is_set():
                return FREE
            pressure.set()
            return BUSY

        with (patch.object(scheduler, "LoadMeter") as meter,
              patch.object(scheduler, "_INTERVAL", .01),
              patch.object(os, "process_cpu_count", return_value=4, create=True)):
            meter.return_value.sample.side_effect = sample
            run_batch([1, 2, 3], work, lambda i: Workload(str(i), "light"), threading.Event())
        self.assertEqual(started, [1, 2, 3])
        meter.return_value.close.assert_called_once()

    def test_service_cancels_running_and_pending_once_and_retains_published(self):
        root = Path(__file__).absolute().parent
        toolchain = Mock(spec=workbench._Toolchain)
        toolchain.resolve.return_value = (Tools(), CAPS)
        sources = [root / f"source-{i}.mkv" for i in range(3)]
        published = root / "已转换" / "source-0.a2.m4a"
        running = threading.Event()

        def probe(path, _tools):
            return MediaInfo(Path(path), ("matroska",), (Stream(2, "audio", "aac"),), stamp=SourceStamp(1, 2))

        def work(plan, tools, out_dir, *, on_event, cancel):
            if plan.media.source == sources[0]:
                on_event(Event("published", 0, path=published))
            else:
                running.set()
            cancel.wait(3)
            raise CoreError("CANCELLED", "测试取消")

        with (patch.object(workbench, "_startup_tools", return_value=toolchain),
              patch.object(workbench, "_local_path", side_effect=lambda path, **_: Path(path)),
              patch.object(workbench, "_probe_media", side_effect=probe),
              patch.object(workbench, "run_plan", side_effect=work) as runner,
              patch.object(scheduler, "LoadMeter") as meter,
              patch.object(scheduler, "_INTERVAL", .01),
              patch.object(os, "process_cpu_count", return_value=4, create=True)):
            meter.return_value.sample.return_value = FREE
            service = workbench.create_workbench()
            items = []
            for i, source in enumerate(sources):
                request = Request("extract")
                plan = workbench.make_plan(probe(source, None), request, CAPS)
                items.append(dict(item_id=str(i), path=str(source), request={"mode": "extract"},
                                  expect_plan=workbench.serialize_plan(plan)["plan_id"]))
            job_id = service.start_job(workbench.StartJobPayload(items=items))["job_id"]
            try:
                self.assertTrue(running.wait(3))
            finally:
                service.cancel_job(job_id)
                self.assertTrue(service.find_job(job_id).finished.wait(3))
            events, done = service.snapshot_job(job_id)
        self.assertTrue(done)
        self.assertEqual(runner.call_count, 2)
        results = [event for _, event in events if event["type"] == "result"]
        self.assertCountEqual([event["item_id"] for event in results], ["0", "1", "2"])
        self.assertTrue(all(event["error"]["code"] == "CANCELLED" for event in results))
        self.assertEqual(next(event for event in results if event["item_id"] == "0")["published"], [str(published)])
        self.assertEqual(events[-1][1], {"type": "job_done", "cancelled": True})


if __name__ == "__main__":
    unittest.main()
