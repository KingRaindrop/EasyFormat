"""Pure video controls, per-stream rate budgets and approximate preview values."""
from __future__ import annotations

import math
from dataclasses import replace

from .model import VIDEO_REQUEST_FIELDS, Issue, MediaInfo, OutputSpec, Plan, Request, Stream, TrackAction

VIDEO_RATE_MODES = ("smart", "source", "vbr", "cbr", "size", "quality")
VIDEO_PRESETS = ("fast", "balanced", "quality")
_MIN_KBPS, _MAX_KBPS = 10, 1_000_000
_MAX_BYTES = 2**63 - 1
_HEADER = 1024
_PAYLOAD = 0.98  # leave room for packet headers, indices and timestamps
_BYTES_PER_KBIT = 125


def video_options_enabled(request: Request) -> bool:
    return any(getattr(request, name) is not None for name in VIDEO_REQUEST_FIELDS
               if name != "video_cpu_auto" or request.video_cpu_auto is not False)


def video_issues(request: Request, target: str) -> list[Issue]:
    if not video_options_enabled(request):
        return []
    if request.mode != "transcode" or target not in ("mp4", "mov", "mkv", "webm"):
        return [Issue("INVALID_OPTION", "视频参数仅用于 MP4、MOV、MKV 或 WebM 视频转码。")]
    errors = []
    mode = request.video_rate_mode
    if mode is not None and mode not in VIDEO_RATE_MODES:
        errors.append(Issue("INVALID_VIDEO_RATE_MODE", "请选择支持的视频码率模式。"))
    rate = request.video_bitrate_kbps
    if mode in ("cbr", "vbr"):
        if type(rate) is not int or not _MIN_KBPS <= rate <= _MAX_KBPS:
            errors.append(Issue("INVALID_VIDEO_BITRATE", "视频码率必须是 10 到 1000000 之间的整数，单位为 kbps。"))
    elif rate is not None:
        errors.append(Issue("INVALID_VIDEO_BITRATE", "仅自定义 VBR 和 CBR 模式接受视频码率。"))
    target_bytes = request.video_target_bytes
    if mode == "size":
        if type(target_bytes) is not int or not 1 <= target_bytes <= _MAX_BYTES:
            errors.append(Issue("INVALID_VIDEO_SIZE", "请填写有效的目标文件大小。"))
    elif target_bytes is not None:
        errors.append(Issue("INVALID_VIDEO_SIZE", "仅目标体积模式接受文件大小。"))
    quality = request.video_quality
    if quality is not None and (mode != "quality" or type(quality) is not int or not 1 <= quality <= 51):
        errors.append(Issue("INVALID_VIDEO_QUALITY", "仅恒定质量模式可设置质量值，请填写 1 到 51 之间的整数。"))
    if request.video_preset is not None and request.video_preset not in VIDEO_PRESETS:
        errors.append(Issue("INVALID_VIDEO_PRESET", "请选择支持的视频编码预设。"))
    dims = (request.video_width, request.video_height)
    if dims != (None, None) and not all(type(d) is int and 64 <= d <= 8192 and d % 2 == 0 for d in dims):
        errors.append(Issue("INVALID_VIDEO_DIMENSIONS", "请同时填写宽度和高度，均须为 64 到 8192 之间的偶数。"))
    fps = request.video_fps
    if fps is not None and (type(fps) not in (float, int) or not 1 <= fps <= 240):
        errors.append(Issue("INVALID_VIDEO_FPS", "视频帧率必须在 1 到 240 帧/秒之间。"))
    threads, segments = request.video_threads, request.video_segments
    auto = request.video_cpu_auto
    manual = threads is not None or segments is not None
    if auto is not None and type(auto) is not bool:
        errors.append(Issue("INVALID_VIDEO_CPU_AUTO", "智能分配线程和分段必须是布尔值。"))
    elif auto and manual:
        errors.append(Issue("INVALID_OPTION", "智能分配与手动线程或分段不能同时启用。"))
    if (manual or auto is True) and request.video_acceleration not in (None, "cpu"):
        errors.append(Issue("INVALID_OPTION", "线程和分段设置仅适用于 CPU 软件编码。"))
    if threads is not None and (type(threads) is not int or not 1 <= threads <= 64):
        errors.append(Issue("INVALID_VIDEO_THREADS", "CPU 编码线程数须为 1 到 64 之间的整数。"))
    if segments is not None:
        if type(segments) is not int or not 2 <= segments <= 8:
            errors.append(Issue("INVALID_VIDEO_SEGMENTS", "并行分段数须为 2 到 8 之间的整数。"))
        elif type(threads) is int and 1 <= threads < segments:
            errors.append(Issue("INVALID_VIDEO_THREADS", "CPU 编码线程数不能少于并行分段数，请增加线程或选择自动。"))
        if fps is not None:
            errors.append(Issue("INVALID_VIDEO_FPS", "分段并行需要保留源帧率，请恢复原始帧率或关闭分段。"))
    return errors


def _positive(value: float | int | None) -> float | int | None:
    # Reject malformed timestamps below nanosecond precision before using
    # them as divisors. This also excludes infinities and non-finite rates.
    return value if type(value) in (float, int) and 1e-9 <= value <= _MAX_BYTES else None


def _duration(stream: Stream, media: MediaInfo) -> float | None:
    if _positive(stream.duration):
        return stream.duration
    if stream.kind == "video" and _positive(stream.nb_frames) and _positive(stream.avg_frame_rate):
        return _positive(stream.nb_frames / stream.avg_frame_rate) or _positive(media.duration)
    return _positive(media.duration)


def _pixels(stream: Stream, duration: float | None, action: TrackAction | None = None) -> float | None:
    """Pixels encoded per second. Preserve unknown frame rates and dimensions."""
    width = (action and action.video_width) or _positive(stream.width)
    height = (action and action.video_height) or _positive(stream.height)
    fps = (action and action.video_fps) or _positive(stream.avg_frame_rate)
    if not fps and duration and _positive(stream.nb_frames):
        fps = _positive(stream.nb_frames / duration)
    fps = fps or _positive(stream.r_frame_rate)
    return width * height * fps if width and height and fps else None


def _source_bytes(media: MediaInfo) -> int | None:
    return _positive(media.stamp.size) if media.stamp else None


def _other_bytes(stream: Stream, duration: float, action: TrackAction | None = None) -> float:
    """Allow for every retained track. Missing source rates are common in MKV."""
    if stream.attached_pic or stream.kind == "attachment":
        return 64 * 1024
    if action and action.encoder:
        kbps = action.audio_bitrate_kbps or (128 if action.encoder == "libopus" else 192)
    elif _positive(stream.bit_rate):
        kbps = stream.bit_rate / 1000
    elif stream.kind != "audio":
        kbps = 4
    elif stream.codec.startswith("pcm_") or stream.codec in ("flac", "alac"):
        bits = _positive(stream.bits_per_sample) or 16
        kbps = (_positive(stream.sample_rate) or 48000) * (_positive(stream.channels) or 2) * bits / 1000
        if stream.codec in ("flac", "alac"):
            kbps *= 0.65
    else:
        kbps = {"mp3": 192, "ac3": 384, "eac3": 512, "dts": 768}.get(stream.codec, 128)
    return kbps * duration * _BYTES_PER_KBIT


def _source_rates(media: MediaInfo) -> dict[int, float]:
    """Use measured rates first. Infer missing rates from the entire input,
    including streams the user has excluded from this output.
    """
    videos = [s for s in media.streams if s.kind == "video" and not s.attached_pic]
    rates = {s.index: s.bit_rate / 1000 for s in videos if _positive(s.bit_rate)}
    if len(rates) == len(videos):
        return rates
    duration = _positive(media.duration) or max((_duration(s, media) or 0 for s in videos), default=0)
    size = _source_bytes(media)
    if size and duration:
        remaining = (size - _HEADER) * _PAYLOAD
    elif _positive(media.bit_rate):
        # With no timestamps, a one-second budget still gives a per-second rate.
        duration = duration or 1
        remaining = media.bit_rate * duration / 8 * _PAYLOAD
    else:
        return rates
    missing = {}
    for s in media.streams:
        span = _duration(s, media) or duration
        if s.index in rates:
            remaining -= rates[s.index] * span * _BYTES_PER_KBIT
        elif s.kind == "video" and not s.attached_pic:
            missing[s.index] = span
        else:
            remaining -= _other_bytes(s, span)
    if remaining > 0:
        rate = remaining / (sum(missing.values()) * _BYTES_PER_KBIT)
        if math.isfinite(rate):
            rates.update(dict.fromkeys(missing, rate))
    return rates


def _budget(media: MediaInfo, spec: OutputSpec) -> tuple[dict[int, float], float] | None:
    """Return encoded video durations and the remaining tracks' payload bytes."""
    streams = {s.index: s for s in media.streams}
    durations = {}
    for a in spec.tracks:
        if a.kind == "video" and a.encoder:
            span = _duration(streams[a.index], media)
            if not span:
                return None
            durations[a.index] = span
    if not durations:
        return None
    fallback = max(durations.values())
    other = sum(_other_bytes(streams[a.index], _duration(streams[a.index], media) or fallback, a)
                for a in spec.tracks if a.index not in durations)
    return durations, other


def _index_bytes(media: MediaInfo, spec: OutputSpec, fps: float | None = None) -> int:
    """Estimate MP4 sample tables from corroborated counts, without a packet scan."""
    if spec.format not in ("mp4", "mov"):
        return 0
    streams = {s.index: s for s in media.streams}
    size = 0
    for track in spec.tracks:
        stream = streams[track.index]
        count = _positive(stream.nb_frames)
        # A duration inferred from the very same frame count cannot serve
        # as independent evidence that the sample table size is plausible.
        duration = _positive(stream.duration) or _positive(media.duration)
        if not count or not duration:
            continue
        # stsz plus offsets, sample runs and composition time entries. AAC
        # priming can add one packet. Do not extrapolate retimed tracks.
        if track.kind == "video" and track.encoder and not fps and not track.video_fps:
            rate = _positive(stream.avg_frame_rate)
            if rate and rate <= 240 and abs(rate * duration - count) <= 2:
                size += 12 * count
        elif track.kind == "audio" and not track.encoder and stream.codec == "aac":
            rate = _positive(stream.sample_rate)
            if rate and abs(rate * duration / 1024 - count) <= 2:
                size += 8 * count
    return int(size)


def _allocate(target: int, budget: tuple[dict[int, float], float], source: dict[int, float],
              smart: bool, issues: list[Issue], index_bytes: int = 0) -> dict[int, int]:
    durations, other = budget
    available = ((target - _HEADER) * _PAYLOAD - other) / _BYTES_PER_KBIT
    # First reserve a usable minimum per stream. Split the remaining bits in
    # proportion to source rates and durations, equally by rate if incomplete.
    floor = sum(durations.values()) * _MIN_KBPS
    if available < floor and not smart:
        issues.append(Issue("VIDEO_SIZE_TOO_SMALL", "目标体积不足以容纳视频、所选音轨和封装开销，请增大体积或减少音轨。"))
        return {}
    extra = max(0, available - floor) * (0.95 if smart else 1)
    # Only reserve bytes exceeding the existing 2% allowance and, for
    # smart mode, its additional 5% margin. A forecast alone must neither
    # reject a job nor cut the discretionary video budget by more than 5%.
    if index_bytes:
        with_index = (target - _HEADER - index_bytes - other) / _BYTES_PER_KBIT - floor
        extra = max(extra * 0.95, min(extra, with_index))
    weights = source if all(i in source for i in durations) else dict.fromkeys(durations, 1)
    total = sum(weights[i] * span for i, span in durations.items())
    rates = {}
    for i in durations:
        rate = _MIN_KBPS + extra * weights[i] / total
        if rate > _MAX_KBPS and not smart:
            issues.append(Issue("VIDEO_SIZE_TOO_LARGE", "目标体积对应的视频码率过高，请降低目标体积。", i))
            continue
        rates[i] = int(min(rate, _MAX_KBPS))
    return rates


def _rate_cap(action: TrackAction, pixels: float) -> int:
    # High-rate intermediate files should not force delivery codecs to encode
    # at the source rate. Allow a margin for small frames and keyframes.
    bpp = {"h264": 0.14, "hevc": 0.10, "vp9": 0.10, "av1": 0.08}[action.output_codec]
    return max(128, int(pixels * bpp / 1000))


def configure_video(media: MediaInfo, request: Request, spec: OutputSpec, issues: list[Issue]) -> OutputSpec:
    """Attach validated options to encoded video only, preserving all copy actions."""
    if not video_options_enabled(request):
        return spec
    streams = {s.index: s for s in media.streams}
    if request.video_segments is not None:
        videos = [streams[a.index] for a in spec.tracks if a.kind == "video" and a.encoder]
        if len(videos) != 1:
            issues.append(Issue("INVALID_VIDEO_SEGMENTS", "分段并行要求仅选择一条视频轨道。"))
        elif not _duration(videos[0], media):
            issues.append(Issue("UNKNOWN_VIDEO_DURATION", "视频时长未知，无法分段，请关闭分段并行。"))
        elif _positive(videos[0].nb_frames) and videos[0].nb_frames < request.video_segments:
            issues.append(Issue("INVALID_VIDEO_SEGMENTS", "视频帧数少于分段数，请减少分段数或关闭分段。"))
        if issues:
            return spec
    mode = request.video_rate_mode
    target = _source_bytes(media) if mode == "smart" else request.video_target_bytes
    source = _source_rates(media) if mode in ("smart", "source", "size") else {}
    allocated = {}
    if target:
        budget = _budget(media, spec)
        if budget:
            allocated = _allocate(target, budget, source, mode == "smart", issues,
                                  _index_bytes(media, spec, request.video_fps))
        elif mode == "size":
            issues.append(Issue("UNKNOWN_VIDEO_DURATION", "源视频时长未知，无法按目标体积计算码率。"))
    tracks = []
    for a in spec.tracks:
        if a.kind == "video" and a.encoder:
            a = replace(a, video_rate_mode=mode, video_preset=request.video_preset,
                        video_width=request.video_width, video_height=request.video_height,
                        video_fps=request.video_fps, video_threads=request.video_threads,
                        video_segments=request.video_segments, video_cpu_auto=request.video_cpu_auto or None,
                        video_quality=(request.video_quality or 23) if mode == "quality" else None)
            rate = request.video_bitrate_kbps
            measured = source.get(a.index)
            if mode == "source":
                if measured is None or not _MIN_KBPS <= measured <= _MAX_KBPS:
                    issues.append(Issue("INVALID_SOURCE_BITRATE", "源视频码率未知或超出可用范围，请选择其他码率模式。", a.index))
                else:
                    rate = round(measured)
            elif mode == "size":
                rate = allocated.get(a.index)
            elif mode == "smart":
                limits = [n for n in (measured, allocated.get(a.index)) if n is not None]
                if limits:
                    s = streams[a.index]
                    pixels = _pixels(s, _duration(s, media), a)
                    cap = _rate_cap(a, pixels) if pixels else _MAX_KBPS
                    rate = max(_MIN_KBPS, int(min(*limits, cap, _MAX_KBPS)))
            a = replace(a, video_bitrate_kbps=rate)
        tracks.append(a)
    return replace(spec, tracks=tuple(tracks), video_target_bytes=target)


def _quality_rate(s: Stream, a: TrackAction, duration: float, source: float | None) -> int | None:
    """Preview only. Never feed this approximation to a quality-based encoder."""
    before, after = _pixels(s, duration), _pixels(s, duration, a)
    if not source or not before or not after:
        return None
    scale = min(8, max(0.1, (after / before) ** 0.75))
    quality = min(8, max(0.1, 2 ** ((23 - a.video_quality) / 6)))
    base = min(source * scale, _rate_cap(a, after))
    return round(min(_MAX_KBPS, max(_MIN_KBPS, base * quality)))


def _seconds(s: Stream, a: TrackAction, duration: float) -> float | None:
    pixels = _pixels(s, duration, a)
    if not pixels:
        return None
    # Approximate 1080p throughput. Live progress supersedes this estimate.
    hardware = a.encoder.endswith(("_nvenc", "_qsv", "_amf"))
    speeds = ({"h264": 220, "hevc": 170, "av1": 120, "vp9": 120} if hardware else
              {"h264": 60, "hevc": 24, "av1": 10, "vp9": 15})
    speed = speeds[a.output_codec] * {"fast": 1.6, "quality": 0.6}.get(a.video_preset, 1)
    return duration * pixels / (1920 * 1080 * speed)


def video_estimate(plan: Plan) -> dict | None:
    """Estimate an entire output without I/O. Missing inputs stay unknown."""
    if not plan.ready or plan.request.mode != "transcode" or not video_options_enabled(plan.request):
        return None
    spec, media = plan.outputs[0], plan.media
    if spec.format not in ("mp4", "mov", "mkv", "webm"):
        return None
    videos = [a for a in spec.tracks if a.kind == "video" and a.encoder]
    if not videos:
        return None
    streams = {s.index: s for s in media.streams}
    budget = _budget(media, spec)
    rates = {a.index: a.video_bitrate_kbps for a in videos}
    seconds = output = savings = None
    if budget:
        durations, other = budget
        if plan.request.video_rate_mode == "quality":
            source = _source_rates(media)
            rates = {a.index: _quality_rate(streams[a.index], a, durations[a.index], source.get(a.index))
                     for a in videos}
        times = [_seconds(streams[a.index], a, durations[a.index]) for a in videos]
        if all(t is not None for t in times):
            seconds = round(0.3 + sum(times), 1)
        if all(rates.values()):
            payload = other + sum(rates[i] * span * _BYTES_PER_KBIT for i, span in durations.items())
            output = math.ceil(max(payload / _PAYLOAD, payload + _index_bytes(media, spec))) + _HEADER
            if plan.request.video_rate_mode == "size" and spec.video_target_bytes:
                output = min(output, spec.video_target_bytes)
            original = _source_bytes(media)
            if original is None and _positive(media.bit_rate) and _positive(media.duration):
                # The built-in preview has simulated stream facts but no on-disk source.
                original = media.bit_rate * media.duration / 8
            if original:
                savings = round(100 * (1 - output / original), 1)
    return {"output_bytes": output, "savings_percent": savings, "seconds": seconds,
            "video_kbps": sum(rates.values()) if all(rates.values()) else None}
