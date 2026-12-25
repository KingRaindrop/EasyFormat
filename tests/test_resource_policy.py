"""Desktop scheduling limits and batch resource snapshots."""
import threading
import unittest
from unittest.mock import Mock, patch

from pydantic import ValidationError

from format_core import scheduler, workbench
from format_core.model import Capabilities, CoreError, Tools
from format_core.scheduler import Workload, _can_start, _next_limit
from format_core.winload import Load
from format_core.workbench import ResourceSettings, StartJobPayload


class ResourcePolicyTests(unittest.TestCase):
    def test_preserves_default_policy_and_validates_custom_values(self):
        self.assertEqual(ResourceSettings().model_dump(), dict(
            cpu_limit=0, priority="normal", max_parallel=4, gpu_parallel=2, gpu_threshold=80))
        for invalid in ({"priority": "realtime"}, {"cpu_limit": -1}, {"cpu_limit": True}, {"cpu_limit": 101},
                        {"gpu_threshold": "80"}, {"gpu_threshold": 0}, {"gpu_threshold": 101},
                        {"gpu_parallel": 0}, {"gpu_parallel": 3}, {"max_parallel": 9},
                        {"max_parallel": 0}, {"unexpected": 1}):
            with self.subTest(invalid=invalid), self.assertRaises(ValidationError):
                ResourceSettings(**invalid)
        with self.assertRaises(ValidationError):
            ResourceSettings().cpu_limit = 30

    def test_gpu_admission_threshold_never_deadlocks_a_single_task(self):
        task = Workload("new", "gpu")
        active = [Workload("busy", "gpu")]
        load = Load(12, 40, 8 << 30, 55)
        self.assertTrue(_can_start(task, active, 3, load, gpu_threshold=56))
        self.assertFalse(_can_start(task, active, 3, load, gpu_threshold=55))
        self.assertFalse(_can_start(task, active, 3, load, gpu_parallel=1))
        self.assertTrue(_can_start(task, [], 1, load, gpu_threshold=1, gpu_parallel=1))
        self.assertTrue(_can_start(task, [], 1, Load(), gpu_threshold=1))
        self.assertFalse(_can_start(task, active, 3, Load(), gpu_threshold=100))
        self.assertTrue(_can_start(Workload("song", "light"), active, 2, load, gpu_threshold=1))

    def test_custom_parallelism_respects_processor_and_memory_limits(self):
        free = Load(10, 40, 8 << 30)
        self.assertEqual(_next_limit(free, 7, 16, 8), 8)
        self.assertEqual(_next_limit(free, 3, 6, 8), 3)
        self.assertEqual(_next_limit(free, 2, 20, 2), 2)
        self.assertEqual(_next_limit(Load(10, 90, 8 << 30), 7, 16, 8), 1)
        cancel = threading.Event()
        calls = []

        def run(i):
            calls.append(i)
            if i == 2:
                cancel.set()

        with patch.object(scheduler, "LoadMeter") as meter:
            scheduler.run_batch(range(10), run, Mock(), cancel, max_parallel=1)
            meter.assert_not_called()
        self.assertEqual(calls, [0, 1, 2])

    def _run(self, policy, paths):
        tools = Mock(spec=workbench._Toolchain)
        tools.resolve.return_value = (Tools(), Capabilities(frozenset(), frozenset()))
        with patch.object(workbench, "_startup_tools", return_value=tools):
            service = workbench.create_workbench()
            payload = StartJobPayload(resources=policy, items=[
                dict(item_id=str(i), path=path, request={"mode": "extract"}) for i, path in enumerate(paths)])
            job = service.start_job(payload)["job_id"]
            self.assertTrue(service.find_job(job).finished.wait(5))
            return [event for _, event in service.snapshot_job(job)[0] if event["type"] == "result"]

    def test_batch_closes_one_shared_job_even_if_dispatch_raises(self):
        policy = ResourceSettings(cpu_limit=25, priority="idle", max_parallel=6, gpu_threshold=40, gpu_parallel=1)
        with (patch("format_core.resource_job.ResourceJob") as job,
              patch.object(workbench, "run_batch", side_effect=CoreError("CANCELLED", "测试")) as dispatch):
            results = self._run(policy, ["a.mp4", "b.mp4"])
            job.assert_called_once_with(25, "idle")
            job.return_value.__exit__.assert_called_once()
            self.assertEqual(dispatch.call_args.kwargs, dict(max_parallel=6, gpu_threshold=40, gpu_parallel=1))
            self.assertEqual([i["error"]["code"] for i in results], ["CANCELLED"] * 2)

    def test_no_cpu_quota_for_images_documents_or_unlimited_audio(self):
        with (patch("format_core.resource_job.ResourceJob") as job,
              patch.object(workbench, "run_batch") as dispatch):
            self._run(ResourceSettings(cpu_limit=25, priority="idle"), ["a.png", "b.docx"])
            self._run(ResourceSettings(cpu_limit=100), ["song.wav"])
            job.assert_not_called()
            self.assertEqual(dispatch.call_count, 2)

    def test_quota_setup_failure_does_not_dispatch_uncapped_work(self):
        error = CoreError("RESOURCE_LIMIT_UNAVAILABLE", "无法设置 CPU 上限")
        with (patch("format_core.resource_job.ResourceJob", side_effect=error),
              patch.object(workbench, "run_batch") as dispatch):
            results = self._run(ResourceSettings(cpu_limit=50), ["video.mp4", "song.flac"])
            dispatch.assert_not_called()
            self.assertEqual([i["error"]["code"] for i in results], [error.code] * 2)
