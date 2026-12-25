"""Local, crash-only queue recovery. No system preferences or media engines."""
from __future__ import annotations

import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

if find_spec("PySide6"):
    from PySide6.QtCore import QCoreApplication, QSettings
    from desktop_ui.controller import WorkbenchController, request_for
    from desktop_ui.session import QueueSession


@unittest.skipUnless(find_spec("PySide6"), "requires Qt")
class SessionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QCoreApplication.instance() or QCoreApplication([])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = QueueSession(self.root)
        self.addCleanup(self.store.end)
        self.settings = QSettings(str(self.root / "prefs.ini"), QSettings.Format.IniFormat)
        self.rows = [
            dict(path=str(self.root / "课程.mp4"), id="1"*32, plan="a"*64, state="active",
                 request=dict(request_for("transcode"), video_codec="hevc", video_rate_mode="size",
                              video_target_bytes=19500000, video_segments=3, video_threads=12,
                              video_acceleration="cpu", indices=[0, 2]), priority=True),
            dict(path=str(self.root / "音乐.wav"), id="2"*32, plan="b"*64, state="active",
                 request=dict(request_for("transcode", "mp3"), audio_sample_rate=44100, audio_bitrate_kbps=192)),
            dict(path=str(self.root / "报表.xlsx"), id="3"*32, request=request_for("transcode", "csv")),
        ]

    def controller(self):
        with patch("desktop_ui.controller.create_workbench"):
            c = WorkbenchController(settings=self.settings)
        c.service.cancel_jobs.return_value = []
        self.addCleanup(c.shutdown)
        return c

    def save(self):
        self.assertTrue(self.store.save(self.rows, self.rows[1]["id"], (None, True), begin=True))
        self.store.end()

    def test_parameters_selection_and_priority_round_trip_no_overwrite_permission(self):
        self.save()
        c = self.controller()
        self.assertTrue(c.restore_session())
        self.assertEqual(c.destination, (None, True))
        self.assertTrue(c.recovery_prompt)
        self.assertEqual(c.selected_id, "2"*32)
        self.assertEqual([item.request for item in c.items.values()], [r["request"] for r in self.rows])
        self.assertTrue(next(iter(c.items.values())).priority)
        self.assertNotIn("overwrite", self.store.path.read_text(encoding="utf8"))
        c.start()
        c.service.start_job.assert_not_called()
        c.decide_recovery("review")
        self.assertFalse(c.resuming)
        self.assertFalse(c.active)

    def test_discard_is_local_and_does_not_remove_source_or_new_launch_files(self):
        self.save()
        source = Path(self.rows[0]["path"])
        source.write_bytes(b"source")
        c = self.controller()
        c.restore_session()
        c.offer_paths([str(self.root / "new.wav")])
        c.decide_recovery("discard")
        self.assertFalse(c.items)
        self.assertEqual(source.read_bytes(), b"source")
        self.assertEqual([r.path for r in self.store.load().rows], [str(self.root / "new.wav")])

    def test_repeated_restart_during_preview_preserves_only_interrupted_tasks(self):
        self.save()
        c = self.controller()
        self.assertTrue(c.restore_session())
        c.decide_recovery("continue")
        c.offer_paths([str(self.root / "extra.png")])
        restarted = self.controller()
        self.assertTrue(restarted.restore_session())
        self.assertEqual(restarted.interrupted, {"1"*32: "a"*64, "2"*32: "b"*64})
        self.assertEqual(len(restarted.items), 4)
        restarted.service.start_job.assert_not_called()
        c.set_output(str(self.root))
        self.assertEqual([r.state for r in self.store.load().rows], ["draft"] * 4)

    def test_corrupt_edit_cannot_remove_the_last_task(self):
        import json
        row = self.rows[-1]
        self.assertTrue(self.store.save([row], row["id"], (None, False)))
        token = self.store.load().edits
        invalid = dict(selected=None, source_folder=False, out_dir=None, remove=row["id"])
        self.store.results.write_bytes(f"edits {token}\n{json.dumps(invalid)}\n".encode())
        c = self.controller()
        self.assertFalse(c.restore_session())
        c.service.start_job.assert_not_called()

    def test_no_submission_for_corrupt_journal_or_partial_writes(self):
        for invalid in (b"invalid", b"unrelated\n", None):
            with self.subTest(invalid=invalid):
                self.save()
                if invalid:
                    self.store.results.write_bytes(invalid)
                else:
                    self.store.results.unlink()
                rows = self.store.load().rows
                self.assertEqual([r.state for r in rows], ["partial", "partial", "draft"])

    def test_previous_output_blocks_retry_and_does_not_grant_open_permissions(self):
        self.assertTrue(self.store.save(self.rows, None, (None, False), begin=True))
        self.store.checkpoint("1"*32, "partial")
        self.store.checkpoint("2"*32, "held")
        self.store.end()
        c = self.controller()
        c.restore_session()
        c.decide_recovery("continue")
        self.assertFalse(c.resuming)
        self.assertEqual([i.review for i in c.items.values()], ["partial", "held", None])
        self.assertEqual([i.status for i in c.items.values()], ["blocked", "blocked", "probing"])
        c.service.open_path.assert_not_called()

    def test_unreadable_and_unknown_queue_does_not_run(self):
        c = self.controller()
        for invalid in (b"{", b'{"version":2}', b"not-json"):
            self.store.path.write_bytes(invalid)
            self.assertFalse(c.restore_session())
            self.assertFalse(c.items)
        self.rows[0]["request"]["video_threads"] = -1
        self.save()
        self.assertFalse(c.restore_session())
        c.service.start_job.assert_not_called()

    def test_idle_edits_are_saved_even_while_tools_are_pending_and_normal_exit_clears(self):
        c = self.controller()
        c.offer_paths([row["path"] for row in self.rows])
        self.assertEqual([r.state for r in self.store.load().rows], ["draft"] * 3)
        c.tools = {"ok": True}
        c._drain_paths()
        c.submit = lambda *_: None
        c.change(c.selected, self.rows[0]["request"])
        c.toggle_priority(c.selected_id)
        c.set_output(str(self.root))
        c.remove(next(reversed(c.items)))
        snapshot = self.store.load()
        self.assertEqual(snapshot.rows[0].request.video_target_bytes, 19500000)
        self.assertTrue(snapshot.rows[0].priority)
        self.assertEqual(len(snapshot.rows), 2)
        self.assertEqual(snapshot.out_dir, str(self.root))
        c.shutdown()
        self.assertFalse(self.store.results.exists() or self.store.path.exists())

    def test_failed_atomic_save_keeps_previous_snapshot(self):
        self.save()
        before = self.store.path.read_bytes()
        with patch("desktop_ui.session._replace", side_effect=OSError("disk full")):
            self.assertFalse(self.store.save(self.rows[:1], None, (None, False)))
        self.assertEqual(before, self.store.path.read_bytes())

    def test_legacy_append_log_and_mismatched_slot_order(self):
        self.save()
        import json
        data = json.loads(self.store.path.read_bytes())
        data.pop("edits", None)
        original = self.store.results.read_bytes()
        legacy = data["batch"] + "\n" + "1" * 32 + " partial\n" + "1" * 32 + " done\n"
        self.store.path.write_text(json.dumps(data), encoding="utf-8")
        self.store.results.write_bytes(legacy.encode("ascii"))
        self.assertEqual([row.state for row in self.store.load().rows], ["done", "active", "draft"])
        # The byte offsets of a new-format table must not silently follow a reordered queue.
        data["rows"].reverse()
        self.store.path.write_text(json.dumps(data), encoding="utf-8")
        self.store.results.write_bytes(original)
        self.assertEqual([row.state for row in self.store.load().rows], ["draft", "partial", "partial"])

    def test_one_page_holds_a_thousand_inflight_states(self):
        rows = [dict(self.rows[0], id=f"{i:032x}", path=str(self.root / f"片段-{i}.mp4")) for i in range(1000)]
        self.assertTrue(self.store.save(rows, None, (None, True), begin=True))
        self.assertLess(self.store.path.stat().st_size, 260000)
        self.assertLess(self.store.results.stat().st_size, 4096)
        size = self.store.results.stat().st_size
        for row in reversed(rows):
            self.store.checkpoint(row["id"], "partial")
            self.store.checkpoint(row["id"], "done")
        self.assertTrue(self.store.end())
        self.assertEqual(self.store.results.stat().st_size, size)
        saved = QueueSession(self.root).load()
        self.assertTrue(all(row.state == "done" for row in saved.rows))
        self.assertTrue(all(row.request.video_target_bytes == 19500000 for row in saved.rows))
        self.assertEqual(saved.rows[13].request.indices, [0, 2])

    def test_idle_edits_survive_without_replacing_the_base(self):
        c = self.controller()
        c.tools = {"ok": True}
        c.submit = lambda *_: None
        c.offer_paths([str(self.root / f"draft-{i}.png") for i in range(300)])
        items = list(c.items.values())
        first = self.store.path.read_bytes()
        for item in items[1:21]:
            c.toggle_priority(item.id)
        c.select(items[21].id)
        c.set_output(str(self.root))
        c.change(items[21], request_for("transcode", "webp"))
        c.remove(items[-1].id)
        self.assertLess(self.store.results.stat().st_size, len(first))
        self.assertEqual(self.store.path.read_bytes(), first)
        with self.store.results.open("ab") as log:
            log.write(b'{"a torn write"')
        saved = self.store.load()
        self.assertEqual(len(saved.rows), 299)
        self.assertEqual([r.id for r in saved.rows if r.priority], [item.id for item in items[1:21]])
        self.assertEqual(saved.rows[21].request.target, "webp")
        self.assertEqual(saved.out_dir, str(self.root))
        self.assertEqual(saved.selected, items[21].id)
        # An interrupted tail causes the next edit to atomically compact the current state.
        c.toggle_priority(items[0].id)
        self.assertTrue(self.store.load().rows[0].priority)
        self.assertEqual(len(self.store.load().rows), 299)

    def test_crash_while_creating_result_table_must_not_replay_completed_files(self):
        with patch("desktop_ui.session.mmap", side_effect=OSError("mapping unavailable")):
            self.assertFalse(self.store.save(self.rows, None, (None, False), begin=True))
        self.store.end()
        self.assertEqual([r.state for r in self.store.load().rows], ["partial", "partial", "draft"])

    def test_completed_video_records_reconciled_before_normal_shutdown(self):
        from desktop_ui.recovery import Recovery, PendingVideo
        c = self.controller()
        videos = [PendingVideo(path=str(self.root / f"movie-{i}.mp4"), out_dir=None,
                               request=self.rows[0]["request"], plan_id="a"*64) for i in range(25)]
        ids = [f"{i:032x}" for i in range(len(videos))]
        c._recorded = dict(zip(ids, videos))
        c._submitted = {key: "a"*64 for key in ids}
        self.assertTrue(c.recovery.remember(videos))
        with patch.object(c.recovery, "_save", wraps=c.recovery._save) as write:
            for key in ids[:-1]:
                c._forget_successes([(0, {"type": "result", "item_id": key, "ok": True})])
            self.assertEqual(write.call_count, 0)
            c.shutdown()
            self.assertEqual(write.call_count, 1)
        self.assertEqual(Recovery(self.settings).records, videos[-1:])
