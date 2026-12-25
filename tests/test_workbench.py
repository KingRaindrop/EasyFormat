"""In-process desktop workbench, file handling and job lifecycle tests."""
from __future__ import annotations

import os
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from pydantic import ValidationError

from format_core import workbench
from format_core.model import Capabilities, CoreError, Event, MediaInfo, SourceStamp, Stream


REQUEST = {"mode": "extract", "target": "m4a", "indices": [2], "encode_audio": False}
CAPS = Capabilities(frozenset({"mp4", "ipod", "matroska"}), frozenset({"aac"}))


class WorkbenchTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="format-workbench-test-")))
        self.tool_dir = self.new_tools("trusted")
        self.untrusted = self.new_tools("candidate")
        self.source = self.root / "双语 样片.mkv"
        self.source.write_bytes(b"test fixture")
        self.output = self.root / "已转换"
        self.output.mkdir()
        self.product = self.output / "双语 样片.a2.m4a"
        self.caps = self.enterContext(patch.object(workbench, "capabilities", return_value=CAPS))
        self.media = MediaInfo(self.source, ("matroska",), (Stream(2, "audio", "aac"),), 4.2,
                               stamp=SourceStamp(12, 1234567890123456789))
        self.probe = self.enterContext(patch.object(
            workbench, "probe", side_effect=lambda path, *_args, **_kwargs: replace(self.media, source=path)))
        self.runner = self.enterContext(patch.object(workbench, "run_plan", side_effect=self.fake_run))
        self.confirm = Mock(return_value=False)
        self.service = workbench.create_workbench(initial_tools_dir=str(self.tool_dir), confirm_tools_fn=self.confirm)

    def new_tools(self, name):
        folder = self.root / name
        folder.mkdir()
        suffix = ".exe" if os.name == "nt" else ""
        for stem in ("ffmpeg", "ffprobe"):
            path = folder / (stem + suffix)
            path.write_bytes(b"not a real executable; mocked")
            if os.name != "nt":
                path.chmod(0o700)
        return folder

    def fake_run(self, plan, tools, out_dir, *, on_event, cancel):
        self.assertIsInstance(out_dir, Path)
        self.assertFalse(cancel.is_set())
        self.product.write_bytes(b"published")
        on_event(Event("started", 0))
        on_event(Event("progress", 0, fraction=0.5))
        on_event(Event("published", 0, fraction=1, path=self.product))
        return (self.product,)

    def plan(self):
        result = self.service.build_plan(workbench.PlanPayload(path=str(self.source), request=REQUEST))
        self.assertTrue(result["ok"], result)
        return result["plan"]

    def item(self, name, token):
        return {"item_id": name, "path": str(self.source), "request": REQUEST, "expect_plan": token}

    def start_job(self, items, out_dir=None, *, checkpoint=None):
        result = self.service.start_job(workbench.StartJobPayload(items=items, out_dir=out_dir),
                                        checkpoint=checkpoint)
        self.assertTrue(result["ok"])
        return result["job_id"]

    def finish(self, job_id):
        self.assertTrue(self.service.find_job(job_id).finished.wait(4))
        rows, done = self.service.snapshot_job(job_id)
        self.assertTrue(done)
        return rows

    def test_preview_cache_invalidates_on_change_and_jobs_reprobe(self):
        self.plan()
        self.plan()
        self.assertEqual(self.probe.call_count, 1)
        self.source.write_bytes(b"edited source with a different size")
        updated = self.plan()
        self.assertEqual(self.probe.call_count, 2)
        job_id = self.start_job([self.item("cache-test", updated["plan_id"])])
        self.finish(job_id)
        self.assertEqual(self.probe.call_count, 3)
        self.runner.assert_called_once()

    def test_accepted_job_releases_its_cache_entries_and_preserves_other_drafts(self):
        draft = self.root / "draft.mkv"
        draft.touch()
        self.service.build_plan(workbench.PlanPayload(path=str(draft), request=REQUEST))
        cost = self.service._preview_cost
        self.finish(self.start_job([self.item("accepted", self.plan()["plan_id"])]))
        self.assertEqual(list(self.service._preview_cache), [draft.resolve()])
        self.assertEqual(self.service._preview_cost, cost)

    def test_batch_edits_reuse_probes_without_sharing_mutable_results(self):
        # A sequential second pass used to evict every entry of the 64-file LRU.
        paths = [self.root / f"track-{i}.mkv" for i in range(96)]
        for path in paths:
            path.touch()
            first = self.service.build_plan(workbench.PlanPayload(path=str(path), request=REQUEST))
            self.assertTrue(first["ok"])
            first["media"]["streams"][0]["codec"] = "user edit"
        for path in paths:
            second = self.service.build_plan(workbench.PlanPayload(
                path=str(path), request={**REQUEST, "target": "auto"}))
            self.assertEqual(second["media"]["streams"][0]["codec"], "aac")
            self.assertEqual(second["plan"]["request"]["target"], "auto")
        self.assertEqual(self.probe.call_count, len(paths))
        with patch.object(workbench.time, "monotonic", return_value=float("inf")):
            self.service.build_plan(workbench.PlanPayload(path=str(paths[0]), request=REQUEST))
        self.assertEqual(self.probe.call_count, len(paths) + 1)

    def test_large_tags_and_tracks_cannot_expand_preview_budget(self):
        with patch.object(workbench, "_PREVIEW_BUDGET", 4):
            self.media = replace(self.media, streams=(replace(self.media.streams[0], title="x" * 4096),))
            self.plan()
            self.plan()
            self.assertFalse(self.service._preview_cache)
            self.assertEqual(self.probe.call_count, 2)
            self.media = replace(self.media, streams=(replace(self.media.streams[0], title="small"),))
            for i in range(4):
                path = self.root / f"test-{i}.mkv"
                path.touch()
                self.service.build_plan(workbench.PlanPayload(path=str(path), request=REQUEST))
            self.assertLessEqual(self.service._preview_cost, 4)
            self.assertEqual(len(self.service._preview_cache), 2)

    def test_second_tool_is_still_rechecked_on_cache_hits(self):
        self.plan()
        Path(self.service.get_tools()["ffprobe"]).write_bytes(b"changed")
        error = self.service.build_plan(workbench.PlanPayload(path=str(self.source), request=REQUEST))["error"]
        self.assertEqual(error["code"], "TOOLS_CHANGED")
        self.probe.assert_called_once()

    def test_batch_and_path_limits(self):
        with self.assertRaises(ValidationError):
            workbench.PlanPayload(path="x" * 1025, request=REQUEST)
        items = [self.item(str(i), None) for i in range(workbench.MAX_BATCH)]
        self.assertEqual(len(workbench.StartJobPayload(items=items).items), 1000)
        with self.assertRaises(ValidationError):
            workbench.StartJobPayload(items=[*items, self.item("overflow", None)])
        with self.assertRaises(workbench.WorkbenchError):
            self.start_job([self.item("same", None), self.item("same", None)])
        self.runner.assert_not_called()

    def test_desktop_poll_releases_events_and_retains_sequence(self):
        job = workbench._JobState()
        for index in range(workbench.MAX_BATCH):
            job.push({"type": "plan", "item_id": index})
            job.push({"type": "event", "item_id": index}, progress=True)
            job.push({"type": "result", "item_id": index})
        pending, finished = job.snapshot(0, consume=True)
        self.assertFalse(finished)
        self.assertEqual([r["item_id"] for _, r in pending if r["type"] == "result"], list(range(1000)))
        self.assertEqual(job.snapshot(0), ([], False))
        job.finish()
        self.assertEqual(job.snapshot(pending[-1][0], consume=True),
                         ([(3001, {"type": "job_done", "cancelled": False})], True))

    def test_changing_tools_without_a_desktop_confirmation_is_refused(self):
        service = workbench.create_workbench(initial_tools_dir=str(self.tool_dir))
        refused = service.set_tools(workbench.ToolsConfigPayload(tools_dir=str(self.untrusted)))
        self.assertEqual(refused["error"]["code"], "TOOLS_NOT_TRUSTED")
        self.caps.assert_not_called()
        self.assertEqual(Path(service.get_tools()["ffmpeg"]).parent, self.tool_dir)

    def test_tool_changes_require_confirmation_and_a_stable_binary(self):
        settings = workbench.ToolsConfigPayload(tools_dir=str(self.untrusted))
        refused = self.service.set_tools(settings)
        self.assertEqual(refused["error"]["code"], "TOOLS_NOT_TRUSTED")
        self.confirm.assert_called_once_with(self.untrusted)
        self.caps.assert_not_called()
        self.confirm.return_value = True
        accepted = self.service.set_tools(settings)
        self.assertTrue(accepted["ok"], accepted)
        self.assertEqual(Path(accepted["ffmpeg"]).parent, self.untrusted)
        self.assertEqual(self.service.get_tools(), accepted)
        self.caps.assert_called_once()
        self.service.get_tools(refresh=True)
        self.assertEqual(self.caps.call_count, 2)
        Path(accepted["ffmpeg"]).write_bytes(b"a different binary, no longer trusted")
        self.assertEqual(self.service.get_tools(refresh=True)["error"]["code"], "TOOLS_CHANGED")
        self.assertEqual(self.caps.call_count, 2)

    def test_local_media_preview_rejects_unsafe_inputs_before_probing(self):
        unsafe = self.root / "run.exe"
        unsafe.write_bytes(b"executable")
        good = self.service.build_plan(workbench.PlanPayload(path=str(self.source), request=REQUEST))
        self.assertEqual(good["media"]["stamp"]["mtime_ns"], str(self.media.stamp.mtime_ns))
        self.assertEqual(good["media"]["streams"][0]["index"], 2)
        for path, error in ((str(unsafe), "INVALID_INPUT"), ("https://bad.example/a.mkv", "INVALID_PATH")):
            with self.subTest(path=path):
                preview = self.service.build_plan(workbench.PlanPayload(path=path, request=REQUEST))
                self.assertFalse(preview["ok"])
                self.assertEqual(preview["error"]["code"], error)
        self.probe.assert_called_once()
        self.confirm.assert_not_called()

    def test_matching_plan_required_and_only_published_paths_open(self):
        preview = self.plan()
        self.assertEqual(preview["plan_id"], self.plan()["plan_id"])
        directory = workbench.OpenPathPayload(path=str(self.output))
        product = workbench.OpenPathPayload(path=str(self.product))
        with patch.object(workbench, "_open_explorer") as explorer:
            self.assertEqual(self.service.open_path(directory)["error"]["code"], "OPEN_NOT_ALLOWED")
            job_id = self.start_job([self.item("missing", None), self.item("stale", "0" * 64),
                                     self.item("match", preview["plan_id"])])
            rows = self.finish(job_id)
            self.assertEqual([i for i, _ in rows], list(range(1, len(rows) + 1)))
            results = {p["item_id"]: p for _, p in rows if p["type"] == "result"}
            self.assertEqual(results["missing"]["error"]["code"], "PLAN_REQUIRED")
            self.assertEqual(results["stale"]["error"]["code"], "PLAN_CHANGED")
            self.assertEqual(results["match"]["published"], [str(self.product)])
            self.assertEqual(rows[-1][1], {"type": "job_done", "cancelled": False})
            self.assertEqual(self.service.snapshot_job(job_id, rows[2][0]), (rows[3:], True))
            self.assertEqual(self.service.snapshot_job(job_id, rows[-1][0]), ([], True))
            self.assertEqual(self.service.open_path(product), {"ok": True})
            explorer.assert_called_once_with(self.product, True)
            explorer.reset_mock()
            self.assertEqual(self.service.open_path(directory), {"ok": True})
            explorer.assert_called_once_with(self.output, False)
        self.runner.assert_called_once()

    def test_invalid_output_directory_never_runs(self):
        token = self.plan()["plan_id"]
        for path in (str(self.root / "does not exist"), r"\\remote\share\out", "relative-dir", str(self.source)):
            with self.subTest(path=path):
                job_id = self.start_job([self.item("good", token)], out_dir=path)
                rows = self.finish(job_id)
                self.assertEqual([row["type"] for _, row in rows], ["result", "job_done"])
                self.assertEqual(rows[0][1]["error"]["code"], "INVALID_PATH")
        self.runner.assert_not_called()

    def test_checkpoint_before_result_without_waiting_for_desktop_poll(self):
        states = []
        entered = threading.Event()
        release = threading.Event()

        def record(item_id, state):
            states.append((item_id, state))
            if state == "done":
                entered.set()
                release.wait(3)

        job = self.start_job([self.item("ready", self.plan()["plan_id"])], checkpoint=record)
        try:
            self.assertTrue(entered.wait(2))
            self.assertEqual(states, [("ready", "partial"), ("ready", "done")])
            rows, done = self.service.snapshot_job(job)
            self.assertFalse(done)
            self.assertNotIn("result", [row["type"] for _, row in rows])
        finally:
            release.set()
        self.assertTrue(self.finish(job)[-2][1]["ok"])

    def test_checkpoint_errors_never_change_task_outcome(self):
        record = Mock(side_effect=OSError("journal is unavailable"))
        items = [self.item("ready", self.plan()["plan_id"]), self.item("changed", "0" * 64)]
        with patch.object(workbench._LOG, "exception"):
            rows = self.finish(self.start_job(items, checkpoint=record))
        results = {r["item_id"]: r for _, r in rows if r["type"] == "result"}
        self.assertTrue(results["ready"]["ok"])
        self.assertEqual(results["changed"]["error"]["code"], "PLAN_CHANGED")
        self.assertEqual(self.product.read_bytes(), b"published")
        self.assertCountEqual([c.args for c in record.call_args_list],
                              [("ready", "partial"), ("ready", "done"), ("changed", "held")])

    def test_pdf_checkpoint_after_first_page_preserved_on_later_failure(self):
        import fitz
        from format_core import doc_core

        src = self.root / "pages.pdf"
        with fitz.open() as pdf:
            pdf.new_page(width=80, height=60)
            pdf.new_page(width=80, height=60)
            pdf.save(src)
        req = {"mode": "transcode", "target": "png"}
        plan = self.service.build_plan(workbench.PlanPayload(path=str(src), request=req))["plan"]
        item = {"item_id": "pdf", "path": str(src), "request": req, "expect_plan": plan["plan_id"]}
        states = []
        seen_before_second_page = []
        publish = doc_core._publish

        def fail_second(staged, folder, stem, ext, suffix):
            if suffix == ".p2":
                seen_before_second_page.extend(states)
                raise CoreError("IO_FAILED", "disk full")
            return publish(staged, folder, stem, ext, suffix)

        with patch.object(doc_core, "_publish", side_effect=fail_second):
            job = self.start_job([item], checkpoint=lambda *args: states.append(args))
            result = self.finish(job)[-2][1]
        self.assertEqual(result["error"]["code"], "IO_FAILED")
        self.assertEqual(result["published"], [str(self.output / "pages.p1.png")])
        self.assertEqual(seen_before_second_page, [("pdf", "partial")])
        self.assertEqual(states, seen_before_second_page)
        states.clear()
        job = self.start_job([item], checkpoint=lambda *args: states.append(args))
        result = self.finish(job)[-2][1]
        self.assertTrue(result["ok"])
        self.assertEqual(len(result["published"]), 2)
        self.assertEqual(states, [("pdf", "partial"), ("pdf", "done")])

    def test_real_progress_refreshes_batch_timeout_but_telemetry_does_not(self):
        clock = Mock()
        clock.monotonic.return_value = 0
        stamps = []

        def run(plan, tools, out_dir, *, on_event, cancel):
            job, = self.service._jobs.values()
            for n, event in enumerate((
                    Event("started", 0),
                    Event("progress", 0, 10, .2, output_bytes=1024),
                    Event("progress", 0, 10, .2, output_bytes=1024, speed="2x", cpu_choice={"load": 94}),
                    Event("progress", 0, 10, .2, output_bytes=2048),
                    Event("progress", 0, 10, .2, output_bytes=2048, resume={"saved": 1}),
                    Event("progress", 0, 20, .4, output_bytes=2048, resume={"saved": 1}),
                    Event("progress", 0, 20, .4, output_bytes=2048, resume={"saved": 1}),
                    Event("progress", 0, 0, 0),
                    Event("progress", 0, 2, .04),
            ), 1):
                clock.monotonic.return_value = 1800 * n
                on_event(event)
                stamps.append(job.last_activity / 1800)
            return ()

        self.runner.side_effect = run
        with patch.object(workbench, "time", clock):
            rows = self.finish(self.start_job([self.item("long", self.plan()["plan_id"])]))
        self.assertEqual(stamps, [1, 2, 2, 4, 5, 6, 6, 6, 9])
        self.assertTrue(rows[-2][1]["ok"])

    def test_watchdog_waits_through_hours_of_work_then_stops_a_real_stall(self):
        clock = Mock()
        clock.monotonic.return_value = 0
        limit = workbench._JOB_TIMEOUT
        with patch.object(workbench, "time", clock):
            job = workbench._JobState()
            waits = []

            def wait(seconds):
                waits.append(seconds)
                self.assertLessEqual(len(waits), 4)
                if len(waits) <= 3:
                    clock.monotonic.return_value += seconds - 10
                    job.push({"type": "event"}, progress=True, advanced=True)
                    clock.monotonic.return_value += 10
                else:
                    clock.monotonic.return_value += seconds
                return False

            with patch.object(job.finished, "wait", side_effect=wait):
                job.watch()
            self.assertEqual(waits, [limit, limit - 10, limit - 10, limit - 10])
            self.assertTrue(job.cancel.is_set())
            self.assertEqual(job.stop_error.code, "JOB_TIMEOUT")
            job.finish()
            self.assertFalse(job.durable[-1][1]["cancelled"])

    def test_cancel_is_idempotent_and_all_items_terminal(self):
        started = threading.Event()

        def cancelled_run(plan, tools, out_dir, *, on_event, cancel):
            started.set()
            cancel.wait(3)
            raise CoreError("CANCELLED", "cancelled")

        self.runner.side_effect = cancelled_run
        token = self.plan()["plan_id"]
        items = [self.item("working", token)]
        items.extend(self.item(f"pending-{i}", token) for i in range(workbench.MAX_BATCH - 1))
        states = []
        job_id = self.start_job(items, checkpoint=lambda *args: states.append(args))
        self.assertTrue(started.wait(2))
        with self.assertRaises(workbench.WorkbenchError):
            self.start_job(items)
        self.assertTrue(self.service.cancel_job(job_id)["ok"])
        self.assertTrue(self.service.cancel_job(job_id)["ok"])
        rows = [row for _, row in self.finish(job_id)]
        self.assertEqual([(r["item_id"], r["error"]["code"]) for r in rows if r["type"] == "result"],
                         [(item["item_id"], "CANCELLED") for item in items])
        self.assertEqual(rows[-1], {"type": "job_done", "cancelled": True})
        self.assertCountEqual(states, [(item["item_id"], "held") for item in items])
        self.runner.assert_called_once()

    def test_unexpected_worker_error_finishes_job_and_keeps_partial_publishes(self):
        def broken_run(plan, tools, out_dir, *, on_event, cancel):
            self.product.write_bytes(b"partially published")
            on_event(Event("published", 0, path=self.product))
            raise RuntimeError("unexpected")

        self.runner.side_effect = broken_run
        states = []
        with patch.object(workbench._LOG, "exception"):
            job_id = self.start_job([self.item("one", self.plan()["plan_id"])],
                                    checkpoint=lambda *args: states.append(args))
            rows = [row for _, row in self.finish(job_id)]
        self.assertEqual(rows[-1], {"type": "job_done", "cancelled": False})
        self.assertFalse(rows[-2]["ok"])
        self.assertEqual(rows[-2]["error"]["code"], "INTERNAL_ERROR")
        self.assertEqual(rows[-2]["published"], [str(self.product)])
        self.assertEqual(states, [("one", "partial")])
        with self.assertRaises(workbench.WorkbenchError):
            self.service.snapshot_job("missing")

    def test_shutdown_cancels_running_work_and_refuses_new_batches(self):
        started = threading.Event()

        def wait_for_shutdown(plan, tools, out_dir, *, on_event, cancel):
            started.set()
            self.assertTrue(cancel.wait(3))
            raise CoreError("CANCELLED", "shutdown")

        self.runner.side_effect = wait_for_shutdown
        items = [self.item("working", self.plan()["plan_id"])]
        job_id = self.start_job(items)
        self.assertTrue(started.wait(2))
        self.assertEqual(self.service.cancel_jobs(), [self.service.find_job(job_id)])
        self.assertEqual(self.finish(job_id)[-1][1], {"type": "job_done", "cancelled": True})
        self.assertFalse(self.service.cancel_jobs())
        with self.assertRaises(workbench.WorkbenchError):
            self.start_job(items)


class WorkbenchStateTests(unittest.TestCase):
    def test_offline_demo_does_not_need_filesystem_or_tools(self):
        with patch.object(workbench, "_startup_tools", return_value=CoreError("TOOLS_MISSING", "offline fixture")):
            service = workbench.create_workbench()
        self.assertEqual(service.get_tools()["error"]["code"], "TOOLS_MISSING")
        response = service.demo_plan(workbench.DemoPlanPayload(request=REQUEST))
        self.assertTrue(response["demo"])
        self.assertTrue(response["plan"]["ready"])
        self.assertIsNone(response["plan"]["stamp"])

    def test_windows_path_rules(self):
        self.assertEqual(workbench._windows_absolute(r"D:\媒体文件\普通 空格.mkv").drive, "D:")
        for path in (r"\\remote\share\media.mkv", r"\\?\C:\media.mkv", r"\\.\COM1", r"C:relative.mkv", r"\file.mkv",
                     r"C:\a\..\media.mkv", r"C:\a\file.mkv:stream", r"D:\test\NUL.mkv", r"C:\test\COM¹.mkv",
                     r"C:\media.mkv.", "C:/media.mkv ", "https://remote/media.mkv"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                workbench._windows_absolute(path)

    def test_progress_history_is_bounded_without_losing_terminal_events(self):
        job = workbench._JobState()
        job.push({"type": "plan"})
        for _ in range(300):
            job.push({"type": "event"}, progress=True)
        job.push({"type": "result"})
        job.finish()
        entries, done = job.snapshot(0)
        self.assertTrue(done)
        self.assertEqual(len(entries), 259)
        self.assertEqual(entries[0][0], 1)
        self.assertEqual(entries[-2:], [(302, {"type": "result"}), (303, {"type": "job_done", "cancelled": False})])

    def test_ui_changes_to_nested_data_do_not_corrupt_job_history(self):
        job = workbench._JobState()
        job.push({"type": "event", "event": {"resume": {"saved": 3}}}, progress=True)
        job.push({"type": "result", "published": ["output.mp4"]})
        rows, _ = job.snapshot(0)
        rows[0][1]["event"]["resume"]["saved"] = 0
        rows[1][1]["published"].clear()
        replay, _ = job.snapshot(0)
        self.assertEqual(replay[0][1]["event"]["resume"]["saved"], 3)
        self.assertEqual(replay[1][1]["published"], ["output.mp4"])

    def test_incremental_snapshots_preserve_interleaved_event_order(self):
        job = workbench._JobState()
        job.push({"type": "plan"})
        job.push({"type": "event"}, progress=True)
        first, done = job.snapshot(0)
        self.assertFalse(done)
        self.assertEqual(job.snapshot(2), ([], False))
        job.push({"type": "event"})
        job.push({"type": "event"}, progress=True)
        job.push({"type": "result"})
        job.finish()
        tail, done = job.snapshot(2)
        self.assertTrue(done)
        self.assertEqual([seq for seq, _ in tail], [3, 4, 5, 6])
        self.assertEqual(job.snapshot(0), (first + tail, True))
        self.assertEqual(job.snapshot(6), ([], True))


if __name__ == "__main__":
    unittest.main()
