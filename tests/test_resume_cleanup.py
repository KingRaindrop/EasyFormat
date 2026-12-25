"""Uninstall cleanup is constrained to owned locks in known local output folders."""
import os
import subprocess
import sys
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

from format_core import resume
from format_core.model import Tools
from tests.test_resume_store import FPS, SPEC, _media


@unittest.skipUnless(find_spec("PySide6"), "requires Qt desktop dependencies")
class ResumeCleanupTests(unittest.TestCase):
    def setUp(self):
        from desktop_ui import recovery

        self.recovery = recovery
        self.enterContext(patch.object(resume, "_tracker", None))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = self.root / "原片 1.mp4"
        self.source.write_bytes(b"original")
        self.data = self.root / "EasyFormat"
        self.data.mkdir()
        self.ini = self.data / "recovery.ini"
        self.index = self.data / "resume-index"
        self.output = self.root / "custom"
        self.output.mkdir()

    def store(self, out):
        return resume.ResumeStore(out, _media(self.root), SPEC, Tools(), None)

    def save(self, out):
        with self.store(out) as store, store.stage() as stage:
            store.select(SPEC, 300, FPS)
            part = stage / "output-0.mp4"
            part.write_bytes(b"encoded")
            store.save(0, 100, part)
        return out / ".easyformat-resume"

    def remember(self, out_dir=None, source_folder=False):
        from PySide6.QtCore import QSettings
        settings = QSettings(str(self.ini), QSettings.Format.IniFormat)
        pending = self.recovery.PendingVideo(
            path=str(self.source), out_dir=out_dir, source_folder=source_folder,
            request={"mode": "transcode", "target": "mp4"}, plan_id="a" * 64)
        state = self.recovery.Recovery(settings)
        self.assertTrue(state.remember([pending]))
        return state

    def clean(self):
        return self.recovery.cleanup_resume_data(self.data)

    def test_uninstall_entry_is_guarded_and_uses_the_user_data_location(self):
        from contextlib import nullcontext
        from desktop_ui import maintenance
        from PySide6.QtCore import QStandardPaths

        self.recovery.track_resume_data(self.data)
        cache = self.save(self.output)
        self.enterContext(patch.object(sys, "argv", ["EasyFormat.exe", "/clean-resume"]))
        self.enterContext(patch.dict(os.environ, {"USERPROFILE": str(self.root)}))
        self.enterContext(patch.object(QStandardPaths, "writableLocation", return_value=str(self.root)))
        state = {"Running": False, "Uninstall": False}
        self.enterContext(patch.object(maintenance, "_mutex",
                                      side_effect=lambda name, create: nullcontext(state[name])))
        self.assertEqual(maintenance.run_packaged(self.fail), 1)
        state.update(Running=True, Uninstall=True)
        self.assertEqual(maintenance.run_packaged(self.fail), 1)
        self.assertTrue(cache.exists())
        state["Running"] = False
        self.assertEqual(maintenance.run_packaged(self.fail), 0)
        self.assertFalse(cache.exists())
        self.assertFalse(self.index.exists())
        self.assertTrue(self.source.is_file())

    def test_legacy_pending_directories_only_and_ini_unchanged(self):
        self.remember(str(self.output))
        self.remember(source_folder=True)
        self.remember()
        original = self.ini.read_bytes()
        default = self.root / "已转换"
        default.mkdir()
        folders = [self.save(out) for out in (self.output, self.root, default)]
        other = self.root / "unrelated"
        other.mkdir()
        untracked = self.save(other)
        self.assertFalse(self.index.exists())
        self.assertTrue(self.clean())
        self.assertFalse(any(folder.exists() for folder in folders))
        self.assertTrue(untracked.is_dir())
        self.assertEqual(self.ini.read_bytes(), original)
        self.assertEqual(self.source.read_bytes(), b"original")

    def test_dismissed_request_is_tracked_without_touching_user_files(self):
        self.recovery.track_resume_data(self.data)
        state = self.remember(str(self.output))
        cache = self.save(self.output)
        self.assertTrue(state.forget(state.records))
        self.assertTrue(any(self.index.glob("*.json")))
        user = cache / "my-file.mp4"
        user.write_bytes(b"personal")
        self.assertTrue(self.clean())
        self.assertEqual(list(cache.iterdir()), [user])
        self.assertEqual(user.read_bytes(), b"personal")
        self.assertFalse(self.index.exists())
        self.assertTrue(self.clean())

    def test_active_owner_blocks_cleanup_and_success_retires_index(self):
        self.recovery.track_resume_data(self.data)
        cache = self.save(self.output)
        with self.store(self.output) as store:
            self.assertFalse(self.clean())
            self.assertTrue(any(cache.glob("*.mp4")))
            self.assertTrue(any(self.index.glob("*.json")))
            store.finish()
        self.assertFalse(self.index.exists())
        self.assertFalse(cache.exists())

    def test_forged_or_replaced_marker_not_removed(self):
        self.recovery.track_resume_data(self.data)
        cache = self.save(self.output)
        marker, = cache.glob("*.lock")
        part, = cache.glob("*.mp4")
        original = marker.read_bytes()
        for contents in [b"user lock", b"EasyFormat resume v1 " + b"b" * 24]:
            marker.write_bytes(contents)
            self.assertFalse(self.clean())
            self.assertEqual(marker.read_bytes(), contents)
            self.assertEqual(part.read_bytes(), b"encoded")
        marker.write_bytes(original)
        self.assertTrue(self.clean())

    def test_linked_cache_rejected(self):
        self.recovery.track_resume_data(self.data)
        cache = self.save(self.output)
        outside = self.root / "foreign"
        cache.rename(outside)
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(outside), str(cache))
        else:
            cache.symlink_to(outside, target_is_directory=True)
        self.assertFalse(self.clean())
        self.assertTrue(any(outside.glob("*.mp4")))

    def test_replaced_part_is_not_deleted_even_at_original_size(self):
        self.recovery.track_resume_data(self.data)
        cache = self.save(self.output)
        part, = cache.glob("*.mp4")
        part.write_bytes(b"private")
        self.assertFalse(self.clean())
        self.assertEqual(part.read_bytes(), b"private")

    def test_no_marker_is_created_when_cleaning_a_stale_entry(self):
        self.recovery.track_resume_data(self.data)
        cache = self.save(self.output)
        lock, = cache.glob("*.lock")
        lock.unlink()
        self.assertTrue(self.clean())
        self.assertFalse(any(cache.glob("*.lock")))
        self.assertTrue(any(cache.glob("*.mp4")))

    def test_crash_reclaims_only_known_stage_files(self):
        self.remember(source_folder=True)
        proc = subprocess.run([sys.executable, "-B", "-c",
                               "import sys; from tests.test_resume_store import _interrupted, Path; "
                               "_interrupted(Path(sys.argv[1]))", str(self.root)], timeout=15)
        self.assertEqual(proc.returncode, 17)
        cache = self.root / ".easyformat-resume"
        self.assertTrue(any(cache.glob(".stage-*")))
        self.assertTrue(self.clean())
        self.assertFalse(cache.exists())
