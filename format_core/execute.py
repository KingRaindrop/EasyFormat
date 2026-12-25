"""Execute a reviewed plan. Decode/filter retries never change the selected encoder."""
from __future__ import annotations

import logging
import math
import os
import queue
import re
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from contextlib import ExitStack, closing, nullcontext
from dataclasses import replace
from functools import partial
from pathlib import Path

from . import segments
from .checkpoints import Checkpoints
from .child_job import ChildJob
from .cpu_auto import CpuSampler
from .live_cpu import LiveCpu
from .media_verify import replacement_notice, verify_timeline
from .worker_cpu import WorkerMeter
from .winload import Load
from .gpu_pipeline import GpuPipeline, select_pipeline
from .hardware import HARDWARE_ENCODERS, device_args
from .model import CoreError, Event, MediaInfo, OutputSpec, Plan, SourceStamp, Tools
from .output import SourceReplacement, note_publication
from .planner import FORMAT_ALIASES
from .probe import probe
from .resource_job import ResourceJob
from .video_execute import SizeForecast, SizeRetry, smaller_output, video_args

Listener = Callable[[Event], None]
_WINDOWS_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_LOG_LIMIT = 16384
_H264_DECODE_THREADS = 8


def _ffmpeg_head(tools: Tools) -> list[str]:
    return [tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-xerror", "-nostdin", "-nostats",
            "-n", "-progress", "pipe:1"]


def build_argv(tools: Tools, media: MediaInfo, spec: OutputSpec, destination: Path, *,
               gpu: GpuPipeline | None = None) -> list[str]:
    """One whole-file command. Multi-process segmented plans are executed by run_plan."""
    if any(t.video_cpu_auto for t in spec.tracks):
        raise CoreError("CPU_AUTO_PLAN", "智能分配需要实时采样，请使用 run_plan 执行完整计划。")
    if any(t.video_segments for t in spec.tracks):
        raise CoreError("SEGMENTED_PLAN", "分段转码需要多个进程，请使用 run_plan 执行完整计划。")
    args = [*_ffmpeg_head(tools), *device_args(t.encoder for t in spec.tracks)]
    by_index = {s.index: s for s in media.streams}
    gpu = gpu or select_pipeline(media, spec)
    if gpu and not gpu.reason:
        args.extend(gpu.input_args())
    # H.264 frame threading keeps additional full-resolution pictures in RAM.
    # Limit only the input decoder feeding NVENC, never the encoder or filters.
    elif (getattr(os, "process_cpu_count", os.cpu_count)() or 1) > _H264_DECODE_THREADS:
        for t in spec.tracks:
            source = by_index[t.index]
            if (t.encoder in HARDWARE_ENCODERS["nvenc"].values() and source.codec == "h264"
                    and (source.width or 0) * (source.height or 0) >= 1920 * 1080):
                args.extend((f"-threads:{t.index}", str(_H264_DECODE_THREADS)))
    args.extend(("-protocol_whitelist", "file", "-i", str(media.source)))
    return _output_args(args, media, spec, destination, gpu=gpu)


def _output_args(args: list[str], media: MediaInfo, spec: OutputSpec, destination: Path,
                 joined: int | None = None, *, gpu: GpuPipeline | None = None) -> list[str]:
    by_index = {s.index: s for s in media.streams}
    for n, t in enumerate(spec.tracks):
        args.extend(("-map", "1:0" if n == joined else f"0:{t.index}"))
    for n, t in enumerate(spec.tracks):
        args.extend((f"-c:{n}", "copy" if n == joined else t.encoder or "copy"))
        if t.kind == "video" and t.encoder and t.encoder not in ("gif", "apng"):
            if n != joined:
                if gpu and not gpu.reason and t.index == gpu.source.index:
                    # Reject a silent software decode if a driver cannot supply
                    # the requested hardware frames. Audio remains independent.
                    args.extend((f"-pix_fmt:{n}", gpu.surface))
                    args.extend(video_args(t, n, filters=gpu.filters))
                else:
                    args.extend(video_args(t, n))
            if t.output_codec == "hevc" and spec.format in ("mp4", "mov"):
                args.extend((f"-tag:{n}", "hvc1"))
        elif t.kind == "audio" and t.encoder is not None:
            if t.audio_sample_rate is not None:
                args.extend((f"-ar:{n}", str(t.audio_sample_rate)))
            if t.audio_channels is not None:
                args.extend((f"-ac:{n}", str(t.audio_channels)))
            if t.audio_bitrate_kbps is not None:
                args.extend((f"-b:{n}", f"{t.audio_bitrate_kbps}k"))
            elif t.encoder == "aac":
                args.extend((f"-b:{n}", "192k"))
            elif t.encoder == "libopus":
                args.extend((f"-b:{n}", "128k"))
            elif t.encoder == "libmp3lame":
                args.extend((f"-q:{n}", "2"))
        elif t.encoder == "gif":
            args.extend((
                "-vf",
                "fps=12,scale='min(720,iw)':-2:flags=lanczos,split[s0][s1];[s0]palettegen=stats_mode=diff[p];[s1][p]paletteuse=dither=bayer:bayer_scale=3",
                "-loop", "0",
            ))
        elif t.encoder == "apng":
            args.extend(("-vf", "fps=15,scale='min(720,iw)':-2:flags=lanczos", "-plays", "0"))
        # Without explicit dispositions FFmpeg can silently elect a new default track.
        flags = by_index[t.index].dispositions
        args.extend((f"-disposition:{n}", "+".join(flags) or "0"))
    args.extend(("-map_metadata", "0" if spec.keep_chapters else "-1",
                 "-map_chapters", "0" if spec.keep_chapters else "-1",
                 "-f", spec.muxer, str(destination)))
    return args


def _check_cancel(cancel: threading.Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise CoreError("CANCELLED", "任务已取消。")


def _check_source(media: MediaInfo) -> None:
    if media.stamp is None or not media.source.is_absolute():
        raise CoreError("UNPROBED_SOURCE", "执行前必须对实际输入文件调用 probe。")
    try:
        info = media.source.stat()
    except OSError as e:
        raise CoreError("SOURCE_CHANGED", "源文件不可访问，请重新解析。", detail=str(e)) from e
    if SourceStamp(info.st_size, info.st_mtime_ns) != media.stamp:
        raise CoreError("SOURCE_CHANGED", "源文件在解析后发生变化，请重新规划。")


def _progress_seconds(block: dict[str, str]) -> float | None:
    # FFmpeg's legacy out_time_ms, despite its name, is measured in MICROseconds too.
    for key in ("out_time_us", "out_time_ms"):
        try:
            value = int(block[key]) / 1_000_000
        except (KeyError, ValueError, OverflowError):
            continue
        return max(0.0, value)
    return None


def _run_ffmpeg(argv: list[str], cancel: threading.Event | None,
                progress: Callable[[dict[str, str]], None], *, meter: WorkerMeter | None = None,
                heartbeat: Callable[[], bool] | None = None, resource_job: ResourceJob | None = None,
                media_file=None, deadline: float | None = None) -> None:
    """Drain BOTH pipes and check cancellation even when ffmpeg emits no progress."""
    def check_running() -> None:
        _check_cancel(cancel)
        if deadline is not None and time.monotonic() >= deadline:
            raise CoreError("VERIFY_FAILED", "成品解码检查超时。")

    check_running()
    flags = _WINDOWS_FLAGS | (resource_job.creationflags if resource_job else 0)
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL,
                                stdout=media_file if media_file is not None else subprocess.PIPE,
                                stderr=subprocess.PIPE, creationflags=flags, shell=False)
    except FileNotFoundError as e:
        raise CoreError("TOOLS_MISSING", "找不到 FFmpeg 可执行文件。", detail=str(e)) from e
    except OSError as e:
        raise CoreError("TOOL_START_FAILED", "无法启动 FFmpeg。", detail=str(e)) from e

    child_job = None
    registered = False
    progress_pipe = proc.stderr if media_file is not None else proc.stdout
    assert progress_pipe is not None and proc.stderr is not None
    packets: queue.SimpleQueue[dict[str, str] | None] = queue.SimpleQueue()
    tail = bytearray()

    def read_progress() -> None:
        block: dict[str, str] = {}
        try:
            for raw in progress_pipe:
                key, sep, value = raw.decode("utf-8", "replace").strip().partition("=")
                if media_file is not None and (not sep or not key.isidentifier()):
                    tail.extend(raw)
                    del tail[:-_LOG_LIMIT]
                    continue
                if sep:
                    block[key] = value
                if key == "progress":
                    packets.put(block)
                    block = {}
        finally:
            packets.put(None)

    def read_errors() -> None:
        for chunk in iter(lambda: proc.stderr.read(8192), b""):
            tail.extend(chunk)
            if len(tail) > _LOG_LIMIT:
                del tail[:-_LOG_LIMIT]

    readers = []
    latest: dict[str, str] = {"out_time_us": "0"}
    try:
        # An explicit cap must succeed. Even on setup failure, reap this child
        # without closing the batch handle or disturbing other conversions.
        child_job = resource_job.attach(proc) if resource_job else ChildJob(proc)
        if meter:
            meter.register(proc)
            registered = True
        for fn in ((read_progress,) if media_file is not None else (read_progress, read_errors)):
            thread = threading.Thread(target=fn, daemon=True)
            thread.start()
            readers.append(thread)
        while True:
            check_running()
            if heartbeat and heartbeat():
                progress(latest)
            try:
                block = packets.get(timeout=0.1)
            except queue.Empty:
                continue
            if block is None:
                break
            latest = block
            progress(block)
        while proc.poll() is None:
            check_running()
            if heartbeat and heartbeat():
                progress(latest)
            try:
                proc.wait(timeout=0.1)
            except subprocess.TimeoutExpired:
                pass
        _check_cancel(cancel)
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        if child_job is not None:
            child_job.close()
        if registered:
            meter.unregister(proc)
        for thread in readers:
            thread.join()
        if proc.stdout is not None:
            proc.stdout.close()
        proc.stderr.close()
    if proc.returncode != 0:
        raise CoreError("FFMPEG_FAILED", f"FFmpeg 转换失败（退出码 {proc.returncode}）。",
                        detail=tail.decode("utf-8", "replace").strip(), returncode=proc.returncode)


def _run_segments(tools: Tools, media: MediaInfo, spec: OutputSpec, layout: segments.Layout,
                  path: Path, cancel: threading.Event | None, progress: Callable[[dict[str, str]], None],
                  live: LiveCpu | None = None, checkpoints: Checkpoints | None = None, *,
                  resource_job: ResourceJob | None = None) -> segments.Layout:
    with tempfile.TemporaryDirectory(prefix="parts-", dir=path.parent) as folder:
        # Workers only register child processes. Sample once on the controlling
        # thread, not independently from each FFmpeg progress reader.
        run = partial(_run_ffmpeg, meter=live.meter) if live else _run_ffmpeg
        if resource_job is not None:
            run = partial(run, resource_job=resource_job)
        if layout.serial and layout.indexed and checkpoints and checkpoints.enabled:
            from .mp4_append import try_append
            joined = try_append(_ffmpeg_head(tools), media, spec, layout, path, cancel, run,
                                progress, checkpoints, live)
            if joined is not None:
                _check_source(media)
                return joined
        manifest, encoded = segments.encode_parts(_ffmpeg_head(tools), media, spec, layout, Path(folder),
                                                  cancel, run, progress, live, checkpoints)
        _check_source(media)
        duration = media.duration or layout.frames / float(layout.fps)
        progress({"out_time_us": str(int(duration * 960_000)), "_stage": "合并分段与原始轨道"})
        # Read non-video tracks once, in original order. Map the already encoded
        # video from the concat demuxer, without another lossy encoding pass.
        # In a verified flat MP4 only the audio and metadata are needed
        # from input zero. Avoid fetching a whole video buffer for each
        # small interleaved AAC packet. Keep normal buffering for the join.
        audio_input = ["-avioflags", "direct"] if layout.indexed else []
        args = [*_ffmpeg_head(tools), *audio_input, "-protocol_whitelist", "file", "-i", str(media.source),
                "-itsoffset", f"{layout.offset:.9f}", "-protocol_whitelist", "file", "-safe", "1",
                "-f", "concat", "-i", str(manifest)]
        def merge_progress(_: dict[str, str]) -> None:
            progress({"out_time_us": str(int(duration * 960_000)), "_stage": "合并分段与原始轨道"})

        merge_args = _output_args(args, media, spec, path, layout.output)
        if live:
            run(merge_args, cancel, merge_progress, heartbeat=live.poll)
        else:
            run(merge_args, cancel, lambda _: None)
        progress({"out_time_us": str(int(duration * 990_000)), "_stage": "检查接缝与视频帧数"})
        return encoded


def verify_output(media: MediaInfo, spec: OutputSpec, actual: MediaInfo, *,
                  gpu: GpuPipeline | None = None) -> None:
    """Structural acceptance, not a claim that media payloads or files are byte-identical."""
    def mismatch(why: str, *, filter_error: bool = False) -> None:
        code = "GPU_VERIFY_FAILED" if filter_error and gpu and not gpu.reason else "VERIFY_FAILED"
        raise CoreError(code, f"成品校验未通过：{why}")

    if not FORMAT_ALIASES.get(spec.format, frozenset()).intersection(actual.format_names):
        mismatch(f"预期 {spec.format} 封装，探测到 {', '.join(actual.format_names) or '未知'}。")
    expected_chapters = len(media.chapters) if spec.keep_chapters else 0
    if len(actual.chapters) != expected_chapters:
        mismatch(f"预期 {expected_chapters} 个章节，得到 {len(actual.chapters)} 个。")
    tracks = list(actual.streams)
    # The MOV family may synthesize a QuickTime chapter table as an extra 'text' data track.
    if (len(tracks) > len(spec.tracks) and expected_chapters and spec.format in {"mp4", "mov", "m4a"}
            and not any(t.kind == "data" for t in spec.tracks)):
        tracks = [s for s in tracks if not (s.kind == "data" and s.codec == "bin_data" and s.codec_tag == "text")]
    if len(tracks) != len(spec.tracks):
        mismatch(f"预期 {len(spec.tracks)} 条轨道，得到 {len(tracks)} 条。")
    originals = {s.index: s for s in media.streams}
    for t, s in zip(spec.tracks, tracks):
        if (s.kind, s.codec) != (t.kind, t.output_codec):
            mismatch(f"源轨 #{t.index} 预期 {t.kind}/{t.output_codec}，得到 {s.kind}/{s.codec}。")
        original = originals[t.index]
        if t.kind == "video" and original.attached_pic != s.attached_pic:
            mismatch(f"源轨 #{t.index} 的封面标记不一致。")
        if t.video_width and (s.width, s.height) != (t.video_width, t.video_height):
            mismatch(f"视频轨 #{t.index} 预期 {t.video_width}×{t.video_height}，得到 {s.width}×{s.height}。",
                     filter_error=True)
        if t.video_fps and not any(rate and math.isclose(rate, t.video_fps, rel_tol=0.001, abs_tol=0.01)
                                   for rate in (s.avg_frame_rate, s.r_frame_rate)):
            mismatch(f"视频轨 #{t.index} 与所选帧率 {t.video_fps:g} fps 不一致。", filter_error=True)
        if gpu is not None and t.kind == "video":
            gpu.verify(t, s)
        if t.encoder is None and t.kind == "audio":
            for key in ("sample_rate", "channels"):
                known = getattr(original, key)
                if known is not None and known != getattr(s, key):
                    mismatch(f"原样复制的音轨 #{t.index} 的 {key} 不一致。")
        elif t.kind == "audio":
            if t.audio_sample_rate is not None and s.sample_rate != t.audio_sample_rate:
                mismatch(f"音轨 #{t.index} 预期采样率为 {t.audio_sample_rate} Hz，得到 {s.sample_rate}。")
            if t.audio_channels is not None and s.channels != t.audio_channels:
                mismatch(f"音轨 #{t.index} 预期声道数为 {t.audio_channels}，得到 {s.channels}。")
            # AAC and Opus use target rates. Only explicit MP3 CBR has a nominal
            # rate we can compare to a stream bitrate, when ffprobe reports it.
            if (t.encoder == "libmp3lame" and t.audio_bitrate_kbps is not None and s.bit_rate is not None
                    and abs(s.bit_rate - t.audio_bitrate_kbps * 1000) > 1000):
                mismatch(f"音轨 #{t.index} 与所选 MP3 码率 {t.audio_bitrate_kbps} kbps 不一致。")
    verify_timeline(media, spec, actual)


def _publish(staged: Path, folder: Path, stem: str, spec: OutputSpec) -> Path:
    # Check-and-then-replace is racy. Both mechanisms here fail atomically on an existing file.
    for number in range(1, 10001):
        suffix = "" if number == 1 else f" ({number})"
        candidate = folder / f"{stem}{spec.name_suffix}{suffix}.{spec.format}"
        try:
            if os.name == "nt":
                os.rename(staged, candidate)  # Windows: refuses to replace a destination
            else:
                os.link(staged, candidate)  # same filesystem. Staging link is cleaned by its owner.
        except FileExistsError:
            continue
        note_publication(candidate)
        return candidate
    raise CoreError("NAME_CONFLICT", "同名文件过多，请选择其他输出目录。")


def _encode_and_verify(tools: Tools, media: MediaInfo, spec: OutputSpec, layout: segments.Layout | None,
                       path: Path, cancel: threading.Event | None,
                       progress: Callable[[dict[str, str]], None], live: LiveCpu | None = None, *,
                       gpu: GpuPipeline | None = None,
                       checkpoints: Checkpoints | None = None,
                       resource_job: ResourceJob | None = None) -> tuple[int, MediaInfo]:
    _check_cancel(cancel)
    _check_source(media)
    controls = {"resource_job": resource_job} if resource_job else {}
    if layout is not None:
        if gpu:
            layout = replace(layout, gpu=gpu)
        layout = _run_segments(tools, media, spec, layout, path, cancel, progress, live, checkpoints, **controls)
    elif live:
        live.begin()
        _run_ffmpeg(build_argv(tools, media, spec, path), cancel, progress,
                    meter=live.meter, heartbeat=live.poll, **controls)
    else:
        _run_ffmpeg(build_argv(tools, media, spec, path, gpu=gpu), cancel, progress, **controls)
    _check_cancel(cancel)
    size = path.stat().st_size if path.is_file() else 0
    if not size:
        raise CoreError("VERIFY_FAILED", "FFmpeg 未生成非空文件。")
    try:
        actual = probe(path, tools)
    except CoreError as e:
        raise CoreError("VERIFY_FAILED", "无法解析转换产物。", detail=f"{e.code}: {e} {e.detail}",
                        returncode=e.returncode) from e
    _check_cancel(cancel)
    verify_output(media, spec, actual, gpu=gpu)
    if layout is not None:
        segments.verify(tools, media, spec, actual, layout, path.parent, cancel)
    return size, actual


def _cpu_settings(media: MediaInfo, spec: OutputSpec, load: Load | None,
                  cancel: threading.Event | None, cpu_limit: int = 0) -> LiveCpu | None:
    if not any(t.video_cpu_auto for t in spec.tracks):
        return None
    if load is None:  # Direct CLI and Python calls have no workbench preflight.
        with closing(CpuSampler()) as sampler:
            load = sampler.read(cancel)
    return LiveCpu(media, spec, load, cpu_limit=cpu_limit)


def run_plan(plan: Plan, tools: Tools, out_dir: str | Path | None = None, *,
             on_event: Listener | None = None, cancel: threading.Event | None = None,
             cpu_load: Load | None = None, overwrite_source: bool = False,
             resource_job: ResourceJob | None = None) -> tuple[Path, ...]:
    """Blocking worker API. Pass the Plan from make_plan; final paths are returned in output order."""
    published: list[Path] = []
    current = -1
    checkpoints = None
    encode = partial(_encode_and_verify, resource_job=resource_job) if resource_job else _encode_and_verify

    def emit(event: Event) -> None:
        if on_event is not None:
            try:
                on_event(event)
            except Exception:
                logging.getLogger(__name__).exception("转换事件监听器出错")

    try:
        if not plan.ready:
            raise CoreError("PLAN_BLOCKED", "转换计划未通过检查。", detail="; ".join(i.message for i in plan.issues))
        _check_cancel(cancel)
        _check_source(plan.media)
        directory = (Path(out_dir) if out_dir is not None else plan.media.source.parent / "已转换").resolve()
        replacement = SourceReplacement(plan, directory) if overwrite_source else None
        directory.mkdir(parents=True, exist_ok=True)
        for current, spec in enumerate(plan.outputs):
            checkpoints = None
            _check_cancel(cancel)
            if (spec.format not in FORMAT_ALIASES or not re.fullmatch(r"(?:\.a[0-9]+)?", spec.name_suffix)):
                raise CoreError("PLAN_BLOCKED", "输出格式或文件名标记不在规划器支持范围。")
            live = _cpu_settings(plan.media, spec, cpu_load, cancel, resource_job.cpu_limit if resource_job else 0)
            gpu = select_pipeline(plan.media, spec)
            gpu_status = gpu.snapshot() if gpu else None
            emit(Event("started", current, cpu_choice=live.snapshot() if live else None, gpu_pipeline=gpu_status))
            last_seconds = 0.0
            retry_message = None
            forecast = None
            check_drops = replacement and not any(t.video_fps or t.encoder in ("gif", "apng") for t in spec.tracks)
            dropped = False

            def progress(block: dict[str, str]) -> None:
                nonlocal last_seconds, dropped
                if check_drops and block.get("drop_frames", "").strip().lstrip("0"):
                    dropped = True
                seconds = _progress_seconds(block)
                if seconds is not None:
                    last_seconds = seconds = max(last_seconds, seconds)
                duration = plan.media.duration
                fraction = (min(seconds / duration, 0.999) if seconds is not None and duration
                            and math.isfinite(duration) and duration > 0 else None)
                nbytes = block.get("total_size", "")
                written = int(nbytes) if nbytes.isascii() and nbytes.isdecimal() else None
                emit(Event("progress", current, seconds, fraction, message=block.get("_stage", retry_message),
                           output_bytes=written,
                           speed=block.get("speed", "").strip() or None, cpu_choice=live.snapshot() if live else None,
                           gpu_pipeline=gpu_status, resume=checkpoints.snapshot() if checkpoints else None))
                if (forecast and layout is None and written and fraction and block.get("progress") == "continue"):
                    forecast.measure_file(path, fraction, written)

            with (closing(live) if live else nullcontext(), ExitStack() as resources):
                strict_size = any(t.video_rate_mode == "size" for t in spec.tracks)
                best_path = None
                best_bytes = 0
                attempt_spec = live.choice.apply(spec) if live else spec
                layout = None
                best_choice = best_gpu = best_resume = None
                best_actual = None
                best_dropped = False
                manual = any(t.video_segments for t in spec.tracks)
                units = live.units if live and live.units > 1 else None
                serial = segments.serial_units(plan.media, spec) if not manual and not units else None
                if manual or units or serial:
                    progress({"out_time_us": "0", "_stage": "检查源视频帧时间戳"})
                    try:
                        layout = segments.prepare(tools, plan.media, attempt_spec, directory, cancel,
                                                  units=units or serial, serial=bool(serial))
                    except CoreError as exc:
                        if manual or exc.code not in ("SEGMENT_UNSUPPORTED", "PROBE_FAILED"):
                            raise
                        _check_cancel(cancel)
                        _check_source(plan.media)
                        reason = "分段时间轴检查未通过，改为整片编码。"
                        if live:
                            live.whole(reason)
                            attempt_spec = live.choice.apply(spec)
                        progress({"out_time_us": "0", "_stage": reason})
                stage = None
                if layout is not None:
                    checkpoints = Checkpoints()
                    stage = checkpoints.open(resources, directory, plan.media, spec, tools, cancel)
                if stage is None:
                    stage = Path(resources.enter_context(
                        tempfile.TemporaryDirectory(prefix=".format-core-", dir=directory)))
                for attempt in range(3):
                    if attempt:
                        last_seconds = 0.0
                        retry_message = f"成品超过目标体积，正在降低视频码率重新编码（{attempt}/2）。"
                        emit(Event("progress", current, message=retry_message,
                                   cpu_choice=live.snapshot() if live else None, gpu_pipeline=gpu_status))
                    dropped = False
                    path = stage / f"output-{attempt}.{spec.format}"
                    # Only shorten the first pass. Always retain at least one
                    # complete, verified candidate for smart size fallback.
                    forecast = (SizeForecast.first_pass(plan.media, attempt_spec, layout.frames if layout else None)
                                if attempt == 0 else None)
                    if checkpoints:
                        checkpoints.measure_part = forecast.measure_part if forecast else None
                    try:
                        size, actual = encode(tools, plan.media, attempt_spec, layout, path, cancel,
                                              progress, live, gpu=gpu, checkpoints=checkpoints)
                    except SizeRetry as retry:
                        # The child is already reaped. No incomplete result
                        # can enter verification, publication or replacement.
                        _check_cancel(cancel)
                        _check_source(plan.media)
                        path.unlink(missing_ok=True)
                        attempt_spec = retry.spec
                        continue
                    except CoreError as exc:
                        forecast = None
                        if checkpoints:
                            checkpoints.measure_part = None
                        # Each optional fast path gets at most one retry. This
                        # does not spend a bitrate retry or change the encoder.
                        if checkpoints and exc.code in ("VERIFY_FAILED", "GPU_VERIFY_FAILED"):
                            checkpoints.discard()
                        if gpu and gpu.can_retry(exc):
                            reason = "硬件解码或滤镜未通过，已回退至 CPU 处理，保留硬件编码。"
                            gpu = gpu.hybrid(reason)
                            gpu_status = gpu.snapshot()
                        elif layout and not manual and exc.code in ("FFMPEG_FAILED", "VERIFY_FAILED"):
                            layout = None
                            reason = "分段转换或校验未通过，已改用整片编码。"
                            checkpoints.disable(reason)
                            if live:
                                live.whole(reason)
                                attempt_spec = replace(attempt_spec, tracks=tuple(
                                    replace(t, video_segments=None, video_threads=live.choice.threads)
                                    if t.kind == "video" and t.encoder else t for t in attempt_spec.tracks))
                        else:
                            raise
                        _check_cancel(cancel)
                        _check_source(plan.media)
                        path.unlink(missing_ok=True)
                        last_seconds = 0.0
                        dropped = False
                        progress({"out_time_us": "0", "_stage": reason})
                        size, actual = encode(tools, plan.media, attempt_spec, layout, path, cancel,
                                              progress, live, gpu=gpu, checkpoints=checkpoints)
                    over = spec.video_target_bytes is not None and size > spec.video_target_bytes
                    if strict_size and over:
                        # A hard limit rules out publishing this file. Avoid
                        # holding two large outputs on disk during the retry.
                        best_bytes = min(best_bytes or size, size)
                        path.unlink()
                    elif best_path is None or size < best_bytes:
                        if best_path is not None:
                            best_path.unlink()
                        best_path, best_bytes = path, size
                        best_actual, best_dropped = actual, dropped
                        best_choice = live.snapshot() if live else None
                        best_gpu = gpu_status
                        best_resume = checkpoints.snapshot(published=True) if checkpoints else None
                    else:
                        path.unlink()
                    if attempt == 2 or not over:
                        break
                    attempt_spec = smaller_output(attempt_spec, actual, size)
                    if attempt_spec is None:
                        break
                _check_source(plan.media)
                _check_cancel(cancel)
                if best_path is None:
                    # A completed set of failed size attempts cannot be resumed
                    # into the requested file. A new limit has a different key.
                    if checkpoints:
                        checkpoints.finish()
                        checkpoints = None
                    raise CoreError("SIZE_TARGET_UNREACHABLE",
                                    f"完整输出最小为 {best_bytes:,} 字节，超过目标 {spec.video_target_bytes:,} 字节，"
                                    "未发布。请提高目标体积或调整音频、分辨率和帧率。")
                verified = notice = None
                if replacement:
                    assert best_actual is not None
                    verified = best_path.stat()
                    # Check only the candidate that will be published. Keep the
                    # entire verification bounded even for files with many tracks.
                    deadline = time.monotonic() + 30

                    def sample(args: list[str]) -> None:
                        _run_ffmpeg(args, cancel, lambda _: None, resource_job=resource_job, deadline=deadline)

                    notice = replacement_notice(plan.media, spec, best_actual, best_path,
                                                best_dropped, _ffmpeg_head(tools), sample)
                    _check_cancel(cancel)
                    _check_source(plan.media)
                    if best_actual.stamp and best_actual.stamp != SourceStamp(verified.st_size, verified.st_mtime_ns):
                        raise CoreError("VERIFY_FAILED", "成品在校验后发生变化，未发布成品。")
                final = _publish(best_path, directory, plan.media.source.stem, spec)
                if replacement and notice is None:
                    final, notice = replacement.commit(final, cancel, verified=verified)
                published.append(final)
                if checkpoints:
                    checkpoints.finish()
                emit(Event("published", current, fraction=1.0, path=final, output_bytes=best_bytes,
                           cpu_choice=best_choice, gpu_pipeline=best_gpu, resume=best_resume, source_notice=notice))
        return tuple(published)
    except (CoreError, OSError) as e:
        err = e if isinstance(e, CoreError) else CoreError("IO_FAILED", "无法读取、写入或发布文件。", detail=str(e))
        err.published = tuple(published)
        emit(Event("cancelled" if err.code == "CANCELLED" else "failed", current, code=err.code, message=str(err),
                   resume=checkpoints.snapshot() if checkpoints else None))
        if err is e:
            raise
        raise err from e
