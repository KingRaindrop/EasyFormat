"""Diagnostics stay local and private, including across desktop instance handoff."""
import errno
import json
import os
import subprocess
import sys
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

from desktop_ui import diagnostics as diag


class DiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.data = self.root / "EasyFormat"
        self.folder = diag._directory(self.data, create=True)
        self.pending = self.folder / "native-123456789abc.pending"

    def test_error_types_and_private_trace(self):
        for error, reason in [(FileNotFoundError(), "missing"), (MemoryError(), "memory"),
                              (TimeoutError(), "timeout"), (PermissionError(), "access"),
                              (ImportError(), "component"), (OSError(errno.ENOSPC, "no space"), "space")]:
            self.assertEqual(diag._reason(error), reason)
        try:
            raise ValueError(r"C:\Users\secret-user\video.mp4?key=private")
        except ValueError as exc:
            event = diag._describe(exc, exc.__traceback__, "ui")
        content = json.dumps(event)
        self.assertIn("ValueError", content)
        self.assertIn("test_error_types", content)
        self.assertNotIn("secret-user", content)
        self.assertNotIn("video.mp4", content)
        self.assertNotIn("key=private", content)

    def test_rotation_and_uninstall_skip_unowned_files(self):
        user = self.folder / "report-20200101-010000-aaaaaaaaaaaa.log"
        user.write_bytes(b"mine")
        for number in range(9):
            self.assertTrue(diag._save(self.data, diag._event("ui", "access", str(number))))
        self.assertEqual(len(diag._history(self.data)), 5)
        self.assertEqual(len(list(self.folder.glob("*.log"))), 6)
        self.assertFalse(diag._save(self.data, diag._event("ui", "io", "x" * 30000)))
        self.assertFalse(diag.cleanup_diagnostics(self.data))
        self.assertEqual(list(self.folder.iterdir()), [user])
        self.assertEqual(user.read_bytes(), b"mine")

    def test_fatal_evidence_is_consumed_once_with_private_paths_removed(self):
        self.pending.write_bytes(diag._HEADER + b'Windows fatal exception: access violation\n'
                                 b'  File "C:\\Users\\secret-user\\desktop_ui\\window.py", line 52 in sync\n')
        self.assertIsNone(diag._previous(self.data, self.pending))
        event, saved = diag._previous(self.data, None)
        self.assertTrue(saved)
        self.assertEqual(event["reason"], "violation")
        self.assertIn("window.sync", event["trace"])
        self.assertNotIn("secret-user", event["trace"])
        self.assertIsNone(diag._previous(self.data, None))
        self.assertTrue(diag.cleanup_diagnostics(self.data))
        self.assertFalse(self.folder.exists())

    def test_no_false_warning_for_empty_traces_or_forwarding_instance(self):
        self.pending.write_bytes(diag._HEADER)
        self.assertIsNone(diag._previous(self.data, None))
        self.pending.write_bytes(diag._HEADER + b"Fatal Python error: Aborted")
        reporter = diag.Diagnostics()
        with patch.object(diag.faulthandler, "is_enabled", return_value=False), \
                patch.object(diag.faulthandler, "enable") as enable, \
                patch.object(diag.faulthandler, "disable") as disable:
            reporter.arm(self.data)
            reporter.close()  # A secondary instance never starts watching.
            enable.assert_called_once()
            disable.assert_called_once()
        self.assertEqual(list(self.folder.iterdir()), [self.pending])
        self.assertFalse(diag._history(self.data))

    def test_logs_and_cleanup_reject_a_directory_link(self):
        foreign = self.root / "personal"
        self.folder.rename(foreign)
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(foreign), str(self.folder))
        else:
            self.folder.symlink_to(foreign, target_is_directory=True)
        self.assertFalse(diag._save(self.data, diag._event("ui", "io", "test")))
        self.assertFalse(diag.cleanup_diagnostics(self.data))
        self.assertTrue(foreign.is_dir())
        self.assertFalse(list(foreign.iterdir()))

    @unittest.skipUnless(find_spec("PySide6"), "requires desktop dependencies")
    def test_queued_qt_slot_and_worker_alerts_and_copy(self):
        # A separate offscreen event loop never touches a real Windows clipboard.
        code = r"""
import sys
import threading
from pathlib import Path
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QPushButton, QPlainTextEdit
from desktop_ui import diagnostics as diag
from desktop_ui.i18n import set_language

app = QApplication([])
app.setQuitOnLastWindowClosed(False)
set_language("en")
reporter = diag.Diagnostics()
reporter.data = Path(sys.argv[1])
original = sys.excepthook, threading.excepthook
reporter.watch()

def fail():
    raise PermissionError("private-token")

trigger = QPushButton()
trigger.clicked.connect(fail)
trigger.click()
for _ in range(4):
    app.processEvents()
dialog = reporter._dialog
assert dialog and dialog.isVisible()
assert "PermissionError" in dialog.findChild(QPlainTextEdit).toPlainText()
dialog.findChild(QPushButton, "copyDiagnostics").click()
text = app.clipboard().text()
assert "Access was denied" in text and "private-token" not in text
dialog.accept()
reporter._last = float("-inf")
worker = threading.Thread(target=fail)
worker.start()
worker.join()
assert reporter._dialog is None
app.processEvents()
assert reporter._dialog and reporter._dialog.thread() == app.thread()
assert len(diag._history(reporter.data)) == 2
reporter._dialog.accept()
reporter.close()
assert (sys.excepthook, threading.excepthook) == original
with patch.object(diag, "_dialog") as alert:
    reporter.fatal(ModuleNotFoundError("hidden"))
    alert.return_value.exec.assert_called_once()
    assert alert.call_args.args[1][0]["phase"] == "startup"
"""
        result = subprocess.run([sys.executable, "-B", "-c", code, str(self.data)],
                                cwd=Path(__file__).resolve().parents[1], capture_output=True,
                                env=dict(os.environ, QT_QPA_PLATFORM="offscreen"), timeout=25)
        self.assertEqual(result.returncode, 0, result.stderr)
