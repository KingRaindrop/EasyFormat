"""Opt-in classic Explorer file verb, scoped to the current user's registry."""
from __future__ import annotations

import os
import re
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path

from .model import CoreError

_VERB = "EasyFormat.Desktop.Open"
_OWNER = "EasyFormat.Desktop.Managed"
_LABEL = "用 EasyFormat 打开"


def launch_command(executable: Path, script: Path | None = None, tools_dir: Path | None = None) -> str:
    """Only fixed launcher arguments; Explorer substitutes one quoted path after '--open='."""
    parts = [executable, *([script] if script is not None else [])]
    for path in (*parts, *([tools_dir] if tools_dir is not None else [])):
        if not path.is_absolute() or any(c in str(path) for c in '"%\r\n\x00'):
            raise ValueError("右键菜单的程序或工具目录必须是有效的绝对路径，不能包含 % 符号。")
    args = [str(path) for path in parts]
    if tools_dir is not None:
        args.extend(("--tools-dir", str(tools_dir)))
    # Always quote the program name, even if only a later argument contains spaces.
    return f'"{args[0]}"' + (" " + subprocess.list2cmdline(args[1:]) if len(args) > 1 else "") + ' --open="%1"'


class ExplorerMenu:
    """Reads/writes only this app's verbs; never touches default handlers or HKLM."""

    def __init__(self, command: str, extensions: frozenset[str], *, registry=None,
                 label: Callable[[], str] | None = None,
                 known_labels: frozenset[str] = frozenset()) -> None:
        if registry is None:
            import winreg as registry
        if not extensions or any(not re.fullmatch(r"[a-z0-9]{1,12}", ext) for ext in extensions):
            raise ValueError("Invalid Explorer file extension allowlist")
        self._reg = registry
        self._command = command
        self._label = label
        # Existing verbs stay valid when a different UI language is selected.
        self._known_labels = tuple(known_labels | {_LABEL})
        self._keys = tuple(rf"Software\Classes\SystemFileAssociations\.{ext}\shell\{_VERB}" for ext in sorted(extensions))
        self._lock = threading.RLock()

    def _read(self, path: str, name: str):
        reg = self._reg
        try:
            with reg.OpenKey(reg.HKEY_CURRENT_USER, path) as key:
                return reg.QueryValueEx(key, name)[0]
        except FileNotFoundError:
            return None

    def _exists(self, path: str) -> bool:
        reg = self._reg
        try:
            with reg.OpenKey(reg.HKEY_CURRENT_USER, path):
                return True
        except FileNotFoundError:
            return False

    def _owned(self, path: str) -> bool:
        return self._read(path, _OWNER) == 1

    def status(self) -> dict[str, bool]:
        with self._lock:
            owned = [key for key in self._keys if self._owned(key)]
            active = len(owned) == len(self._keys) and all(
                self._read(key + r"\command", "") == self._command
                and self._read(key, "MUIVerb") in self._known_labels
                and self._read(key, "MultiSelectModel") == "Single"
                for key in owned
            )
            return {"available": True, "enabled": active, "needs_repair": bool(owned) and not active}

    def apply(self, enabled: bool) -> dict[str, bool]:
        reg = self._reg
        changed = False
        with self._lock:
            try:
                if enabled and any(self._exists(key) and not self._owned(key) for key in self._keys):
                    raise CoreError("EXPLORER_CONFLICT", "检测到不属于本应用的同名菜单项，未覆盖。")
                label = self._label() if enabled and self._label else _LABEL
                for path in self._keys:
                    if enabled:
                        with reg.CreateKeyEx(reg.HKEY_CURRENT_USER, path, 0, reg.KEY_SET_VALUE) as verb:
                            reg.SetValueEx(verb, _OWNER, 0, reg.REG_DWORD, 1)
                            changed = True
                            reg.SetValueEx(verb, "MUIVerb", 0, reg.REG_SZ, label)
                            reg.SetValueEx(verb, "MultiSelectModel", 0, reg.REG_SZ, "Single")
                        with reg.CreateKeyEx(reg.HKEY_CURRENT_USER, path + r"\command", 0, reg.KEY_SET_VALUE) as command:
                            reg.SetValueEx(command, "", 0, reg.REG_SZ, self._command)
                    elif self._owned(path):
                        try:
                            reg.DeleteKey(reg.HKEY_CURRENT_USER, path + r"\command")
                        except FileNotFoundError:
                            pass
                        reg.DeleteKey(reg.HKEY_CURRENT_USER, path)
                        changed = True
                return self.status()
            except OSError as exc:
                message = "无法更新右键菜单，请检查权限后重试。"
                if changed:
                    message += "部分条目可能已更新，可重新启用修复，或清理已注册的菜单。"
                raise CoreError("EXPLORER_REGISTRY_FAILED", message, detail=str(exc)) from exc
            finally:
                if changed:
                    self._notify_shell()

    @staticmethod
    def _notify_shell() -> None:
        if os.name == "nt":
            import ctypes
            try:
                ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)  # SHCNE_ASSOCCHANGED
            except (AttributeError, OSError):
                pass  # Explorer can refresh on its own even if notification is unavailable.
