"""Windows job handles for one child or a group of FFmpeg processes."""
from __future__ import annotations

import ctypes as ct
import os
import subprocess

_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_JOB_OBJECT_CPU_RATE_CONTROL_INFORMATION = 15
_JOB_OBJECT_CPU_RATE_CONTROL_ENABLE = 0x1
_JOB_OBJECT_CPU_RATE_CONTROL_HARD_CAP = 0x4


class _BasicLimits(ct.Structure):
    _fields_ = [("process_time", ct.c_int64), ("job_time", ct.c_int64), ("flags", ct.c_uint32),
                ("min_set", ct.c_size_t), ("max_set", ct.c_size_t), ("active", ct.c_uint32),
                ("affinity", ct.c_size_t), ("priority", ct.c_uint32), ("scheduling", ct.c_uint32)]


class _Limits(ct.Structure):
    _fields_ = [("basic", _BasicLimits), ("io_counters", ct.c_uint64 * 6),
                ("memory_limits_and_peaks", ct.c_size_t * 4)]


class _CpuRate(ct.Structure):
    _fields_ = [("flags", ct.c_uint32), ("rate", ct.c_uint32)]


class WindowsJob:
    """A private non-inheritable handle. No process discovery or PID reuse."""
    def __init__(self, cpu_limit: int = 0):
        self.kernel = ct.WinDLL("kernel32", winmode=0x800, use_last_error=True)
        self.kernel.CreateJobObjectW.restype = ct.c_void_p
        handle = self.kernel.CreateJobObjectW(None, None)
        if not handle:
            raise ct.WinError(ct.get_last_error())
        self.handle = ct.c_void_p(handle)
        try:
            limits = _Limits()
            limits.basic.flags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            self._set(_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, limits)
            if cpu_limit:
                # Windows accounts in hundredths of a percent across the entire job.
                rate = _CpuRate(_JOB_OBJECT_CPU_RATE_CONTROL_ENABLE | _JOB_OBJECT_CPU_RATE_CONTROL_HARD_CAP,
                                cpu_limit * 100)
                self._set(_JOB_OBJECT_CPU_RATE_CONTROL_INFORMATION, rate)
        except (AttributeError, OSError):
            self.close()
            raise

    def _set(self, info_class: int, value: ct.Structure) -> None:
        if not self.kernel.SetInformationJobObject(self.handle, info_class, ct.byref(value), ct.sizeof(value)):
            raise ct.WinError(ct.get_last_error())

    def assign(self, proc: subprocess.Popen) -> None:
        child = getattr(proc, "_handle", None)
        if not isinstance(child, int) or child <= 0:
            raise OSError("没有可用的子进程句柄。")
        if not self.kernel.AssignProcessToJobObject(self.handle, ct.c_void_p(child)):
            raise ct.WinError(ct.get_last_error())

    def close(self) -> None:
        if self.handle is not None:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


class ChildJob(WindowsJob):
    """Best-effort exit cleanup when no explicit CPU cap was requested."""
    def __init__(self, proc: subprocess.Popen):
        self.handle = None
        child = getattr(proc, "_handle", None)
        if os.name != "nt" or not isinstance(child, int) or child <= 0:
            return
        try:
            super().__init__()
            self.assign(proc)
        except (AttributeError, OSError):
            # Some parent jobs forbid nesting. Normal cancellation still works.
            self.close()
