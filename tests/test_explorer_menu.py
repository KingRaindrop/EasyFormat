"""Test registry boundaries without touching the user's Windows registry."""
from __future__ import annotations

import ctypes
import os
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

from pydantic import ValidationError

from format_core.explorer_menu import ExplorerMenu, launch_command
from format_core.model import CoreError
from format_core.workbench import ExplorerPreference, WorkbenchError, create_workbench


class MemoryRegistry:
    HKEY_CURRENT_USER = object()
    KEY_SET_VALUE = 2
    REG_SZ = 1
    REG_DWORD = 4

    def __init__(self):
        self.values: dict[str, dict] = {}

    def OpenKey(self, root, path):
        assert root is self.HKEY_CURRENT_USER
        self.values[path] if path in self.values else self.missing()
        return nullcontext(path)

    @staticmethod
    def missing():
        raise FileNotFoundError

    def QueryValueEx(self, key, name):
        return self.values[key][name] if name in self.values[key] else self.missing()

    def CreateKeyEx(self, root, path, reserved, access):
        assert root is self.HKEY_CURRENT_USER and access == self.KEY_SET_VALUE
        self.values.setdefault(path, {})
        return nullcontext(path)

    def SetValueEx(self, key, name, reserved, kind, value):
        self.values[key][name] = value, kind

    def DeleteKey(self, root, path):
        assert root is self.HKEY_CURRENT_USER
        if any(key.startswith(path + "\\") for key in self.values):
            raise PermissionError
        try:
            del self.values[path]
        except KeyError:
            raise FileNotFoundError from None


class ExplorerMenuTests(unittest.TestCase):
    def setUp(self):
        self.reg = MemoryRegistry()
        self.menu = ExplorerMenu('"app.exe" --open="%1"', frozenset({"mkv", "png"}), registry=self.reg)
        notifier = patch.object(ExplorerMenu, "_notify_shell")
        self.notify = notifier.start()
        self.addCleanup(notifier.stop)

    def test_opt_in_and_toggle_off_preserve_unrelated_associations(self):
        association = r"Software\Classes\SystemFileAssociations\.png"
        self.reg.values[association] = {"": ("Existing default", self.reg.REG_SZ)}
        self.reg.values[association + r"\shell\OtherApp"] = {}
        before = dict(self.reg.values)
        self.assertFalse(self.menu.status()["enabled"])
        self.assertEqual(self.reg.values, before)
        self.assertTrue(self.menu.apply(True)["enabled"])
        self.assertEqual(len(self.reg.values), len(before) + 4)
        self.assertTrue(all(v["MultiSelectModel"][0] == "Single" for k, v in self.reg.values.items() if k.endswith("EasyFormat.Desktop.Open")))
        self.assertTrue(self.menu.apply(True)["enabled"])
        self.assertFalse(self.menu.apply(False)["enabled"])
        self.assertEqual(self.reg.values, before)

    def test_stale_command_can_be_repaired_or_removed(self):
        self.menu.apply(True)
        moved = ExplorerMenu('"new.exe" --open="%1"', frozenset({"mkv", "png"}), registry=self.reg)
        self.assertTrue(moved.status()["needs_repair"])
        self.assertTrue(moved.apply(True)["enabled"])
        self.assertFalse(self.menu.status()["enabled"])
        moved.apply(False)
        self.assertFalse(moved.status()["needs_repair"])

    def test_menu_language_only_changes_when_explicitly_enabled(self):
        original = "用 EasyFormat 打开"
        english = "Open with EasyFormat"
        self.menu.apply(True)
        self.notify.reset_mock()
        label = Mock(return_value=english)
        menu = ExplorerMenu('"app.exe" --open="%1"', frozenset({"mkv", "png"}), registry=self.reg,
                            label=label, known_labels=frozenset({original, english}))

        def labels():
            return {self.reg.values[key]["MUIVerb"][0] for key in menu._keys}

        self.assertTrue(menu.status()["enabled"])
        self.assertEqual(labels(), {original})
        self.notify.assert_not_called()
        label.assert_not_called()
        self.assertTrue(menu.apply(True)["enabled"])
        self.assertEqual(labels(), {english})
        label.assert_called_once_with()
        label.return_value = original
        self.assertFalse(menu.status()["needs_repair"])
        self.assertEqual(labels(), {english})
        self.notify.assert_called_once_with()
        self.assertTrue(menu.apply(True)["enabled"])
        self.assertEqual(labels(), {original})
        label.reset_mock()
        menu.apply(False)
        label.assert_not_called()
        self.assertFalse(self.reg.values)

    def test_unrecognized_menu_labels_still_require_repair(self):
        self.menu.apply(True)
        verb = self.reg.values[self.menu._keys[0]]
        for invalid in ("Other app", ["not a string"]):
            verb["MUIVerb"] = (invalid, self.reg.REG_SZ)
            self.assertTrue(self.menu.status()["needs_repair"])
            self.assertEqual(verb["MUIVerb"][0], invalid)

    def test_existing_unowned_verb_is_never_overwritten(self):
        self.reg.values[self.menu._keys[0]] = {"MUIVerb": ("Other App", self.reg.REG_SZ)}
        with self.assertRaises(CoreError) as err:
            self.menu.apply(True)
        self.assertEqual(err.exception.code, "EXPLORER_CONFLICT")
        self.menu.apply(False)
        self.assertEqual(list(self.reg.values), [self.menu._keys[0]])

    def test_workbench_requires_boolean_settings_and_an_available_menu(self):
        service = create_workbench(explorer_menu=self.menu)
        self.assertFalse(service.get_explorer_menu()["enabled"])
        with self.assertRaises(ValidationError):
            ExplorerPreference(enabled="true")
        self.assertFalse(self.reg.values)
        self.assertTrue(service.set_explorer_menu(ExplorerPreference(enabled=True))["enabled"])
        self.assertFalse(service.set_explorer_menu(ExplorerPreference(enabled=False))["enabled"])

        unavailable = create_workbench()
        self.assertFalse(unavailable.get_explorer_menu()["available"])
        with self.assertRaisesRegex(WorkbenchError, "资源管理器菜单"):
            unavailable.set_explorer_menu(ExplorerPreference(enabled=True))

    @unittest.skipUnless(os.name == "nt", "Windows command-line parser")
    def test_windows_command_preserves_chinese_spaces_and_shell_metacharacters(self):
        exe = Path(r"C:\Program Files\Python\pythonw.exe")
        script = Path(r"C:\源码 目录\desktop_app.py")
        tools = Path(r"D:\媒体 工具\ffmpeg\bin")
        selected = r"D:\输入 空间\影片 & 花絮.mkv"
        command = launch_command(exe, script, tools).replace("%1", selected)
        parse = ctypes.windll.shell32.CommandLineToArgvW
        parse.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_int)]
        parse.restype = ctypes.POINTER(ctypes.c_wchar_p)
        free = ctypes.windll.kernel32.LocalFree
        free.argtypes = [ctypes.c_void_p]
        free.restype = ctypes.c_void_p
        n = ctypes.c_int()
        argv = parse(command, ctypes.byref(n))
        self.assertTrue(argv)
        try:
            self.assertEqual(argv[:n.value], [str(exe), str(script), "--tools-dir", str(tools), f"--open={selected}"])
        finally:
            free(argv)
