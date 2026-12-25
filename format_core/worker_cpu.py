"""Measure and bound the CPU share of one job's currently running FFmpeg children."""
from __future__ import annotations

import ctypes as ct
import os
import subprocess
import threading
from dataclasses import dataclass

from .winload import Load, LoadMeter


class _Counters(LoadMeter):
    """GetSystemTimes and GetProcessTimes both count 100 ns intervals."""

    def __init__(self) -> None:
        super().__init__(False)
        if self._kernel is not None:
            try:
                # GetSystemTimes covers only the calling group on larger systems.
                # A single bitmask cannot describe all allowed CPUs in that case.
                if self._kernel.GetActiveProcessorGroupCount() != 1:
                    self._kernel = None
            except (AttributeError, OSError):
                self._kernel = None

    def interval(self) -> tuple[Load, int | None]:
        before = self._previous
        load = self.sample()
        if before is None and self._previous is not None:
            # Startup sampling failed. Our first successful snapshot establishes
            # a new baseline for the system and must re-prime the children too.
            return load, None
        if before is None or self._previous is None or load.cpu is None:
            return load, 0
        return load, self._previous[0] - before[0]

    @staticmethod
    def _handle(proc: subprocess.Popen) -> ct.c_void_p:
        # Hold a reference to Popen until unregister(). The native handle stays
        # valid after wait(), unlike the PID, which the OS may reuse immediately.
        handle = getattr(proc, "_handle", None)
        if not handle or getattr(handle, "closed", False) or handle < 0 or proc.pid == os.getpid():
            raise OSError("No child process handle")
        return ct.c_void_p(handle)

    def ticks(self, proc: subprocess.Popen) -> int | None:
        start, exit_time, kernel, user = (ct.c_uint64() for _ in range(4))
        try:
            if self._kernel and self._kernel.GetProcessTimes(
                self._handle(proc), ct.byref(start), ct.byref(exit_time), ct.byref(kernel), ct.byref(user)
            ):
                return kernel.value + user.value
        except (OSError, AttributeError, TypeError):
            pass
        return None

    def mask(self, proc: subprocess.Popen | None) -> int | None:
        current, system = ct.c_size_t(), ct.c_size_t()
        try:
            handle = ct.c_void_p(-1) if proc is None else self._handle(proc)
            if self._kernel and self._kernel.GetProcessAffinityMask(handle, ct.byref(current), ct.byref(system)):
                return current.value or None
        except (OSError, AttributeError, TypeError):
            pass
        return None

    def assign(self, proc: subprocess.Popen, mask: int) -> bool:
        try:
            return bool(self._kernel and self._kernel.SetProcessAffinityMask(self._handle(proc), ct.c_size_t(mask)))
        except (OSError, AttributeError, TypeError):
            return False


@dataclass
class _Worker:
    ticks: int | None
    original: int | None
    current: int | None


class WorkerMeter:
    """One meter per CPU job. Only children passed to register() may be limited."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters = _Counters()
        self._parent = self._counters.mask(None)
        self._workers: dict[subprocess.Popen, _Worker] = {}
        self._limit: int | None = None
        self._finished: int | None = 0
        self._closed = False

    def register(self, proc: subprocess.Popen) -> None:
        with self._lock:
            if self._closed or proc in self._workers:
                return
            mask = self._counters.mask(proc)
            self._workers[proc] = _Worker(self._counters.ticks(proc), mask, mask)
            if self._limit is not None:
                self._apply()

    def _delta(self, proc: subprocess.Popen, worker: _Worker) -> int | None:
        before = worker.ticks
        worker.ticks = self._counters.ticks(proc)
        if before is None or worker.ticks is None or worker.ticks < before:
            return None
        return worker.ticks - before

    def unregister(self, proc: subprocess.Popen) -> None:
        with self._lock:
            worker = self._workers.pop(proc, None)
            if worker is None:
                return
            # A part can start and finish between two sampler ticks. Do not lose
            # its contribution or misclassify it as another application's work.
            delta = self._delta(proc, worker)
            if delta is None or self._finished is None:
                self._finished = None
            else:
                self._finished += delta
            self._restore(proc, worker)
            if self._limit is not None:
                self._apply()

    def sample(self) -> tuple[Load, float | None]:
        """Return system load and all registered children as % of the same CPU capacity."""
        with self._lock:
            if self._closed:
                return Load(), None
            load, total = self._counters.interval()
            if total is None:
                self._finished = 0
                for proc, worker in self._workers.items():
                    worker.ticks = self._counters.ticks(proc)
                return load, None
            if total <= 0 or load.cpu is None:
                return load, None
            ticks, self._finished = self._finished, 0
            for proc, worker in self._workers.items():
                delta = self._delta(proc, worker)
                ticks = None if ticks is None or delta is None else ticks + delta
            # Avoid negative external usage due to rounding or clock quantization.
            return load, None if ticks is None else min(load.cpu, ticks * 100.0 / total)

    def _restore(self, proc: subprocess.Popen, worker: _Worker) -> bool:
        if worker.original == worker.current or proc.returncode is not None:
            return True
        if worker.original and self._counters.assign(proc, worker.original):
            worker.current = worker.original
            return True
        return False

    def _apply(self) -> int | None:
        if not self._parent:
            return None
        active = [(proc, w) for proc, w in self._workers.items() if proc.returncode is None]
        if self._limit is None:
            restored = True
            allowed = 0
            for proc, worker in active:
                if not self._restore(proc, worker) or not worker.current:
                    restored = False
                else:
                    allowed |= worker.current
            return ((allowed or self._parent) & self._parent).bit_count() if restored else None

        mask = self._parent
        for _, worker in active:
            mask &= worker.original or 0
        if not mask:
            return None
        # Use the same allowed subset for every part; otherwise each process
        # could independently consume the entire requested number of CPUs.
        subset = 0
        while mask and subset.bit_count() < self._limit:
            subset |= mask & -mask
            mask &= mask - 1
        success = True
        for proc, worker in active:
            if subset != worker.current:
                if self._counters.assign(proc, subset):
                    worker.current = subset
                else:
                    success = False
        return subset.bit_count() if success else None

    def set_limit(self, n: int | None) -> int | None:
        """Limit concurrent logical CPUs across this job, or restore the inherited masks."""
        if n is not None and (type(n) is not int or n < 1):
            raise ValueError("CPU limit must be a positive integer or None")
        with self._lock:
            if self._closed:
                return None
            self._limit = n
            return self._apply()

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._limit = None
            self._apply()
            self._workers.clear()
            self._counters.close()
