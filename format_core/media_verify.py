"""Temporal sanity checks and extra preconditions for replacing a source file."""
from __future__ import annotations

import math
from pathlib import Path
from typing import Callable

from .model import CoreError, MediaInfo, OutputSpec, Stream, TrackAction

_UNCERTAIN = "无法核实全部音视频轨道的时长，已保留原文件，成品另存。"
_DROPPED = "检测到非预期的丢帧，已保留原文件，请检查另存的成品。"
_DECODE_FAILED = "未能确认成品首尾均可正常解码，已保留原文件，请检查另存的成品。"


def _timed(stream: Stream) -> bool:
    return stream.kind in ("video", "audio") and not stream.attached_pic


def _seconds(value: float | None) -> float | None:
    return value if value and math.isfinite(value) and value > 0 else None


def _single_track(media: MediaInfo) -> bool:
    # A longer subtitle, another language or the full video can extend the
    # container beyond an extracted track. Cover art has no timeline.
    return sum(not s.attached_pic for s in media.streams) == 1


def _duration(stream: Stream, media: MediaInfo) -> float | None:
    return _seconds(stream.duration) or (_seconds(media.duration) if _single_track(media) else None)


def _tolerance(track: TrackAction, source: Stream, duration: float) -> float:
    # Allow for audio priming/padding, time-base rounding and the final frame
    # of a retimed stream. Do not scale tolerance without bound on long jobs.
    margin = max(0.5, min(2.0, duration * 0.02))
    if source.kind == "video":
        rate = track.video_fps or source.avg_frame_rate
        if rate and rate > 0:
            margin = max(margin, 2 / rate)
    return margin


def _check_duration(expected: float, actual: float, margin: float) -> None:
    if abs(actual - expected) > margin:
        raise CoreError("VERIFY_FAILED", f"成品时长异常，预计 {expected:.3f} 秒，实际 {actual:.3f} 秒，未发布成品。")


def _stable_rate(stream: Stream) -> bool:
    return bool(stream.avg_frame_rate and stream.r_frame_rate
                and math.isclose(stream.avg_frame_rate, stream.r_frame_rate, rel_tol=0.001))


def verify_timeline(media: MediaInfo, spec: OutputSpec, actual: MediaInfo) -> None:
    """Use existing probe data only. Never compare an excerpt with the whole source."""
    originals = {s.index: s for s in media.streams if _timed(s)}
    actions = [t for t in spec.tracks if t.index in originals]
    if not actions or any(t.encoder in ("gif", "apng") for t in actions):
        return
    # verify_output has already checked stream order, including QuickTime's
    # optional chapter data stream. Ignore those metadata tracks here.
    outputs = [s for s in actual.streams if _timed(s)]
    partial = False
    for action, stream in zip(actions, outputs, strict=True):
        source = originals[action.index]
        expected, produced = _duration(source, media), _duration(stream, actual)
        if expected and produced:
            _check_duration(expected, produced, _tolerance(action, source, expected))
        else:
            partial = True
        # Counts of audio packets are not sample counts. Never impose a CFR
        # count on VFR conversions, frame-rate changes or synthetic frames.
        if (source.kind == "video" and not action.video_fps and source.nb_frames and stream.nb_frames
                and _stable_rate(source) and _stable_rate(stream)
                and (not expected or abs(source.nb_frames - expected * source.avg_frame_rate) <= 2)
                and source.nb_frames - stream.nb_frames > max(2, source.avg_frame_rate * 0.5)):
            raise CoreError("VERIFY_FAILED", "成品视频帧数明显少于源视频，未发布成品。")
    # Matroska, for example, may report only a container duration. That
    # comparison is meaningful only for a complete set of timed tracks.
    if (partial and len(actions) == len(originals)
            and all(_timed(s) or s.attached_pic for s in media.streams)
            and _seconds(media.duration) and _seconds(actual.duration)):
        margin = max(_tolerance(t, originals[t.index], media.duration) for t in actions)
        _check_duration(media.duration, actual.duration, margin)


def replacement_notice(media: MediaInfo, spec: OutputSpec, actual: MediaInfo, path: Path,
                       dropped: bool, head: list[str], run: Callable) -> str | None:
    """Return a reason to keep the original, or None only after successful sampling."""
    if dropped:
        return _DROPPED
    originals = {s.index: s for s in media.streams if _timed(s)}
    actions = [t for t in spec.tracks if t.index in originals]
    outputs = [s for s in actual.streams if _timed(s)]
    if not originals or len(actions) != len(originals) or len(outputs) != len(actions):
        return _UNCERTAIN
    windows: dict[tuple[float, float], list[int]] = {}
    for action, stream in zip(actions, outputs):
        source = originals[action.index]
        expected, produced = _duration(source, media), _duration(stream, actual)
        if not expected or not produced:
            return _UNCERTAIN
        if abs(expected - produced) > min(_tolerance(action, source, expected), expected * 0.1):
            return _UNCERTAIN
        # The muxer may have renumbered streams. Validate every output A/V
        # track, grouping those with equal offsets to avoid redundant seeks.
        start = max(0.0, (stream.start_time or 0.0) - (actual.start_time or 0.0))
        if produced <= 2:
            windows.setdefault((start, 2.0), []).append(stream.index)
        else:
            for at in (start, start + produced - 1):
                windows.setdefault((at, 1.0), []).append(stream.index)
    try:
        for (at, length), indices in windows.items():
            # -xerror alone may accept a seek yielding no packets. Require
            # decoded output from each mapped stream, including at the tail.
            args = [*head, "-abort_on", "empty_output_stream", "-err_detect", "explode", "-threads:v", "2"]
            if at:
                args.extend(("-ss", f"{at:.6f}"))
            args.extend(("-protocol_whitelist", "file", "-i", str(path)))
            for index in indices:
                args.extend(("-map", f"0:{index}"))
            args.extend(("-t", f"{length:g}", "-f", "null", "-"))
            run(args)
    except CoreError as exc:
        if exc.code == "CANCELLED":
            raise
        return _DECODE_FAILED
    except OSError:
        return _DECODE_FAILED
    return None
