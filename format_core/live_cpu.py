"""Live, per-output resource control for CPU video encoding.

Only the job thread makes decisions. Workers register their own child handles
with the meter, and the scheduler chooses a fresh budget for each unstarted part.
"""
from __future__ import annotations

import math
import os
import time
from collections import deque
from dataclasses import asdict, replace
from statistics import median

from .cpu_auto import CpuChoice, choose, part_work, process_budget, trial_budget
from .model import MediaInfo, OutputSpec
from .winload import Load
from .worker_cpu import WorkerMeter

_INTERVAL = 0.5
_MAX_PARTS = 1024
_MIN_SPEEDUP = 1.05
_SAMPLE_SECONDS = 4.0


class LiveCpu:
    def __init__(self, media: MediaInfo, spec: OutputSpec, load: Load, *, cpu_limit: int = 0):
        self.media = media
        self.spec = spec
        self.cores, self._allow_overlap = process_budget()
        if cpu_limit:
            # The job enforces the exact aggregate rate. Size the encoder and
            # its pending parts to fit that budget, even on an idle machine.
            budget = math.ceil((os.cpu_count() or self.cores) * cpu_limit / 100)
            self.cores = max(1, min(self.cores, budget))
        self.choice = self._choose(load)
        self.load = self.other = self.choice.load
        self.capacity, self.units = self._geometry(load)
        self.hevc = any(t.video_cpu_auto and t.encoder == "libx265" for t in spec.tracks)
        if self.units > 1 and self.choice.segments == 1:
            self.choice = replace(self.choice, threads=max(3 if self.hevc else 1, self.choice.threads),
                                  reason="先串行处理各段，资源允许时可增加并行度。")
        self.active = 0
        self.parts = self.units
        self.pending = self.units > 1
        self.adjustments = 0
        self.limit: int | None = None
        self._direction = self._streak = 0
        # A rate trial requires enough unstarted ranges for both configurations.
        # The configured Job Object cap and manual budgets always take priority.
        self._capped = bool(cpu_limit)
        self._tune = not self._capped and self.units >= 8 and self.capacity > 1
        self._room = 0
        self._reference: tuple[CpuChoice, float] | None = None
        self._settled = False
        self._coalesce = False
        self._period: tuple[float, int] | None = None
        self._completed = 0
        self._rates: list[float] = []
        self._fps: float | None = None
        self._trials = self._rollbacks = 0
        self.meter = WorkerMeter()
        self._window: deque[int] = deque(maxlen=3)
        self._adjust_after = 0.0
        self._next = time.monotonic() + _INTERVAL
        if self.other is not None and self.other >= 45:
            self.limit = self.meter.set_limit(max(1, math.floor(self.cores * (95 - self.other) / 100)))

    def _choose(self, load: Load, *, spare_lane: bool = False) -> CpuChoice:
        return choose(self.media, self.spec, load, self.cores, spare_lane=spare_lane,
                      allow_overlap=self._allow_overlap)

    def _geometry(self, load: Load) -> tuple[int, int]:
        # Even if other applications are busy at launch, leave an eligible long
        # file divisible so it can expand later. All compatibility checks in
        # choose (including memory, custom FPS and multiple tracks) still apply.
        if self.choice.load is None:
            return 1, 1
        idle = replace(load, cpu=0.0)
        peak = self._choose(idle, spare_lane=True).segments
        if peak == 1:
            return 1, 1
        track = next(t for t in self.spec.tracks if t.video_cpu_auto)
        source = next(s for s in self.media.streams if s.index == track.index)
        work = part_work(self.media, source, track)
        if self.choice.segments == 1 and work < 3:
            return 1, 1
        units = min(_MAX_PARTS, max(peak, work))
        return peak, units

    def close(self) -> None:
        self.meter.close()

    def whole(self, reason: str) -> None:
        """Disable splitting permanently for this output after a compatibility failure."""
        self.capacity = self.units = self.parts = 1
        self.pending = False
        self.active = 0
        self._tune = False
        self._reset_trial()
        self._fps = None
        self.choice = self.choice.whole(reason)

    def snapshot(self) -> dict:
        return {**asdict(self.choice), "load": self.load, "other_load": self.other,
                "parts": self.parts, "active_segments": self.active,
                "core_limit": self.limit, "adjustments": self.adjustments,
                "measured_fps": self._fps, "fps_trials": self._trials,
                "fps_rollbacks": self._rollbacks, "fps_trial_active": self._reference is not None}

    def begin(self) -> None:
        # Do not count the earlier timestamp scan or verification of a size retry.
        self.meter.sample()
        self._window.clear()
        self.pending = self.units > 1
        self._next = time.monotonic() + _INTERVAL
        self._direction = self._streak = 0
        self.active = 0
        self._reset_trial()
        self._fps = None

    def _reset_window(self) -> None:
        self._period = None
        self._completed = self._room = 0
        self._rates.clear()

    def _reset_trial(self) -> None:
        self._reset_window()
        self._reference = None
        self._settled = self._coalesce = False

    def _finish_trial(self, improved: bool) -> None:
        previous, _ = self._reference
        if improved:
            self.choice = replace(self.choice, reason="已保留实测更快的线程和分段配置。")
        else:
            self.choice = replace(previous, reason="新配置未能稳定提速，已回到原配置。")
            self._coalesce = False
            self._rollbacks += 1
            self.adjustments += 1
        self._reference = None
        self._settled = True

    def observe(self, frames: int, workers: tuple[int, ...], remaining: int, *, completed: bool) -> None:
        """Compare aggregate fresh frames over stable intervals and whole parts.

        A new choice takes effect only as existing workers finish. Ignore the
        overlap between old and new configurations and the underfilled tail.
        """
        if completed and not remaining and len(workers) == 1 and self._reference is not None:
            # A short tail or interrupted sampling gave us too little evidence.
            self._finish_trial(False)
            return
        current = self.choice
        lanes = current.segments
        if (len(workers) != lanes or any(t != current.threads // lanes for t in workers)):
            self._period = None
            self._completed = 0
            return
        now = time.monotonic()
        if self._period is None:
            self._period = now, frames
            return
        if completed:
            self._completed += 1
        start, first = self._period
        elapsed = now - start
        # A single 4K part can take tens of seconds. Use progress within
        # long parts too, while averaging across all occupied workers.
        if frames <= first or elapsed < 1:
            return
        if self._completed < lanes and elapsed < _SAMPLE_SECONDS:
            return
        self._period = now, frames
        self._completed = 0
        rate = (frames - first) / elapsed
        self._fps = round(rate, 2)
        if (not self._room or self._settled or self.limit is not None or not remaining
                or (self._trials >= 2 and self._reference is None)
                or self._streak or now < self._adjust_after):
            return
        self._rates.append(rate)
        if len(self._rates) < 2:
            return
        # Demand a gain in both windows. Scene cuts or startup jitter alone
        # must not lock in a more expensive configuration.
        if self._reference is None:
            candidate = trial_budget(current, self._room, self.cores, self.load, hevc=self.hevc)
            if candidate is None:
                self._rates.clear()
                return
            threads, target = candidate
            if remaining < 2 * target * (2 if lanes == 1 or target == 1 else 1):
                self._rates.clear()
                return
            self._coalesce = lanes == 1
            self._reference = current, median(self._rates)
            self._trials += 1
            self.choice = CpuChoice(threads, target, self.load, "正在比较不同线程和分段配置的实际编码速度。")
            self.adjustments += 1
        else:
            self._finish_trial(min(self._rates) >= self._reference[1] * _MIN_SPEEDUP)
        self._period = None
        self._rates.clear()

    def group_size(self, remaining: int) -> int:
        # Coalesce pending units under pressure. Already submitted frame ranges
        # are immutable, and the first unit stays small for a quick handoff.
        if (self.choice.segments == 1 or self._coalesce) and remaining < self.units and remaining >= 2:
            return 2
        return 1

    def next_threads(self, allocated: int) -> int:
        """Zero means wait until a running part gives back enough threads."""
        budget, lanes = self.choice.threads, self.choice.segments
        # x265 uses a different PPS without wavefront coding. Always keep its
        # worker pool enabled across the join, even with only one core available.
        minimum = 3 if self.hevc else 1
        free = budget - allocated
        if allocated and free < minimum:
            return 0
        return max(minimum, min(free, budget // lanes))

    def _target(self, load: Load, other: int) -> tuple[int, int, int | None]:
        pressure = load.memory >= 80 or load.free_bytes < 2048 * 1024**2
        limit = None
        if other >= 35 or (self.limit is not None and other >= 25):
            limit = max(1, math.floor(self.cores * (95 - other) / 100))
        if pressure:
            limit = min(4, limit or self.cores)
        if self.units == 1 or not self.pending:
            # FFmpeg cannot change an opened encoder's thread option. A live
            # core limit still leaves room for other applications immediately.
            return self.choice.threads, self.choice.segments, limit
        if self._tune:
            # Resource policy remains the hard ceiling for any FPS decision.
            # Wait for a baseline before adding a speculative second worker.
            if (not pressure and other < 25 and self.other < 25 and limit is None
                    and self.limit is None):
                safe = self._choose(replace(load, cpu=other), spare_lane=True)
                if safe.segments >= self.choice.segments and safe.threads >= self.choice.threads - 1:
                    self._room = min(self.capacity, safe.segments)
                    if self._reference is not None or self._settled:
                        return self.choice.threads, self.choice.segments, None
                else:
                    self._room = 0
            else:
                # A brief spike blocks admission immediately. Discard the
                # baseline if sustained load actually changes our budget.
                self._room = 0
                if pressure or limit is not None:
                    self._reset_window()
        spare = (not self._tune and not self._capped and other < 25
                 and (self.choice.segments > 1 or self.load < 65))
        target = self._choose(replace(load, cpu=other), spare_lane=spare)
        lanes = min(self.capacity, target.segments)
        if self.choice.segments == 1 and other >= 35:
            lanes = 1
        threads = max(3 * lanes if self.hevc else lanes, target.threads)
        return threads, lanes, limit

    def poll(self) -> bool:
        """Return True for a fresh sample, even if no FFmpeg progress arrived."""
        now = time.monotonic()
        if now < self._next:
            return False
        self._next = now + _INTERVAL
        load, own = self.meter.sample()
        self.load = round(load.cpu) if load.cpu is not None else None
        self.other = None
        if self.load is None or own is None or load.memory is None or load.free_bytes is None:
            # Drop uncertain timings. A missing counter alone must not change
            # the current worker budget or undo an already settled choice.
            self._reset_window()
            self._direction = self._streak = 0
            return True
        self.other = round(max(0.0, load.cpu - own))
        self._window.append(self.other)
        # Keep the displayed measurement live. Only filter the control signal.
        urgent = self.other >= 70 or load.memory >= 88 or load.free_bytes < 1024**3
        filtered = self.other if urgent else round(median(self._window))
        threads, lanes, limit = self._target(load, filtered)
        previous = self.choice
        # Ignore trivial one-thread jitter while allowing recovery to an
        # unrestricted mask. Yield faster than we expand.
        if lanes == previous.segments and abs(threads - previous.threads) <= 1:
            threads = previous.threads
        if limit and self.limit and abs(limit - self.limit) <= 1 and limit > 1:
            limit = self.limit
        if (threads, lanes, limit) == (previous.threads, previous.segments, self.limit):
            self._direction = self._streak = 0
            return True
        down = (lanes < previous.segments or (limit or self.cores) < (self.limit or self.cores)
                or (lanes == previous.segments and threads < previous.threads))
        direction = -1 if down else 1
        self._streak = self._streak + 1 if self._direction == direction else 1
        self._direction = direction
        emergency = urgent and down and (self.limit is None or (limit is not None and limit < self.limit - 1))
        if not emergency and (self._streak < (2 if down else 3) or now < self._adjust_after):
            return True
        self._direction = self._streak = 0
        old_limit = self.limit
        if self.limit != limit:
            actual = self.meter.set_limit(limit)
            self.limit = actual if limit is not None else None
        if (threads, lanes, self.limit) == (previous.threads, previous.segments, old_limit):
            return True
        self._adjust_after = now + 2.0
        self._reset_trial()
        self.adjustments += 1
        reason = ("其他任务或内存占用上升，已收紧资源预算。" if down else "资源恢复，已提高可用并行度。")
        self.choice = CpuChoice(threads, lanes, self.load, reason)
        return True
