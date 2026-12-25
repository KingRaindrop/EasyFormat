"""Per-batch Windows resource controls for FFmpeg, independent of the UI process."""
from __future__ import annotations

import os
import subprocess
import threading

from .child_job import ChildJob, WindowsJob
from .model import CoreError


# Win32 process creation flags. Keep imports usable on non-Windows hosts.
_PRIORITIES = {"idle": 0x40, "below_normal": 0x4000, "normal": 0x20, "above_normal": 0x8000}


class ResourceJob:
    """Share one hard cap across all concurrent outputs, parts, merges and retries."""

    def __init__(self, cpu_limit: int = 0, priority: str = "normal"):
        if type(cpu_limit) is not int or not 0 <= cpu_limit <= 100:
            raise CoreError("INVALID_OPTION", "CPU 占用上限必须是 0 到 100 的整数。")
        if not isinstance(priority, str) or priority not in _PRIORITIES:
            raise CoreError("INVALID_OPTION", "不支持该转换优先级。")
        self.cpu_limit = cpu_limit if cpu_limit < 100 else 0
        self._lock = threading.Lock()
        self._closed = False
        if os.name != "nt" and (self.cpu_limit or priority != "normal"):
            raise CoreError("RESOURCE_LIMIT_UNAVAILABLE", "当前系统不支持 Windows 转换资源设置。")
        self.creationflags = _PRIORITIES[priority] if os.name == "nt" else 0
        try:
            self._job = WindowsJob(self.cpu_limit) if self.cpu_limit else None
        except (AttributeError, OSError) as exc:
            raise CoreError("RESOURCE_LIMIT_UNAVAILABLE", "Windows 无法设置 CPU 上限，请关闭上限后重试。",
                            detail=str(exc)) from exc

    def attach(self, proc: subprocess.Popen) -> ChildJob | None:
        """Return a private cleanup handle only when the batch does not own the child."""
        with self._lock:
            if self._closed:
                raise CoreError("RESOURCE_LIMIT_UNAVAILABLE", "本批次的资源控制已关闭。")
            if self._job is None:
                return ChildJob(proc)
            try:
                self._job.assign(proc)
            except (AttributeError, OSError) as exc:
                raise CoreError("RESOURCE_LIMIT_UNAVAILABLE", "无法将 FFmpeg 加入 CPU 限制作业，请关闭上限后重试。",
                                detail=str(exc)) from exc
            return None

    def close(self) -> None:
        with self._lock:
            self._closed = True
            if self._job is not None:
                self._job.close()

    def __enter__(self) -> ResourceJob:
        return self

    def __exit__(self, *exc) -> None:
        self.close()
