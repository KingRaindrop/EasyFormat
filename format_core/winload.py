"""Lightweight, per-batch Windows load sampling without external processes."""
from __future__ import annotations

import ctypes as ct
import math
import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Load:
    cpu: float | None = None
    memory: int | None = None
    free_bytes: int | None = None
    gpu_encode: float | None = None


class _MemoryStatus(ct.Structure):
    _fields_ = [
        ("length", ct.c_uint32), ("load", ct.c_uint32),
        ("total", ct.c_uint64), ("available", ct.c_uint64),
        ("remaining", ct.c_uint64 * 5),  # page file, virtual, extended virtual
    ]


class _CounterValue(ct.Structure):
    _fields_ = [("status", ct.c_uint32), ("value", ct.c_double)]


class _CounterItem(ct.Structure):
    _fields_ = [("name", ct.c_wchar_p), ("reading", _CounterValue)]


def _encode_load(records) -> float | None:
    # Windows reports one row per process per engine. Sum the processes on
    # each physical engine, then use the busiest encoder across adapters.
    engines: dict[str, float] = {}
    for record in records:
        name = (record.name or "").lower()
        if "_engtype_videoencode" not in name or record.reading.status not in (0, 1):
            continue
        engine = name.partition("_luid_")[2]
        value = record.reading.value
        if engine and math.isfinite(value) and value >= 0:
            engines[engine] = engines.get(engine, 0.0) + value
    return min(100.0, max(engines.values())) if engines else None


class LoadMeter:
    """Read CPU tick deltas, physical memory and, when needed, WDDM video engines."""

    def __init__(self, gpu: bool) -> None:
        self._kernel = self._pdh = None
        self._query = ct.c_void_p()
        self._counter = ct.c_void_p()
        self._previous: tuple[int, int] | None = None
        if os.name != "nt":
            return
        try:
            self._kernel = ct.WinDLL("kernel32", winmode=0x800)
            self._cpu()  # Prime the tick delta before the first admission decision.
            if gpu:
                self._pdh = ct.WinDLL("pdh", winmode=0x800)
                if self._pdh.PdhOpenQueryW(None, 0, ct.byref(self._query)):
                    return
                path = r"\GPU Engine(*)\Utilization Percentage"
                if self._pdh.PdhAddEnglishCounterW(self._query, path, 0, ct.byref(self._counter)):
                    self.close()
                else:
                    self._pdh.PdhCollectQueryData(self._query)
        except (AttributeError, OSError):
            self.close()

    def close(self) -> None:
        if self._pdh and self._query.value:
            self._pdh.PdhCloseQuery(self._query)
            self._query.value = None

    def _cpu(self) -> float | None:
        idle, kernel, user = ct.c_uint64(), ct.c_uint64(), ct.c_uint64()
        if not self._kernel.GetSystemTimes(ct.byref(idle), ct.byref(kernel), ct.byref(user)):
            return None
        previous = self._previous
        # GetSystemTimes includes idle ticks in kernel time.
        total = kernel.value + user.value
        self._previous = total, idle.value
        if previous and total > previous[0]:
            busy = 1 - (idle.value - previous[1]) / (total - previous[0])
            return min(100.0, max(0.0, busy * 100))
        return None

    def _gpu(self) -> float | None:
        if not self._query.value or self._pdh.PdhCollectQueryData(self._query):
            return None
        size, count = ct.c_uint32(), ct.c_uint32()
        read = self._pdh.PdhGetFormattedCounterArrayW
        fmt_double, more_data = 0x200, 0x800007D2
        status = read(self._counter, fmt_double, ct.byref(size), ct.byref(count), None)
        if status & 0xffffffff != more_data or not 0 < size.value <= 8 * 1024 * 1024:
            return None
        buffer = ct.create_string_buffer(size.value)
        if read(self._counter, fmt_double, ct.byref(size), ct.byref(count), buffer):
            return None
        if count.value > len(buffer) // ct.sizeof(_CounterItem):
            return None
        return _encode_load((_CounterItem * count.value).from_buffer(buffer))

    def sample(self) -> Load:
        if self._kernel is None:
            return Load()
        memory = _MemoryStatus()
        memory.length = ct.sizeof(memory)
        try:
            if not self._kernel.GlobalMemoryStatusEx(ct.byref(memory)):
                return Load()
            cpu = self._cpu()
        except (AttributeError, OSError):
            return Load()
        try:
            gpu = self._gpu()
        except (AttributeError, OSError, ValueError):
            gpu = None
        return Load(cpu, memory.load, memory.available, gpu)
