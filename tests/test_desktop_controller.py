"""Native queue scheduling and progress notifications without a GUI or real tools."""
from __future__ import annotations

import unittest
import tempfile
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

if find_spec("PySide6") is not None:
    from PySide6.QtCore import QCoreApplication, QSettings
    from PySide6.QtTest import QSignalSpy
    from desktop_ui import controller
    from desktop_ui.recovery import Recovery


@unittest.skipUnless(find_spec("PySide6"), "requires Qt")
class ControllerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QCoreApplication.instance() or QCoreApplication([])

    def setUp(self):
        with patch.object(controller, "create_workbench"):
            self.c = controller.WorkbenchController()
        self.c.service.cancel_jobs.return_value = []
        self.addCleanup(self.c.shutdown)
        self.c.tools = {"ok": True}
        self.updates = []
        self.c.changed.connect(lambda: self.updates.append("full"))
        self.c.progress_changed.connect(lambda: self.updates.append("progress"))
        self.pending = []
        self.c.submit = lambda fn, done: self.pending.append((fn, done))
        self.c.service.build_plan.side_effect = lambda payload: {
            "ok": True, "media": {"source": payload.path}, "plan": {"ready": True, "plan_id": "a" * 64},
        }

    def complete_one(self, index=0):
        fn, done = self.pending.pop(index)
        done(fn(), None)

    def test_large_drop_limits_work_and_coalesces_fast_background_previews(self):
        paths = [f"{i}.mkv" for i in range(10000)]
        warnings = []
        self.c.message.connect(lambda tone, text: warnings.append(tone))
        with patch.object(controller, "path_key", wraps=controller.path_key) as normalize:
            self.c.offer_paths(paths)
        self.assertLessEqual(normalize.call_count, controller.MAX_FILES + 1)
        self.assertEqual(warnings, ["warn"])
        self.assertEqual([i.path for i in self.c.items.values()], paths[:controller.MAX_FILES])
        self.complete_one()
        self.assertTrue(self.c.selected.ready)
        self.assertEqual(self.updates, ["full", "full"])
        # All remaining previews finish within one GUI frame.
        while self.pending:
            self.complete_one()
        self.assertEqual(len(self.c.ready), controller.MAX_FILES)
        self.assertEqual(self.updates, ["full"] * 3)
        self.assertFalse(self.c._plan_updates.isActive())

    def test_slow_last_file_does_not_hide_background_results(self):
        self.c.offer_paths(["first.mkv", "second.mkv", "slow.mkv"])
        self.complete_one()
        self.complete_one()
        self.assertTrue(QSignalSpy(self.c.changed).wait(1000))
        self.assertEqual(len(self.c.ready), 2)
        self.complete_one()
        self.assertEqual(len(self.c.ready), 3)

    def test_selection_overtakes_pending_files_without_changing_batch_order(self):
        paths = ["first.mkv", "second.mkv", "third.mkv", "last.mkv"]
        self.c.offer_paths(paths)
        self.assertEqual(len(self.pending), 2)
        self.c.select(next(reversed(self.c.items)))
        self.complete_one()
        self.assertTrue(self.c._plan_updates.isActive())
        self.c.change(self.c.selected, controller.request_for("remux", "mkv"))
        self.complete_one(1)  # Out-of-order result from the obsolete revision of last.mkv.
        self.assertEqual(self.c.service.build_plan.call_args.args[0].path, "last.mkv")
        self.assertIsNone(self.c.selected.plan)
        self.complete_one(1)
        self.assertTrue(self.c.selected.ready)
        self.assertEqual(self.c.service.build_plan.call_args.args[0].request.mode, "remux")
        self.complete_one(1)
        self.complete_one()
        self.assertEqual([i.path for i in self.c.ready], paths)

    def test_priority_preserves_each_group_and_cannot_change_mid_batch(self):
        self.c.offer_paths([f"{i}.mp4" for i in range(5)])
        while self.pending:
            self.complete_one()
        items = self.c.ready
        for index in [4, 2, 1, 2]:
            self.c.toggle_priority(items[index].id)
        self.assertEqual(self.c.ready, items)
        self.c.service.start_job.return_value = {"ok": True, "job_id": "job"}
        self.c.service.snapshot_job.return_value = ([], False)
        self.c.start()
        self.complete_one()
        task = self.c.service.start_job.call_args.args[0]
        self.assertEqual([i.item_id for i in task.items], [items[n].id for n in (1, 4, 0, 2, 3)])
        self.c.toggle_priority(items[3].id)
        self.assertFalse(items[3].priority)
        self.poll({"type": "result", "item_id": items[1].id, "ok": True, "published": ["done.mp4"]})
        self.assertEqual(self.c.batch_progress, (1, 5))
        self.c.cancel()
        self.poll({"type": "job_done", "cancelled": True})
        self.assertEqual(self.c.batch_progress, (0, 0))
        self.assertEqual([i.status for i in items], ["cancelled", "done"] + ["cancelled"] * 3)

    def test_bulk_applies_settings_without_copying_track_numbers_or_touching_protected_items(self):
        self.c.service.build_plan.side_effect = lambda payload: {
            "ok": True, "media": {"source": payload.path, "streams": [{"kind": "video", "index": 0}]},
            "plan": {"ready": True, "plan_id": "a" * 64}}
        self.c.offer_paths([f"{i}.mp4" for i in range(8)])
        while self.pending:
            self.complete_one()
        src, changed, blocked, custom, restored, done, music, partial = self.c.ready
        self.c.change(src, dict(controller.request_for("transcode"), indices=[1], video_width=1280))
        self.assertFalse(self.c.similar_items(src))
        self.complete_one()
        blocked.status = "blocked"
        custom.request["indices"] = [4]
        restored.restored_plan_id = "a" * 64
        done.status = "done"
        music.media["streams"] = [{"kind": "audio"}, {"kind": "video", "attached_pic": True}]
        partial.published.append("partial.mp4")
        self.assertEqual(self.c.similar_items(src), [changed, blocked])
        self.c.apply_to_similar(src, lambda items: False)
        self.assertFalse(self.pending)
        self.updates.clear()
        self.c.apply_to_similar(src, lambda items: True)
        self.assertEqual(self.updates, ["full"])
        self.assertEqual(len(self.pending), 2)
        while self.pending:
            self.complete_one()
        self.assertEqual(src.request["indices"], [1])
        self.assertEqual(custom.request["indices"], [4])
        for item in (changed, blocked):
            self.assertEqual(item.request, dict(src.request, indices=None))
            self.assertTrue(item.ready)
        for item in (custom, restored, done, music, partial):
            self.assertEqual(item.request["mode"], "extract")
        self.assertFalse(self.c.similar_items(src))

    def test_bulk_application_cannot_extend_a_confirmation_to_new_files(self):
        self.c.service.build_plan.side_effect = lambda payload: {
            "ok": True, "media": {"source": payload.path, "streams": [{"kind": "image", "index": 0}]},
            "plan": {"ready": True, "plan_id": "a" * 64}}
        self.c.offer_paths(["first.jpg", "next.png"])
        self.complete_one()
        self.complete_one()
        self.c.change(self.c.selected, controller.request_for("transcode", "webp"))
        self.complete_one()

        def confirm(items):
            self.c.offer_paths(["another.png"])
            return True

        self.c.apply_to_similar(self.c.selected, confirm)
        self.assertEqual([i.request["target"] for i in self.c.items.values()], ["webp", "png", "png"])

    def test_large_recovery_round_trip_and_partial_completion(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        prefs = QSettings(str(Path(tmp) / "prefs.ini"), QSettings.Format.IniFormat)
        records = [controller.PendingVideo(path=str(Path(tmp) / f"视频-{i}.mkv"), out_dir=None,
                                          request=controller.request_for("transcode"), plan_id="a" * 64)
                   for i in range(controller.MAX_FILES)]
        recovery = Recovery(prefs)
        self.assertTrue(recovery.remember(records))
        self.assertEqual(Recovery(prefs).records, records)
        self.assertTrue(recovery.forget(records[::2]))
        self.assertEqual(Recovery(prefs).records, records[1::2])

    def test_parallel_previews_do_not_duplicate_edits_or_revive_removed_items(self):
        self.c.offer_paths(["one.mp4", "two.mp4"])
        item, removed = self.c.items.values()
        self.c.change(item, controller.request_for("remux", "mp4"))
        self.c.change(item, controller.request_for("transcode", "mp4"))
        self.c.remove(removed.id)
        self.complete_one(1)
        self.assertEqual(len(self.pending), 1)
        self.complete_one()
        self.assertIsNone(item.plan)
        self.complete_one()
        self.assertEqual(self.c.service.build_plan.call_args.args[0].request.mode, "transcode")
        self.assertEqual(self.c.ready, [item])

    def test_background_images_share_delivery_without_stale_results(self):
        self.c.offer_paths([f"{i}.png" for i in range(100)])
        items = list(self.c.items.values())
        self.assertEqual(len(self.pending), 1)
        self.complete_one()
        self.assertTrue(items[0].ready)
        self.assertGreater(len(self.c._planning), 1)
        self.assertLessEqual(len(self.c._planning), 24)
        self.c.change(items[1], controller.request_for("transcode", "jpg"))
        self.c.remove(items[2].id)
        self.c.select(items[-1].id)
        self.complete_one()
        self.assertIsNone(items[1].plan)
        self.assertNotIn(items[2].id, self.c.items)
        self.complete_one()
        self.assertTrue(items[-1].ready)
        while self.pending:
            self.complete_one()
        self.assertEqual(len(self.c.ready), 99)
        self.assertEqual(items[1].request["target"], "jpg")
        self.assertEqual([i.path for i in self.c.ready], [i.path for i in items if i is not items[2]])

    def test_slow_image_yields_to_new_selection_and_later_files_stay_in_order(self):
        self.c.offer_paths([f"{i}.png" for i in range(60)])
        self.complete_one()
        items = list(self.c.items.values())
        self.c.select(items[-1].id)
        with patch.object(controller.time, "monotonic", side_effect=[10.0, 10.04]):
            self.complete_one()
        self.assertTrue(items[1].ready)
        self.assertIsNone(items[2].plan)
        self.assertEqual(list(self.c._planning), [items[-1].id])
        self.complete_one()
        self.assertEqual(next(iter(self.c._planning)), items[2].id)
        while self.pending:
            self.complete_one()
        self.assertEqual(self.c.ready, items)

    def test_preview_error_isolated_in_one_image_group(self):
        def build(plan):
            if plan.path == "4.png":
                raise OSError("unavailable")
            return {"ok": True, "media": {"source": plan.path}, "plan": {"ready": True}}
        self.c.service.build_plan.side_effect = build
        self.c.offer_paths([f"{i}.png" for i in range(30)])
        while self.pending:
            self.complete_one()
        self.assertEqual(len(self.c.ready), 29)
        self.assertEqual(list(self.c.items.values())[4].error["message"], "unavailable")

    def test_image_and_document_previews_are_exclusive(self):
        paths = ["one.mp4", "two.mp4", "book.pdf", "photo.png", "three.mp4"]
        self.c.offer_paths(paths)
        self.assertEqual(len(self.pending), 2)
        for _ in range(4):
            self.complete_one()
            self.assertEqual(len(self.pending), 1)
        self.complete_one()
        self.assertEqual([i.path for i in self.c.ready], paths)

    def test_tools_and_conversion_wait_for_inflight_previews(self):
        self.c.offer_paths(["one.mp4", "two.mp4", "three.mp4"])
        self.c.service.get_tools.return_value = {"ok": True}
        self.c.refresh_tools(refresh=True)
        self.assertEqual(len(self.pending), 2)
        self.complete_one()
        self.assertEqual(len(self.pending), 1)
        self.complete_one()
        self.complete_one()  # Tools refresh now schedules the pending and refreshed files.
        self.assertEqual(len(self.pending), 2)
        self.c.service.start_job.return_value = {"ok": True, "job_id": "job"}
        self.c.service.snapshot_job.return_value = ([], False)
        self.complete_one()
        chosen = self.c.ready[0]
        self.c.start()
        self.assertTrue(self.c.active)
        self.complete_one()
        self.assertEqual(len(self.pending), 1)
        self.complete_one()
        self.assertEqual(len(self.pending), 1)
        self.complete_one()
        payload = self.c.service.start_job.call_args.args[0]
        self.assertEqual([i.item_id for i in payload.items], [chosen.id])

    def start_job(self):
        self.c.offer_paths(["source.mkv"])
        self.complete_one()
        self.c.service.start_job.return_value = {"ok": True, "job_id": "job"}
        self.c.service.snapshot_job.return_value = ([], False)
        self.c.start()
        self.complete_one()
        self.updates.clear()

    def poll(self, *events):
        self.c.service.snapshot_job.return_value = (list(enumerate(events, self.c._cursor + 1)), False)
        self.c._poll_job()

    def test_engine_fault_is_explained_in_completion_notice(self):
        self.start_job()
        item = self.c.selected
        notices = QSignalSpy(self.c.message)
        fault = {"code": "FFMPEG_FAILED", "message": "FFmpeg", "returncode": -1073741819}
        self.poll({"type": "result", "item_id": item.id, "ok": False, "published": [], "error": fault},
                  {"type": "job_done", "cancelled": False})
        self.assertEqual(notices.count(), 1)
        tone, text = notices.at(0)
        self.assertEqual(tone, "error")
        for term in ("FFmpeg", "0xC0000005", "CPU"):
            self.assertIn(term, text)
        self.assertEqual(item.error, fault)

    def test_only_running_progress_skips_full_refresh(self):
        self.start_job()
        item = self.c.selected
        progress = {"item_id": item.id, "type": "event", "event": {"kind": "progress", "fraction": .5}}
        self.poll({"item_id": item.id, "type": "plan"}, progress)
        self.poll(progress, progress)
        self.assertEqual(item.progress["fraction"], .5)
        self.poll(progress, {"type": "result", "item_id": item.id, "ok": True, "published": ["out.m4a"]})
        self.poll({"type": "job_done", "cancelled": False})
        self.assertEqual(self.updates, ["full", "progress", "full", "full"])
        self.assertFalse(self.c.active)
        self.assertEqual(item.published, ["out.m4a"])
        self.assertEqual(item.status, "done")

    def test_cancel_drains_deferred_duplicates_once(self):
        self.start_job()
        item = self.c.selected
        self.c.offer_paths(["source.mkv", "other.mkv", "./other.mkv"])
        self.c.offer_paths(["other.mkv"])
        self.assertEqual(len(self.c.items), 1)
        self.c.cancel()
        self.poll({"type": "job_done", "cancelled": True})
        self.assertEqual(item.status, "cancelled")
        self.assertEqual(self.updates, ["full", "full"])
        self.assertEqual(len(self.c.items), 2)
        self.complete_one()
        self.assertTrue(self.c.selected.ready)

    def test_snapshot_error_refreshes_and_unlocks_queue(self):
        self.start_job()
        self.c.service.snapshot_job.side_effect = RuntimeError("failed")
        self.c._poll_job()
        self.c.service.cancel_job.assert_called_once_with("job")
        self.assertEqual(self.updates, ["full"])
        self.assertFalse(self.c.active)
        self.assertEqual(self.c.selected.status, "error")

    def video_job(self, *, replace=False):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.settings = QSettings(str(root / "prefs.ini"), QSettings.Format.IniFormat)
        self.c.recovery = Recovery(self.settings)
        self.c.service.build_plan.side_effect = lambda payload: {
            "ok": True, "media": {"source": payload.path, "streams": [{"index": 0, "kind": "video"}]},
            "plan": {"ready": True, "plan_id": "a" * 64, "outputs": [{}], "excluded": []},
        }
        self.c.set_output(None if replace else str(root / "输出"), source_folder=replace)
        self.c.offer_paths([str(root / "片段 1.mp4"), str(root / "片段 2.mp4")])
        self.complete_one()
        self.complete_one()
        for item in self.c.items.values():
            self.c.change(item, {**controller.request_for("transcode"), "video_codec": "hevc",
                                 "video_acceleration": "cpu", "video_cpu_auto": True,
                                 "video_width": 1280, "video_height": 720, "indices": [0, 1]})
            self.complete_one()
        self.c.service.start_job.return_value = {"ok": True, "job_id": "job"}
        self.c.service.snapshot_job.return_value = ([], False)
        self.c.start(confirm_overwrite=(lambda items: True) if replace else None)
        self.assertEqual(len(Recovery(self.settings).records), 2)
        self.complete_one()
        return list(self.c.items.values())

    def test_restore_source_folders_never_restores_overwrite_consent(self):
        self.video_job(replace=True)
        payload = self.c.service.start_job.call_args.args[0]
        self.assertTrue(payload.overwrite_source and payload.source_folder)
        self.assertIsNone(payload.out_dir)
        self.assertNotIn("overwrite_source", self.settings.value(self.settings.allKeys()[0]))
        self.poll({"type": "job_done", "cancelled": True})
        self.c.items.clear()
        self.c.set_output(None)
        self.c.recovery = Recovery(self.settings)
        self.c.restore_videos()
        self.assertEqual(self.c.destination, (None, True))
        self.complete_one()
        self.complete_one()
        self.c.service.snapshot_job.return_value = ([], False)
        self.c.start()
        self.complete_one()
        payload = self.c.service.start_job.call_args.args[0]
        self.assertTrue(payload.source_folder)
        self.assertFalse(payload.overwrite_source)

    def test_overwrite_guard_binds_confirmation_to_exact_files_and_plans(self):
        self.video_job()
        self.poll({"type": "job_done", "cancelled": True})
        for item in self.c.items.values():
            item.status = "ready"
        self.assertFalse(self.c.can_overwrite)
        self.c.set_output(None, source_folder=True)
        self.assertTrue(self.c.can_overwrite)
        item = self.c.selected
        for fields in ({"outputs": []}, {"outputs": [{}, {}]}, {"excluded": [1]}):
            with self.subTest(fields=fields), patch.dict(item.plan, fields):
                self.assertFalse(self.c.can_overwrite)
        with patch.dict(item.request, mode="extract"):
            self.assertFalse(self.c.can_overwrite)
        for partial in ({"kind": "document", "codec": "pdf"}, {"kind": "image", "dispositions": ["animated"]}):
            with self.subTest(partial=partial), patch.dict(item.media, streams=[partial]):
                self.assertFalse(self.c.can_overwrite)
        self.c.start(confirm_overwrite=lambda files: False)
        self.assertFalse(self.c.active)

        def change_queue(files):
            self.c.remove(files[0].id)
            return True

        self.c.start(confirm_overwrite=change_queue)
        self.assertFalse(self.c.active)
        self.c.service.start_job.assert_called_once()

    def test_restart_preserves_original_video_settings_but_does_not_run(self):
        done, pending = self.video_job()
        self.poll({"type": "event", "item_id": done.id, "event": {"kind": "published"}})
        self.assertEqual([r.path for r in Recovery(self.settings).records], [pending.path])
        self.poll({"type": "result", "item_id": done.id, "ok": True, "published": ["完成.mp4"]},
                  {"type": "job_done", "cancelled": True})
        out_dir = self.c.out_dir
        self.c.items.clear()
        self.c.set_output(None)
        self.c.recovery = Recovery(self.settings)
        self.c.restore_videos()
        self.assertFalse(self.c.active)
        self.assertEqual(len(self.c.items), 1)
        self.assertEqual(self.c.selected.request, pending.request)
        self.assertEqual(self.c.out_dir, out_dir)
        self.assertEqual(self.c.selected.status, "probing")
        self.complete_one()
        self.assertEqual(self.c.pending_videos, [])
        self.assertTrue(self.c.selected.ready)
        self.c.service.start_job.assert_called_once()

    def test_cancelled_video_keeps_saved_count_and_can_continue(self):
        first, second = self.video_job()
        self.poll({"type": "event", "item_id": first.id, "event": {"kind": "progress", "fraction": .43}},
                  {"type": "event", "item_id": first.id, "event": {"kind": "cancelled", "resume": {"saved": 2}}},
                  {"type": "job_done", "cancelled": True})
        self.assertEqual(first.progress, {"kind": "progress", "fraction": .43, "resume": {"saved": 2}})
        self.assertEqual(self.c.cancelled_videos, [first, second])
        self.c.service.snapshot_job.return_value = ([], False)
        self.c.start()
        self.complete_one()
        for item in (first, second):
            self.poll({"type": "result", "item_id": item.id, "ok": True, "published": ["done.mp4"]})
        self.poll({"type": "job_done", "cancelled": False})
        self.assertFalse(Recovery(self.settings).records)

    def test_restoration_never_overwrites_current_queue_or_output(self):
        first, second = self.video_job()
        self.poll({"type": "job_done", "cancelled": True})
        self.c.remove(first.id)
        self.c.remove(second.id)
        out_dir = self.c.out_dir
        self.c.set_output(None)
        self.c.offer_paths([first.path])
        self.complete_one()
        chosen = self.c.selected
        self.c.restore_videos()
        self.assertIsNone(self.c.out_dir)
        self.assertEqual(len(self.c.items), 1)
        self.c.set_output(out_dir)
        self.c.restore_videos()
        self.complete_one()
        self.assertEqual(chosen.request["mode"], "extract")
        self.assertEqual(len(self.c.items), 2)
        self.assertEqual([r.path for r in self.c.pending_videos], [first.path])
        self.c.dismiss_videos()
        self.assertEqual([r.path for r in Recovery(self.settings).records], [second.path])

    def test_shutdown_drains_late_completed_videos(self):
        first, second = self.video_job()
        self.c.service.snapshot_job.return_value = ([
            (1, {"type": "event", "item_id": first.id, "event": {"kind": "published"}})
        ], False)
        self.c.shutdown()
        self.assertEqual([r.path for r in Recovery(self.settings).records], [second.path])

    def test_corrupt_recovery_is_not_restored(self):
        self.video_job()
        key, = self.settings.allKeys()
        original = self.settings.value(key)
        self.settings.setValue(key, original.replace('"smart"', '"vbr"'))
        self.assertFalse(Recovery(self.settings).records)
        self.settings.setValue(key, '[{"path":')
        self.assertFalse(Recovery(self.settings).records)
