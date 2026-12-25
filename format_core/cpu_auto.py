"""Choose CPU video threads and segments at execution time without changing the preview."""
from __future__ import annotations

import ctypes as ct
import math
import os
import threading
import time
from dataclasses import dataclass, replace

from .model import CoreError, MediaInfo, OutputSpec, Stream, TrackAction
from .video import _duration
from .winload import Load, LoadMeter

_MIB = 1024 ** 2
_SAMPLE_SECONDS = 0.10


def _affinity_limit() -> int | None:
    """Count an inherited Windows CPU subset, ignoring full or ambiguous masks."""
    if os.name != "nt":
        return None
    try:
        kernel = ct.WinDLL("kernel32", winmode=0x800)
        # One mask cannot describe multiple processor groups.
        if kernel.GetActiveProcessorGroupCount() != 1:
            return None
        current, system = ct.c_size_t(), ct.c_size_t()
        if not kernel.GetProcessAffinityMask(ct.c_void_p(-1), ct.byref(current), ct.byref(system)):
            return None
        if current.value and current.value != system.value and not current.value & ~system.value:
            return current.value.bit_count()
    except (AttributeError, OSError):
        pass
    return None


def process_budget() -> tuple[int, bool]:
    """Available logical CPUs and whether automatic encoder overlap is allowed."""
    cores = max(1, getattr(os, "process_cpu_count", os.cpu_count)() or 1)
    affinity = _affinity_limit()
    return (min(cores, affinity), False) if affinity else (cores, True)


class CpuSampler:
    """Start measuring before re-probing the source, not while the file waits in the queue."""

    def __init__(self) -> None:
        self.meter = LoadMeter(False)
        self.started = time.monotonic()

    def close(self) -> None:
        self.meter.close()

    def read(self, cancel: threading.Event | None) -> Load:
        remaining = max(0.0, _SAMPLE_SECONDS - (time.monotonic() - self.started))
        if cancel is None:
            time.sleep(remaining)
        elif cancel.wait(remaining):
            raise CoreError("CANCELLED", "任务已取消。")
        return self.meter.sample()


@dataclass(frozen=True)
class CpuChoice:
    threads: int  # total encoder budget per video track
    segments: int  # one means whole-file encoding
    load: int | None
    reason: str

    def apply(self, spec: OutputSpec) -> OutputSpec:
        return replace(spec, tracks=tuple(
            replace(t, video_cpu_auto=None, video_threads=self.threads,
                    video_segments=self.segments if self.segments > 1 else None)
            if t.video_cpu_auto else t for t in spec.tracks))

    def whole(self, reason: str) -> CpuChoice:
        return replace(self, segments=1, reason=reason)


def trial_budget(current: CpuChoice, capacity: int, cores: int, load: int,
                 *, hevc: bool) -> tuple[int, int] | None:
    """Change distribution within the admitted thread budget, never raise it."""
    threads, lanes = current.threads, current.segments
    if lanes < capacity and load < 70:
        lanes += 1
    elif lanes > 1:
        lanes -= 1
    elif threads >= cores + 2:
        # A saturated single encoder may spend time scheduling extra workers.
        threads = cores
    else:
        return None
    each = threads // lanes
    if each < (3 if hevc else 1):
        return None
    return each * lanes, lanes


# Empirical starting points, not a promise of speedup. Columns correspond to
# <= 360p, <= 720p, <= 1080p and larger output rasters, irrespective of rotation.
# Each part must have enough encoder threads and frames to justify another
# demuxer, decoder, rate-control context and an additional keyframe.
_PART_THREADS = {
    "libx264": (5, 12, 16, 24),
    "libx265": (4, 6, 7, 10),
    "libvpx-vp9": (3, 4, 5, 8),
    "libaom-av1": (4, 5, 6, 8),
}
_PART_SECONDS = {
    "libx264": (15, 12, 10, 8),
    "libx265": (7, 5, 5, 4),
    "libvpx-vp9": (4, 4, 3, 3),
    "libaom-av1": (5, 4, 4, 3),
}


def _tier(pixels: int) -> int:
    return sum(pixels > limit for limit in (640 * 360, 1280 * 720, 1920 * 1080))


def part_work(media: MediaInfo, source: Stream, action: TrackAction) -> int:
    """Number of useful work units for a split-compatible track."""
    pixels = (action.video_width or source.width) * (action.video_height or source.height)
    fps = source.avg_frame_rate or source.r_frame_rate
    seconds = _PART_SECONDS[action.encoder][_tier(pixels)]
    seconds *= {"fast": 1.5, "quality": 0.8}.get(action.video_preset, 1.0)
    return int(_duration(source, media) * min(1.5, fps / 30) / seconds)


def choose(media: MediaInfo, spec: OutputSpec, load: Load, cores: int | None = None, *,
           spare_lane: bool = False, allow_overlap: bool = True) -> CpuChoice:
    """Estimate budgets at startup or from one live sample of other CPU activity."""
    tracks = [t for t in spec.tracks if t.video_cpu_auto]
    if not tracks or any(t.encoder not in _PART_THREADS for t in tracks):
        raise CoreError("PLAN_BLOCKED", "智能分配仅支持 CPU 视频编码。")
    if not cores:
        cores, unrestricted = process_budget()
        allow_overlap = allow_overlap and unrestricted
    cores = max(1, min(64, cores))
    cpu = round(load.cpu) if load.cpu is not None and 0 <= load.cpu <= 100 else None
    if cpu is None or load.memory is None or load.free_bytes is None:
        return CpuChoice(max(1, min(8, cores // 2) // len(tracks)), 1, cpu, "负载信息不完整，保守分配并整片编码。")

    # Below 25% allow frame-parallel x264 and x265 to overlap work. Taper off
    # oversubscription before reducing the number of available logical CPUs.
    available = max(1, round(cores * min(1.0, (100 - cpu) / 75)))
    if load.memory >= 80 or load.free_bytes < 2048 * _MIB:
        return CpuChoice(max(1, min(available, 4) // len(tracks)), 1, cpu, "可用内存偏少，限制编码线程并整片处理。")
    if len(tracks) != 1:
        return CpuChoice(max(1, available // len(tracks)), 1, cpu, "多条视频轨共用线程预算，整片编码。")

    action = tracks[0]
    source = next(s for s in media.streams if s.index == action.index)
    duration = _duration(source, media)
    fps = source.avg_frame_rate or source.r_frame_rate
    width, height = action.video_width or source.width, action.video_height or source.height
    if not width or not height:
        return CpuChoice(min(available, 8), 1, cpu, "分辨率未知，整片编码。")
    pixels = width * height
    tier = _tier(pixels)
    encoder = action.encoder
    overlap = min(1.0, max(0.0, (45 - cpu) / 20))
    bonus = available // 2 if encoder == "libx264" else ((available + 5) // 6 if encoder == "libx265" else 0)
    budget = available if available < 3 or not allow_overlap else min(64, available + round(overlap * bonus))
    whole = CpuChoice(min(budget, (14, 24, 36, 64)[tier]), 1, cpu, "整片编码可充分利用当前线程。")
    if cpu >= 45:
        return whole.whole("CPU 较忙，减少线程并避免多个编码进程竞争。")
    if spec.cpu_whole_only or action.video_fps is not None:
        return whole.whole("当前封装工具或帧率设置需要整片编码。")
    if not duration or not fps or not 1 <= fps <= 240:
        return whole.whole("时长或帧率信息不完整，整片编码。")
    if source.r_frame_rate and not math.isclose(fps, source.r_frame_rate, rel_tol=0.001):
        return whole.whole("帧率不稳定，整片保留原时间轴。")

    # Slower codecs or presets amortize the cost of a split sooner. Charge
    # each part for both source decoding and output buffering when resizing.
    enough_work = part_work(media, source, action)
    if enough_work < 2:
        return whole.whole("片长较短，整片可省去分段和合并开销。")
    part_budget = budget if encoder == "libx264" else available
    by_threads = part_budget // _PART_THREADS[encoder][tier]
    input_pixels = (source.width or width) * (source.height or height)
    per_part = 256 * _MIB + 48 * input_pixels + 160 * pixels
    by_memory = (load.free_bytes - 1536 * _MIB) // per_part
    if load.memory >= 75 or by_memory < 2:
        return whole.whole("分段缓冲需要更多内存，采用整片编码。")
    # Long, wide frames often saturate a CPU with one worker. The live
    # controller may try two workers if it observes unused headroom.
    if spare_lane and enough_work >= 4 and available >= 8:
        by_threads = max(2, by_threads)
    parts = min(8, enough_work, by_threads, by_memory)
    if parts < 2:
        return whole
    # Identical budgets avoid incompatible HEVC parameter sets at joins.
    return CpuChoice((part_budget // parts) * parts, parts, cpu, "片长和分辨率适合分段，当前负载允许并行。")
