"""Keep the native workbench usable with just the desktop dependencies."""
import re
import subprocess
import sys
import unittest
from importlib.util import find_spec
from pathlib import Path


@unittest.skipUnless(find_spec("PySide6"), "requires Qt desktop dependencies")
class DesktopImportTests(unittest.TestCase):
    def test_launcher_exposes_only_desktop_options(self):
        result = subprocess.run([sys.executable, "-B", "desktop_app.py", "--help"],
                                cwd=Path(__file__).resolve().parents[1], capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(set(re.findall(rb"--[a-z-]+", result.stdout)), {b"--help", b"--tools-dir", b"--open"})

    def test_desktop_workbench_import_and_errors(self):
        # Exercise the same import path as the packaged application in a fresh process.
        code = """
import sys
from PySide6.QtWidgets import QMainWindow
from desktop_ui.window import WorkbenchWindow
from format_core.workbench import WorkbenchError, create_workbench

assert issubclass(WorkbenchWindow, QMainWindow)
service = create_workbench()
try:
    service.find_job("unknown")
except WorkbenchError as exc:
    assert str(exc)
else:
    raise AssertionError("unknown job was accepted")

assert not any(name.startswith("PySide6.QtWeb") for name in sys.modules)
"""
        result = subprocess.run([sys.executable, "-B", "-c", code], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
