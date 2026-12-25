"""Preserve child process diagnostics, and explain only recognized failures."""
from importlib.util import find_spec
import subprocess
import unittest
from unittest.mock import patch

from format_core.model import CoreError
from format_core.probe import _run
from format_core.workbench import _error


class ProcessStatusTests(unittest.TestCase):
    def test_probe_preserves_code_status_and_stderr_separately(self):
        status = 0xC0000005
        process = subprocess.CompletedProcess([], status, b"", b"last diagnostic")
        with patch("format_core.probe._capture_probe", return_value=process), self.assertRaises(CoreError) as raised:
            _run(["ffprobe"], 10, "PROBE", "媒体探测")
        self.assertEqual(_error(raised.exception), {
            "code": "PROBE_FAILED", "message": f"媒体探测失败（退出码 {status}）。",
            "detail": "last diagnostic", "returncode": status,
        })
        self.assertNotIn("returncode", _error(CoreError("CANCELLED", "Cancelled")))


@unittest.skipUnless(find_spec("PySide6"), "requires Qt desktop dependencies")
class FailureHintTests(unittest.TestCase):
    def setUp(self):
        from desktop_ui.failures import failure_hint
        from desktop_ui.i18n import language, set_language

        self.hint = failure_hint
        self.addCleanup(set_language, language())
        set_language("en")

    def test_windows_status_signed_and_unsigned(self):
        from desktop_ui.i18n import set_language

        error = {"code": "FFMPEG_FAILED", "returncode": 0xC0000005, "detail": "raw output"}
        original = error.copy()
        hint = self.hint(error)
        self.assertIn("0xC0000005", hint)
        self.assertIn("CPU", hint)
        self.assertEqual(error, original)
        self.assertEqual(hint, self.hint({**error, "returncode": -1073741819}))
        self.assertIn("LibreOffice", self.hint({**error, "code": "DOC_FAILED"}))
        self.assertIn("dependency", self.hint({**error, "returncode": 0xC0000135}))
        set_language("zh_CN")
        self.assertIn("异常退出", self.hint(error))

    def test_windows_fault_categories_and_impact(self):
        from desktop_ui.i18n import set_language

        for status, english, chinese in (
            (0xC0000005, "invalid memory access", "无效内存访问"),
            (0xC00000FD, "thread stack overflow", "线程栈溢出"),
            (0xC0000374, "heap corruption", "堆内存损坏"),
            (0xC0000409, "fast-fail", "快速失败保护"),
        ):
            with self.subTest(status=hex(status)):
                error = {"code": "FFMPEG_FAILED", "returncode": status}
                set_language("en")
                self.assertIn(english, self.hint(error))
                self.assertIn("Conversion stopped", self.hint(error))
                set_language("zh_CN")
                self.assertIn(chinese, self.hint(error))
                self.assertIn("本次转换中断", self.hint(error))

    def test_no_crash_guess_for_unrelated_codes_or_untrusted_text(self):
        for status in (1, -1, -22, 0xFFFFFFFF, 0xC000013A, 0x1C0000005, None):
            error = {"code": "FFMPEG_FAILED", "returncode": status,
                     "detail": r"Error opening input file C:\CUDA\no space left on device 0xC0000005.mp4"}
            self.assertEqual(self.hint(error), "")
        for code in (None, "CANCELLED", "PLAN_BLOCKED", "UNRELATED"):
            self.assertEqual(self.hint({"code": code, "returncode": 0xC0000005, "detail": "permission denied"}), "")

    def test_evidence_drives_the_suggested_fix(self):
        for code, detail, expected in (
            ("IO_FAILED", "[WinError 32] 文件正由另一进程使用", "using this file"),
            ("FFMPEG_FAILED", "CUDA: No space left on device", "disk space"),
            ("FFMPEG_FAILED", "OpenEncodeSessionEx failed", "GPU"),
            ("PROBE_FAILED", "moov atom not found", "index"),
            ("PROBE_FAILED", r"C:\permission denied.mp4: Invalid data found when processing input", "input data"),
            ("TOOL_START_FAILED", "[WinError 193] ...", "incompatible"),
            ("TOOLS_MISSING", "", "ffprobe.exe"),
            ("CAPABILITIES_TIMEOUT", "", "respond"),
        ):
            with self.subTest(code=code, detail=detail):
                self.assertIn(expected, self.hint({"code": code, "detail": detail}))
