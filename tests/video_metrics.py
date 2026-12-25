"""Windows counters for direct Popen children in a dedicated benchmark process.

    with VideoMetrics() as metrics:
        transcode()  # join workers and wait for all children before leaving
    result = metrics.report()

The hook spans all threads in this interpreter. No command line, media name,
stdin, stdout or stderr is retained. Windows logical I/O includes pipes and
cached transfers. Summed child CPU time can exceed elapsed time.
CPU percentages express each process or group's contribution over the same
wall-clock interval. Group peaks are maxima of individual working sets.
"""
from __future__ import annotations

import ctypes as ct
import os
import subprocess
from threading import Lock
from time import perf_counter
from unittest.mock import patch

from tests.bench_queue import _MemoryCounters


class _IO(ct.Structure):
    _fields_ = [(key, ct.c_uint64) for key in (
        "read_ops", "write_ops", "other_ops", "read_bytes", "write_bytes", "other_bytes")]


def _role(exe, args):
    tool = exe.removesuffix(".exe")
    if tool == "ffprobe":
        return "scan" if any(s.startswith("packet=") or s == "-show_packets" for s in args) else "probe"
    if tool != "ffmpeg":
        return "other"
    formats = [v for k, v in zip(args, args[1:]) if k == "-f"]
    if "concat" in formats:
        return "merge"
    if "-i" not in args or ("lavfi" in formats and ("framecrc" in formats or "null" in formats)):
        return "capability"
    # Skip input decoder options, e.g. hardware acceleration before -i.
    last_input = max(i for i, value in enumerate(args) if value == "-i")
    output = args[last_input + 2:]
    codecs = [v for k, v in zip(output, output[1:]) if k.split(":")[0] in ("-c", "-codec", "-vcodec", "-acodec")]
    return "copy" if codecs and all(c == "copy" for c in codecs) else "encode"


def _sample(kernel, handle, executable, role):
    import _winapi

    started, finished, system, user = (ct.c_uint64() for _ in range(4))
    io = _IO()
    memory = _MemoryCounters(ct.sizeof(_MemoryCounters))
    process = ct.c_void_p(handle)
    exited = _winapi.WaitForSingleObject(handle, 0) == _winapi.WAIT_OBJECT_0
    if not kernel.GetProcessTimes(process, ct.byref(started), ct.byref(finished),
                                  ct.byref(system), ct.byref(user)):
        raise ct.WinError(ct.get_last_error())
    if not kernel.GetProcessIoCounters(process, ct.byref(io)):
        raise ct.WinError(ct.get_last_error())
    # Windows retains the process high-water mark on the duplicated handle
    # after exit, unlike the current working set, which has been released.
    if not kernel.K32GetProcessMemoryInfo(process, ct.byref(memory), memory.size):
        raise ct.WinError(ct.get_last_error())
    return {"executable": executable, "role": role,
            "returncode": _winapi.GetExitCodeProcess(handle) if exited else None,
            "elapsed_ms": (finished.value - started.value) / 10000 if exited else None,
            "cpu_ms": (system.value + user.value) / 10000,
            "peak_working_set_bytes": memory.peak,
            "read_bytes": io.read_bytes, "write_bytes": io.write_bytes,
            "read_ops": io.read_ops, "write_ops": io.write_ops}


def cpu_percent(cpu_ms, elapsed_ms, logical_cpus):
    return round(100 * cpu_ms / (elapsed_ms * logical_cpus), 4)


def _total(rows, elapsed_ms, logical_cpus):
    values = {k: sum(row[k] for row in rows)
              for k in ("cpu_ms", "read_bytes", "write_bytes", "read_ops", "write_ops")}
    values["cpu_ms"] = round(values["cpu_ms"], 4)
    values["cpu_percent"] = cpu_percent(values["cpu_ms"], elapsed_ms, logical_cpus)
    values["peak_working_set_bytes"] = max((row["peak_working_set_bytes"] for row in rows), default=0)
    return {"count": len(rows), **values}


class VideoMetrics:
    """Keep only duplicate Windows process handles, even for short-lived probes."""

    _in_use = Lock()

    def __enter__(self):
        if os.name != "nt":
            raise OSError("VideoMetrics requires Windows")

        if not self._in_use.acquire(blocking=False):
            raise RuntimeError("VideoMetrics is already active")
        try:
            self._rows = None
            self._handles = []
            self._kernel = ct.WinDLL("kernel32", winmode=0x800, use_last_error=True)
            self._install_hook()
            self._start = perf_counter()
        except BaseException:
            self._in_use.release()
            raise
        return self

    def _install_hook(self):
        import _winapi

        lock = Lock()
        handles = self._handles
        current = _winapi.GetCurrentProcess()
        original = subprocess.Popen.__init__

        def launch(child, *args, **kwargs):
            original(child, *args, **kwargs)
            argv = child.args if isinstance(child.args, (list, tuple)) else ()
            exe = kwargs.get("executable") or (argv[0] if argv else "other")
            name = os.path.basename(os.fsdecode(exe)).lower()
            role = _role(name, [os.fsdecode(x) for x in argv[1:]])
            with lock:
                handle = _winapi.DuplicateHandle(current, int(child._handle), current, 0, False,
                                                 _winapi.DUPLICATE_SAME_ACCESS)
                handles.append((handle, name, role))

        self._hook = patch.object(subprocess.Popen, "__init__", launch)
        self._hook.start()

    def __exit__(self, *exc):
        import _winapi

        try:
            self._elapsed_ms = (perf_counter() - self._start) * 1000
            self._hook.stop()
            self._rows = [_sample(self._kernel, *entry) for entry in self._handles]
        finally:
            for handle, _, _ in self._handles:
                _winapi.CloseHandle(handle)
            self._handles.clear()
            self._in_use.release()

    def report(self, *, elapsed_ms=None, logical_cpus=None) -> dict:
        if getattr(self, "_rows", None) is None:
            raise RuntimeError("Exit the VideoMetrics context before calling report()")
        if elapsed_ms is None:
            elapsed_ms = self._elapsed_ms
        if logical_cpus is None:
            logical_cpus = os.cpu_count() or 1
        if elapsed_ms <= 0 or logical_cpus < 1:
            raise ValueError("Require a positive interval and logical CPU count")
        rows = [dict(row, cpu_percent=cpu_percent(row["cpu_ms"], elapsed_ms, logical_cpus))
                for row in self._rows]

        def grouped(key):
            return {value: _total([r for r in rows if r[key] == value], elapsed_ms, logical_cpus)
                    for value in sorted({r[key] for r in rows})}

        return {"processes": rows, "total": _total(rows, elapsed_ms, logical_cpus),
                "by_executable": grouped("executable"), "by_role": grouped("role")}
