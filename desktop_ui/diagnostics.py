"""Local desktop diagnostics. Keep arguments, exception messages and media paths out of reports."""
from __future__ import annotations

import errno
import faulthandler
import json
import os
import re
import secrets
import stat
import sys
import threading
import time
from collections import deque
from contextlib import suppress
from datetime import datetime
from pathlib import Path

_HEADER = b"EasyFormat diagnostics v1\n"
_FILE = re.compile(r"(?:report-[0-9]{8}-[0-9]{6}-[a-f0-9]{12}\.log|native-[a-f0-9]{12}\.pending)")
_LIMIT = 24 * 1024
_KEEP = 5
# Retain only known, argument-free local IPC messages. Other exception
# messages may contain untrusted file names, URLs or command arguments.
_LAUNCH = {
    "path": "请选择路径有效的本地文件。",
    "ipc": "无法启动 EasyFormat 的本机窗口通信。",
    "lock": "无法获取 EasyFormat 的单实例锁，请检查当前用户的数据目录权限。",
    "busy": "现有 EasyFormat 窗口未响应。请稍后重试，不会再打开一个窗口。",
    "forward": "无法向现有 EasyFormat 窗口发送文件。",
    "ack": "未能确认现有 EasyFormat 窗口收到请求。请检查该窗口后重试。",
    "data": "找不到当前用户的应用数据目录。",
}


def _directory(data: Path, create=False) -> Path:
    folder = data / "diagnostics"
    if not data.is_absolute() or ".." in data.parts or str(data).startswith(("//", "\\\\")):
        raise OSError("Invalid state folder")
    for path in (*reversed(data.parents), data, folder):
        if create and path in (data, folder):
            path.mkdir(mode=0o700, exist_ok=True)
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise OSError("Unexpected state folder")
    return folder


def _read(path: Path) -> bytes:
    info = path.lstat()
    if (not _FILE.fullmatch(path.name) or info.st_nlink != 1 or not stat.S_ISREG(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise OSError("Not a diagnostics file")
    with path.open("rb") as stream:
        if not os.path.samestat(info, os.fstat(stream.fileno())) or stream.readline(64) != _HEADER:
            raise OSError("Not an EasyFormat report")
        return stream.read(_LIMIT)


def cleanup_diagnostics(data_dir: Path) -> bool:
    """Called only by the verified uninstall helper. Never recursively delete data."""
    try:
        folder = _directory(data_dir)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    try:
        ok = True
        for path in folder.iterdir():
            if _FILE.fullmatch(path.name):
                try:
                    _read(path)
                    path.unlink()
                except OSError:
                    ok = False
        with suppress(OSError):
            folder.rmdir()
        return ok
    except OSError:
        return False


def _history(data: Path | None) -> list[dict]:
    records = []
    if not data:
        return records
    with suppress(OSError):
        files = [p for p in _directory(data).glob("report-*.log") if _FILE.fullmatch(p.name)]
        for path in sorted(files, key=lambda p: p.lstat().st_mtime_ns, reverse=True):
            with suppress(OSError, ValueError, RecursionError):
                record = json.loads(_read(path))
                if (isinstance(record, dict) and record.keys() == {"when", "phase", "reason", "trace"}
                        and all(isinstance(v, str) for v in record.values())):
                    records.append(record)
                if len(records) == _KEEP:
                    break
    return records


def _save(data: Path | None, event: dict) -> bool:
    if not data:
        return False
    try:
        folder = _directory(data, create=True)
        raw = _HEADER + json.dumps(event, ensure_ascii=True, indent=2).encode("ascii")
        if len(raw) > _LIMIT:
            return False
        path = folder / f"report-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(6)}.log"
        with path.open("xb") as stream:
            stream.write(raw)
        previous = sorted((p for p in folder.glob("report-*.log") if p != path and _FILE.fullmatch(p.name)),
                          key=lambda p: p.lstat().st_mtime_ns, reverse=True)
        for old in previous[_KEEP - 1:]:
            with suppress(OSError):
                _read(old)
                old.unlink()
        return True
    except OSError:
        return False


def _reason(exc: BaseException) -> str:
    if isinstance(exc, MemoryError):
        return "memory"
    if isinstance(exc, PermissionError):
        return "access"
    if isinstance(exc, FileNotFoundError):
        return "missing"
    if isinstance(exc, ImportError):
        return "component"
    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, OSError) and (exc.errno == errno.ENOSPC or getattr(exc, "winerror", None) == 112):
        return "space"
    if isinstance(exc, OSError):
        return "io"
    if isinstance(exc, (TypeError, ValueError, KeyError, IndexError)):
        return "input"
    return "unknown"


def _name(text: str) -> str:
    return text if re.fullmatch(r"[A-Za-z_<>][\w.<>]{0,95}", text, re.ASCII) else "?"


def _event(phase: str, reason: str, trace: str) -> dict:
    return {"when": datetime.now().astimezone().isoformat(timespec="seconds"),
            "phase": phase, "reason": reason, "trace": trace}


def _describe(exc: BaseException, tb, phase: str) -> dict:
    # A traceback rendered with format_exception would include local paths,
    # potentially sensitive messages, source text and command arguments.
    frames = deque(maxlen=24)
    while tb is not None:
        code = tb.tb_frame.f_code
        module = _name(tb.tb_frame.f_globals.get("__name__", "?"))
        frames.append(f"{module}.{_name(code.co_name)}  +{tb.tb_lineno}")
        tb = tb.tb_next
    detail = _name(type(exc).__name__)
    if isinstance(exc, OSError):
        for key in ("errno", "winerror"):
            number = getattr(exc, key, None)
            if isinstance(number, int):
                detail += f"  {key}={number}"
    reason = _reason(exc)
    if phase == "startup" and len(exc.args) == 1 and isinstance(exc.args[0], str):
        reason = next((key for key, value in _LAUNCH.items() if value == exc.args[0]), reason)
    return _event(phase, reason, "\n".join((detail, *frames)))


def _previous(data: Path, active: Path | None):
    """Only a genuine faulthandler fatal signature warrants a restart notice."""
    latest = None
    with suppress(OSError):
        folder = _directory(data)
        for path in folder.glob("native-*.pending"):
            if path == active:
                continue
            with suppress(OSError, ValueError):
                raw = _read(path)
                if not raw:
                    # An empty trace could also mean power loss or a forced stop.
                    path.unlink()
                    continue
                text = raw.decode("ascii", "replace")
                if not text.startswith(("Fatal Python error:", "Windows fatal exception:")):
                    continue
                reason = "native"
                if "access violation" in text.partition("\n")[0].lower():
                    reason = "violation"
                trace = ["Native fault"]
                for filename, line, func in re.findall(r'File "([^"\n]+)", line ([0-9]{1,8}) in ([^\n]+)', text)[:24]:
                    trace.append(f"{_name(Path(filename).stem)}.{_name(func.strip())}  +{line}")
                event = _event("native", reason, "\n".join(trace))
                event["when"] = datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat(timespec="seconds")
                path.unlink()
                latest = event, _save(data, event)
    return latest


def _explain(record):
    from .i18n import tr

    title = {
        "startup": tr("EasyFormat 无法启动"),
        "worker": tr("后台任务意外中断"),
        "ui": tr("界面操作未能完成"),
        "native": tr("上次运行时 EasyFormat 意外退出"),
    }.get(record["phase"], tr("EasyFormat 遇到异常"))
    cause, action = {
        "memory": (tr("系统未能分配所需的内存。"),
                   tr("关闭占用内存较多的程序，在「转换与资源」中调低并发数，再分批处理。")),
        "access": (tr("系统拒绝访问。文件可能被占用，或当前账户缺少权限。"),
                   tr("关闭占用文件的程序，确认文件夹允许当前账户读写，再重试。")),
        "space": (tr("系统报告磁盘空间不足。"),
                  tr("检查系统盘和输出盘的剩余空间，清理不需要的文件或更换输出目录。")),
        "missing": (tr("系统找不到所需的文件或目录。"),
                    tr("检查路径和外接磁盘。若程序文件缺失，请运行安装包修复或完整解压便携包。")),
        "component": (tr("程序组件加载失败，可能缺失或版本不兼容。"),
                      tr("关闭程序，运行同版本安装包修复，或将完整的便携包解压到新目录。")),
        "timeout": (tr("等待响应超时，程序或设备可能仍在忙碌。"),
                    tr("先查看已经打开的工作台和任务状态，稍后再试，避免重复提交。")),
        "io": (tr("系统操作失败，可能与本地存储、文件权限或窗口通信有关。"),
               tr("检查磁盘和账户权限。如果其他窗口正在转换，请等待任务完成后再重启程序。")),
        "input": (tr("程序未能处理当前数据，可能是输入异常或程序内部状态有误。"),
                  tr("检查文件和参数，确认队列与输出结果后再重试。若再次出现，请复制诊断详情。")),
        "native": (tr("记录到了底层组件的致命异常，现有信息不足以判断具体原因。"),
                   tr("先核对输出文件，再恢复未完成的任务。如果问题反复出现，请修复安装并保留诊断详情。")),
        "violation": (tr("系统报告了无效的内存访问，具体出错组件尚未确定。"),
                      tr("核对输出文件，尝试使用 CPU 编码。若问题持续，请检查驱动更新并修复安装。")),
    }.get(record["reason"], (tr("程序遇到未处理的异常，具体原因尚未确定。"),
                             tr("先检查当前队列和输出文件。若问题反复出现，请复制诊断详情并重启程序。")))
    if record["reason"] in _LAUNCH:
        cause = tr(_LAUNCH[record["reason"]])
        action = tr("先查看已经打开的工作台和任务状态，稍后再试，避免重复提交。")
    return title, cause, action


def _dialog(parent, records, saved=True):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import (QApplication, QComboBox, QDialog, QHBoxLayout, QLabel, QPlainTextEdit,
                                   QPushButton, QVBoxLayout)
    from .i18n import tr

    dialog = QDialog(parent)
    dialog.setObjectName("diagnosticsDialog")
    dialog.setWindowTitle(tr("本地诊断 · EasyFormat"))
    dialog.resize(580, 400 if records else 190)
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(22, 20, 22, 18)
    layout.setSpacing(12)

    def label(role):
        item = QLabel()
        item.setTextFormat(Qt.TextFormat.PlainText)
        item.setProperty("role", role)
        item.setWordWrap(True)
        layout.addWidget(item)
        return item

    title = label("sectionTitle")
    history = QComboBox()
    history.addItems([r["when"] for r in records])
    history.setVisible(len(records) > 1)
    layout.addWidget(history)
    summary = label("body")
    details = QPlainTextEdit()
    details.setObjectName("diagnosticsText")
    details.setAccessibleName(tr("诊断详情"))
    details.setReadOnly(True)
    details.setVisible(bool(records))
    layout.addWidget(details, 1)
    note = label("muted")
    note.setText(tr("仅保存在此电脑，最多保留最近 5 条记录，不会自动上传。") if saved else
                 tr("无法写入本地诊断日志。关闭窗口前可复制详情。"))
    row = QHBoxLayout()
    copy = QPushButton(tr("复制诊断详情"))
    copy.setObjectName("copyDiagnostics")
    copy.setVisible(bool(records))
    copy.setProperty("role", "secondary")
    row.addWidget(copy)
    row.addStretch()
    close = QPushButton(tr("关闭"))
    close.setProperty("role", "primary")
    close.setDefault(True)
    close.clicked.connect(dialog.accept)
    row.addWidget(close)
    layout.addLayout(row)

    def display(index):
        record = records[index]
        headline, cause, action = _explain(record)
        title.setText(headline)
        summary.setText(cause + "\n\n" + action)
        details.setPlainText(f"EasyFormat  ·  {record['when']}\n{record['phase']} / {record['reason']}\n{record['trace']}")
        copy.setText(tr("复制诊断详情"))

    def copy_text():
        QApplication.clipboard().setText("\n\n".join((title.text(), summary.text(), details.toPlainText())))
        copy.setText(tr("已复制到剪贴板"))

    if records:
        display(0)
        history.currentIndexChanged.connect(display)
        copy.clicked.connect(copy_text)
    else:
        title.setText(tr("暂无本地诊断记录"))
        summary.hide()
    return dialog


def show_diagnostics(parent) -> None:
    from PySide6.QtCore import QStandardPaths

    path = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.GenericDataLocation)
    dialog = _dialog(parent, _history(Path(path) / "EasyFormat" if path else None))
    dialog.exec()
    dialog.deleteLater()


def _fallback(exc):
    # Qt or the translation catalog itself may have failed to import.
    name = _name(type(exc).__name__)
    text = f"EasyFormat could not start ({name}). Repair the installation or extract the entire portable archive."
    if os.name == "nt":
        import ctypes
        if ctypes.windll.kernel32.GetUserDefaultUILanguage() & 1023 == 4:
            text = "EasyFormat 启动失败。请修复安装或完整解压便携包。" + f" ({name})"
        ctypes.windll.user32.MessageBoxW(None, text, "EasyFormat", 0x10)
    elif sys.stderr:
        print(text, file=sys.stderr)


class Diagnostics:
    def __init__(self):
        self.data = None
        self._file = self._pending = self._relay = self._dialog = None
        self._last = float("-inf")
        self._lock = threading.Lock()
        self._previous_hooks = None

    def arm(self, data: Path) -> None:
        self.data = data
        if faulthandler.is_enabled():
            return  # Preserve an existing debugger's handler.
        with suppress(OSError, RuntimeError, ValueError):
            folder = _directory(data, create=True)
            pending = folder / f"native-{secrets.token_hex(6)}.pending"
            self._file = pending.open("xb", buffering=0)
            self._pending = pending
            self._file.write(_HEADER)
            faulthandler.enable(file=self._file, all_threads=False)

    def watch(self) -> None:
        """Call only after acquiring the desktop lock. Worker hooks never touch widgets."""
        from PySide6.QtCore import QObject, Qt, Signal, Slot

        reporter = self

        class Relay(QObject):
            event_ready = Signal(object)

            @Slot(object)
            def display(self, payload):
                reporter._show(payload)

        self._relay = Relay()
        self._relay.event_ready.connect(self._relay.display, Qt.ConnectionType.QueuedConnection)
        self._previous_hooks = sys.excepthook, threading.excepthook
        sys.excepthook = self._uncaught
        threading.excepthook = self._thread
        previous = _previous(self.data, self._pending)
        if previous:
            self._relay.event_ready.emit(previous)

    def _thread(self, args):
        self._uncaught(args.exc_type, args.exc_value, args.exc_traceback, "worker")

    def _uncaught(self, kind, exc, tb, phase="ui"):
        if not isinstance(exc, Exception):
            return
        # Avoid recursive message boxes or a flood of files from a failing timer.
        with self._lock:
            now = time.monotonic()
            if now - self._last < 3:
                return
            self._last = now
        with suppress(Exception):
            event = _describe(exc, tb, phase)
            self._relay.event_ready.emit((event, _save(self.data, event)))

    def _show(self, payload):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication

        if self._dialog is not None or QApplication.closingDown():
            return
        record, saved = payload
        parent = QApplication.activeModalWidget() or QApplication.activeWindow()
        self._dialog = _dialog(parent, [record], saved)
        self._dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._dialog.finished.connect(lambda _: setattr(self, "_dialog", None))
        self._dialog.open()

    def fatal(self, exc: Exception):
        try:
            event = _describe(exc, exc.__traceback__, "startup")
            saved = _save(self.data, event)
            from PySide6.QtWidgets import QApplication

            if QApplication.instance() is not None:
                _dialog(None, [event], saved).exec()
                return
        except Exception:
            pass
        _fallback(exc)

    def close(self):
        if self._previous_hooks:
            sys.excepthook, threading.excepthook = self._previous_hooks
            self._previous_hooks = None
        if self._file:
            with suppress(OSError, RuntimeError):
                faulthandler.disable()
            self._file.close()
            with suppress(OSError):
                _read(self._pending)
                self._pending.unlink()
            self._file = None
