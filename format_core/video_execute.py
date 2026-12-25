"""Per-output-stream FFmpeg video options and feedback for bounded size retries."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from .hardware import HARDWARE_ENCODERS, VIDEO_ENCODERS, hardware_args
from .model import CoreError, MediaInfo, OutputSpec, TrackAction
from .video import _budget, _BYTES_PER_KBIT, _MIN_KBPS


def _filters(t: TrackAction) -> list[str]:
    filters = []
    if t.video_fps:
        filters.append(f"fps={t.video_fps:g}:eof_action=pass")
    if t.video_width and t.video_height:
        w, h = t.video_width, t.video_height
        # Fit the *display* aspect ratio, including anamorphic inputs. Round
        # both dimensions to even pixels before padding the requested canvas.
        filters.extend((
            f"scale=w='max(2,trunc(min({w},{h}*dar)/2)*2)':"
            f"h='max(2,trunc(min({h},{w}/dar)/2)*2)':flags=lanczos",
            "setsar=1", f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:black",
        ))
    return filters


def _preset(t: TrackAction, n: int) -> list[str]:
    preset = t.video_preset
    if not preset and t.video_rate_mode is None:
        if t.encoder in ("libx264", "libx265"):
            return [f"-preset:{n}", "medium"]
        return [f"-cpu-used:{n}", "6"] if t.encoder == "libaom-av1" else []
    speed = ("fast", "balanced", "quality").index(preset or "balanced")
    if t.encoder in HARDWARE_ENCODERS["nvenc"].values():
        return [f"-preset:{n}", ("p2", "p4", "p6")[speed]]
    if t.encoder in HARDWARE_ENCODERS["amf"].values():
        return [f"-quality:{n}", ("speed", "balanced", "quality")[speed]]
    if t.encoder == "libaom-av1":
        return [f"-cpu-used:{n}", ("8", "6", "4")[speed]]
    if t.encoder == "libvpx-vp9":
        return [f"-cpu-used:{n}", ("5", "3", "1")[speed]]
    # Intel QSV, x264 and x265 support these common preset names.
    return [f"-preset:{n}", ("fast", "medium", "slow")[speed]]


def _quality(t: TrackAction, n: int) -> list[str]:
    defaults = {"libx265": 28, "libaom-av1": 32, "libvpx-vp9": 32}
    q = t.video_quality or (23 if t.video_rate_mode == "quality" else defaults.get(t.encoder, 23))
    hw = hardware_args(t.encoder, n, q)
    if hw:
        return hw
    args = [f"-crf:{n}", str(q)]
    if t.encoder in ("libaom-av1", "libvpx-vp9"):
        args.extend((f"-b:{n}", "0"))
    return args


def _bitrate(t: TrackAction, n: int) -> list[str]:
    rate = t.video_bitrate_kbps
    if not rate:
        raise CoreError("PLAN_BLOCKED", "视频码率未确定，无法执行所选码率模式。")
    cbr = t.video_rate_mode == "cbr"
    limit = rate if cbr else rate + max(1, rate // 2)
    # QSV, libvpx and libaom infer CBR from equal rates. Keep CQ/CRF off
    # for all bitrate-driven modes or it may take precedence over the budget.
    args = [f"-b:{n}", f"{rate}k", f"-maxrate:{n}", f"{limit}k", f"-bufsize:{n}", f"{2 * rate}k"]
    if cbr:
        args.extend((f"-minrate:{n}", f"{rate}k"))
        if t.encoder == "libx264":
            args.extend((f"-x264-params:{n}", "filler=1"))
    if t.encoder in HARDWARE_ENCODERS["nvenc"].values():
        args.extend((f"-rc:{n}", "cbr" if cbr else "vbr"))
    elif t.encoder in HARDWARE_ENCODERS["amf"].values():
        args.extend((f"-rc:{n}", "cbr" if cbr else "vbr_peak"))
    return args


def _cpu_args(t: TrackAction, n: int) -> list[str]:
    if t.encoder not in VIDEO_ENCODERS.values():
        return []
    # The segment executor replaces the stream budget with each worker's share.
    threads = t.video_threads if t.video_segments is None else None
    args = []
    if t.encoder == "libx265":
        params = ["strict-cbr=1"] if t.video_rate_mode == "cbr" else []
        if threads is not None:
            # FFmpeg's -threads controls only x265's frame threads. Give most of
            # the budget to the separate wavefront pool, leaving a few frames
            # in flight. Tiny budgets use only frame threads and no pool.
            frames = threads if threads <= 2 else min(6, 1 + threads // 6)
            params.append(f"pools={threads - frames or 'none'}")
            threads = frames
        if params:
            args.extend((f"-x265-params:{n}", ":".join(params)))
    if threads is not None:
        args.extend((f"-threads:{n}", str(threads)))
    return args


def video_args(t: TrackAction, n: int, *, filters: tuple[str, ...] | None = None) -> list[str]:
    args = _preset(t, n)
    if t.video_rate_mode in (None, "quality") or (t.video_rate_mode == "smart" and not t.video_bitrate_kbps):
        args.extend(_quality(t, n))
    else:
        args.extend(_bitrate(t, n))
    args.extend(_cpu_args(t, n))
    if filters is None:
        filters = tuple(_filters(t))
    if filters:
        args.extend((f"-filter:{n}", ",".join(filters)))
    return args


class SizeRetry(CoreError):
    """Unwind the current encoder before starting a bounded bitrate retry."""

    def __init__(self, spec: OutputSpec):
        super().__init__("SIZE_RETRY", "成品超过目标体积。")
        self.spec = spec


class SizeForecast:
    """Use a measured lower bound to stop, a forecast only to choose the next rate."""

    @classmethod
    def first_pass(cls, media: MediaInfo, spec: OutputSpec, frames: int | None):
        if not spec.video_target_bytes or spec.format not in ("mp4", "mov"):
            return None
        videos = [t for t in spec.tracks if t.kind == "video" and t.encoder]
        if len(videos) != 1 or videos[0].video_rate_mode not in ("smart", "size"):
            return None
        video = videos[0]
        if not video.video_bitrate_kbps or video.video_bitrate_kbps <= _MIN_KBPS:
            return None
        budget = _budget(media, spec)
        if not budget:
            return None
        spans, other = budget
        return cls(spec, video, spans[video.index], other, frames)

    def __init__(self, spec, video, duration, other, frames):
        self.spec, self.video, self.frames = spec, video, frames
        self.nominal = video.video_bitrate_kbps * duration * _BYTES_PER_KBIT
        self.other = other
        self.payload = 0

    def measure_part(self, end: int, size: int, chunks: tuple) -> None:
        # The append path copies the entire verified AAC track. Account for
        # it once, even when the first video segments came from a checkpoint.
        if not self.payload:
            self.other = sum(length for _, length, _ in chunks)
        self.payload += size
        if self.payload + self.other > self.spec.video_target_bytes:
            self._retry(end / self.frames, self.payload)

    def measure_file(self, path: Path, fraction: float, reported: int) -> None:
        # Only a whole-file muxer writes this path. Progress on its own can
        # be stale or buffered and must never be used to abort an encode.
        if reported <= self.spec.video_target_bytes or not 0.25 <= fraction < 0.98:
            return
        try:
            written = min(reported, path.stat().st_size)
        except OSError:
            return
        if written > self.spec.video_target_bytes:
            self._retry(fraction, written - self.other * fraction)

    def _retry(self, fraction, payload):
        if not 0.25 <= fraction < 0.98 or self.other >= self.spec.video_target_bytes:
            return
        # A difficult opening scene need not repeat. Cap the forecast for
        # the unobserved tail at the nominal rate. The final verified output
        # still drives the normal feedback loop if another retry is needed.
        projected = payload + min(self.nominal, payload / fraction) * (1 - fraction)
        ratio = (self.spec.video_target_bytes - self.other) / projected
        rate = max(_MIN_KBPS, int(self.video.video_bitrate_kbps * ratio * 0.94))
        if rate < self.video.video_bitrate_kbps:
            tracks = tuple(replace(t, video_bitrate_kbps=rate) if t is self.video else t
                           for t in self.spec.tracks)
            raise SizeRetry(replace(self.spec, tracks=tracks))


def smaller_output(spec: OutputSpec, actual: MediaInfo, size: int) -> OutputSpec | None:
    """Adjust only encoded video; keep copied tracks, dimensions, duration and audio intact."""
    target = spec.video_target_bytes
    if not target or size <= target:
        return None
    video = [s for s in actual.streams if s.kind == "video" and not s.attached_pic]
    if not video:
        return None
    if all(s.bit_rate and (s.duration or actual.duration) for s in video):
        video_bytes = sum(s.bit_rate * (s.duration or actual.duration) / 8 for s in video)
        fixed = max(0, size - video_bytes)
    else:
        # Matroska often omits video bitrate. At least reserve known audio.
        fixed = sum((s.bit_rate or 0) * (s.duration or actual.duration or 0) / 8
                    for s in actual.streams if s.kind != "video" or s.attached_pic)
    if fixed >= target:
        return None
    ratio = (target - fixed) / (size - fixed) * 0.94
    tracks = []
    videos = iter(video)
    for t in spec.tracks:
        if t.video_rate_mode in ("smart", "size"):
            # The source can have no duration or rate. A first constant-quality
            # pass can still give us usable bitrate information for smart mode.
            measured = next(videos, None)
            rate = t.video_bitrate_kbps
            if rate is None and measured and measured.bit_rate:
                rate = min(1_000_000, measured.bit_rate / 1000)
            if rate:
                reduced = max(10, int(rate * ratio))
                if reduced < rate:
                    t = replace(t, video_bitrate_kbps=reduced)
        tracks.append(t)
    if tuple(tracks) == spec.tracks:
        return None
    return replace(spec, tracks=tuple(tracks))
