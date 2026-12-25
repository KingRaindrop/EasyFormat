"""Bounded, load-aware admission for a single desktop batch."""
from __future__ import annotations

import os
import threading
import time
from collections import deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from itertools import repeat
from pathlib import Path
from typing import Callable, Iterator, Sequence, TypeVar

from .doc_core import is_doc_path
from .hardware import resolve_video_encoder
from .image_core import is_image_path
from .model import Capabilities, Request
from .planner import VIDEO_DEFAULT_CODEC
from .winload import Load, LoadMeter

DEFAULT_PARALLEL = 4
MAX_PARALLEL = 8
GPU_THRESHOLD = 80
MAX_GPU_PARALLEL = 2
_INTERVAL = 0.5
_LIGHT_START_INTERVAL = 0.1
_GIB = 1024 ** 3
_T = TypeVar("_T")


@dataclass(frozen=True)
class Workload:
    stem: str
    kind: str


def workload(path: str, request: Request, caps: Capabilities) -> Workload:
    """Estimate resources only. The worker still re-probes and checks the plan."""
    source = Path(path)
    target = request.target.strip().lower()
    if (request.video_cpu_auto or request.video_segments is not None
            or is_doc_path(source) or target in ("apng", "gif")):
        # Both manual and adaptive encodes can launch multiple FFmpeg processes.
        kind = "exclusive"
    elif is_image_path(source):
        kind = "image"
    elif request.mode == "transcode" and target in VIDEO_DEFAULT_CODEC:
        codec = request.video_codec or VIDEO_DEFAULT_CODEC[target]
        encoder = resolve_video_encoder(codec, request.video_acceleration, caps)
        kind = "gpu" if encoder in caps.hardware_encoders else "video"
    else:
        kind = "light"  # Audio transcode, stream copy or remux.
    return Workload(source.stem.casefold(), kind)


def _capacity(cores: int, max_parallel: int = DEFAULT_PARALLEL) -> int:
    return max(1, min(MAX_PARALLEL, max_parallel, cores // 2))


def _sampling_intervals(tasks: Sequence[Workload], cores: int,
                        max_parallel: int = DEFAULT_PARALLEL) -> Iterator[float]:
    """Allow short audio and copy batches to ramp before most files finish."""
    if all(task.kind == "light" for task in tasks):
        # One early reading per potential extra slot. Keep the usual interval
        # for long runs and for any batch needing a GPU, image or document.
        slots = min(len(tasks), _capacity(cores, max_parallel))
        yield from repeat(min(_LIGHT_START_INTERVAL, _INTERVAL), slots - 1)
    yield from repeat(_INTERVAL)


def _next_limit(load: Load, limit: int, cores: int, max_parallel: int = DEFAULT_PARALLEL) -> int:
    """Increase slowly, back off immediately, and always let one item progress."""
    if load.cpu is None or load.memory is None or load.free_bytes is None:
        return 1
    if load.cpu >= 85 or load.memory >= 88 or load.free_bytes < _GIB:
        return 1
    if load.cpu >= 70 or load.memory >= 78 or load.free_bytes < 2 * _GIB:
        return max(1, limit - 1)
    return min(_capacity(cores, max_parallel), limit + 1)


def _can_start(task: Workload, active: list[Workload], limit: int, load: Load, *,
               gpu_threshold: int = GPU_THRESHOLD, gpu_parallel: int = MAX_GPU_PARALLEL) -> bool:
    if not active:
        return True
    if len(active) >= limit or task.kind == "exclusive":
        return False
    if any(other.kind == "exclusive" or other.stem == task.stem for other in active):
        return False
    if task.kind != "light":
        # Limit simultaneous encoder sessions, including auto plans which may
        # select software for unusual source dimensions at the final re-probe.
        if sum(other.kind != "light" for other in active) >= 2:
            return False
        has_image = task.kind == "image" or any(other.kind == "image" for other in active)
        if has_image and (load.free_bytes or 0) < 4 * _GIB:
            return False
        if task.kind == "gpu":
            if sum(other.kind == "gpu" for other in active) >= gpu_parallel:
                return False
            if load.gpu_encode is None or load.gpu_encode >= gpu_threshold:
                return False
    return True


def run_batch(items: Sequence[_T], run: Callable[[_T], None], classify: Callable[[_T], Workload],
              cancel: threading.Event, *, max_parallel: int = DEFAULT_PARALLEL,
              gpu_threshold: int = GPU_THRESHOLD, gpu_parallel: int = MAX_GPU_PARALLEL) -> None:
    """Dispatch in queue order. Running workers keep their slots until they finish.

    The caller reports any undispatched items after cancellation. Exiting the
    pool joins every started worker before it can publish a terminal job event.
    """
    if not items or cancel.is_set():
        return
    cores = getattr(os, "process_cpu_count", os.cpu_count)() or 1
    slots = min(len(items), _capacity(cores, max_parallel))
    if slots == 1:
        for item in items:
            if cancel.is_set():
                break
            run(item)
        return
    tasks = [classify(item) for item in items]
    pending = deque(zip(items, tasks))
    needs_gpu = any(task.kind == "gpu" for task in tasks)
    intervals = _sampling_intervals(tasks, cores, slots)
    limit, load = 1, Load()
    with ThreadPoolExecutor(max_workers=slots, thread_name_prefix="format-item") as pool:
        # Start the first item while Windows initializes performance counters.
        item, task = pending.popleft()
        active = {pool.submit(run, item): task}
        meter = LoadMeter(needs_gpu)
        try:
            sample_at = time.monotonic() + next(intervals)
            while pending and not cancel.is_set():
                if time.monotonic() >= sample_at:
                    load = meter.sample()
                    if cancel.is_set():
                        break
                    limit = _next_limit(load, limit, cores, slots)
                    sample_at = time.monotonic() + next(intervals)
                item, task = pending[0]
                if _can_start(task, list(active.values()), limit, load,
                              gpu_threshold=gpu_threshold, gpu_parallel=gpu_parallel):
                    pending.popleft()
                    active[pool.submit(run, item)] = task
                    continue
                done, _ = wait(active, timeout=max(0, sample_at - time.monotonic()), return_when=FIRST_COMPLETED)
                for future in done:
                    del active[future]
                    future.result()
            for future in active:
                future.result()
        finally:
            meter.close()
