"""Bounded parallel encoding of one constant-rate video. Audio stays on the source timeline."""
from __future__ import annotations

import math
import os
import queue
import subprocess
import threading
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from fractions import Fraction
from pathlib import Path

from .checkpoints import Checkpoints
from .gpu_pipeline import GpuPipeline
from .hardware import HARDWARE_ENCODERS, VIDEO_ENCODERS, device_args
from .live_cpu import LiveCpu
from .mp4_timeline import scan_index
from .model import CoreError, MediaInfo, OutputSpec, Stream, Tools, TrackAction
from .video_execute import video_args
from .winload import LoadMeter


@dataclass(frozen=True)
class Part:
    number: int
    first: int
    end: int
    threads: int

    @property
    def filename(self) -> str:
        return f"part-{self.number}.mp4"


@dataclass(frozen=True)
class Layout:
    output: int
    fps: Fraction
    offset: float
    frames: int
    parts: tuple[Part, ...]
    serial: bool = False  # long whole-file jobs keep one active encoder
    gpu: GpuPipeline | None = None
    indexed: bool = False  # flat, self-contained MP4 with a verified zero-based timeline
    padding: tuple[tuple[int, int], ...] = ()  # Known, bounded gaps inside our output mdat


def _cancelled(cancel: threading.Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise CoreError("CANCELLED", "任务已取消。")


def _unsupported(reason: str) -> CoreError:
    return CoreError("SEGMENT_UNSUPPORTED", f"{reason}。请关闭分段并行后整片转换。")


def _count_packets(lines: Iterable[bytes], start: float, fps: float, cancel: threading.Event | None,
                   cuts: frozenset[int] = frozenset()) -> int:
    """Check presentation order, allowing B-frame reordering, without retaining the movie."""
    pending: set[int] = set()
    expected = 0
    # Matroska/WebM timestamps can be rounded to milliseconds.
    tolerance = min(0.2, fps * 0.0011)
    for j, line in enumerate(lines):
        if not j % 1024:
            _cancelled(cancel)
        if not line.startswith(b"pts_time="):
            continue  # Side-data lines do not represent frames.
        # The usual packet has just two columns. Avoid building a dict and
        # several temporary tuples per frame on both input and output scans.
        timestamp, _, rest = line[9:].partition(b"|")
        if rest.startswith(b"flags="):
            flags = rest[6:].partition(b"|")[0]
        else:
            flags = next((cell[6:] for cell in rest.split(b"|") if cell.startswith(b"flags=")), b"")
        try:
            position = (float(timestamp) - start) * fps
            frame = round(position)
        except (ValueError, OverflowError):
            raise _unsupported("视频缺少有效时间戳") from None
        if (abs(position - frame) > tolerance or frame < expected or frame in pending
                or frame > expected + 1024 or b"D" in flags or b"C" in flags):
            raise _unsupported("检测到可变帧率、损坏或不连续的视频时间戳")
        if frame in cuts and b"K" not in flags:
            raise CoreError("VERIFY_FAILED", "分段接缝处缺少关键帧，未发布成品。")
        if frame != expected:
            pending.add(frame)
            continue
        expected += 1
        while expected in pending:
            pending.remove(expected)
            expected += 1
    if pending or not expected:
        raise _unsupported("视频帧时间轴不完整")
    return expected


def _scan(tools: Tools, media: MediaInfo, stream: Stream, fps: Fraction, folder: Path,
          cancel: threading.Event | None, cuts: frozenset[int] = frozenset()) -> int:
    # Demux only; decoding every frame again would erase most of the benefit.
    # Stream the packet list through a bounded pipe. The calling thread
    # remains free to kill ffprobe if the reader is blocked during cancellation.
    args = [tools.ffprobe, "-v", "error", "-protocol_whitelist", "file", "-select_streams", str(stream.index),
            "-show_entries", "packet=pts_time,flags:packet_side_data=", "-of", "compact=p=0",
            "-i", str(media.source)]
    _cancelled(cancel)
    start = stream.start_time if stream.start_time is not None else media.start_time or 0.0
    with (subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           bufsize=128 * 1024, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc,
          ThreadPoolExecutor(max_workers=1, thread_name_prefix="packet-scan") as reader):
        assert proc.stdout is not None

        def count() -> int:
            try:
                return _count_packets(proc.stdout, start, float(fps), cancel, cuts)
            except CoreError as exc:
                if exc.code == "CANCELLED":
                    raise
                # Preserve the original precedence of process failures over
                # timestamp errors. Drain remaining bytes without parsing them.
                while proc.stdout.read(128 * 1024):
                    _cancelled(cancel)
                raise

        try:
            frames = reader.submit(count)
            while proc.poll() is None:
                _cancelled(cancel)
                if frames.done():
                    error = frames.exception()
                    if error is not None and not isinstance(error, CoreError):
                        raise error  # A broken reader can block the producer on a full pipe.
                try:
                    proc.wait(timeout=0.1)
                except subprocess.TimeoutExpired:
                    continue
            _cancelled(cancel)
            if proc.returncode:
                raise CoreError("PROBE_FAILED", "无法检查分段视频的帧时间戳。", returncode=proc.returncode)
            return frames.result()
        finally:
            if proc.poll() is None:
                proc.kill()


def serial_units(media: MediaInfo, spec: OutputSpec) -> int | None:
    """Bound restart cost for long CPU/GPU jobs without adding parallel sessions."""
    videos = [t for t in spec.tracks if t.kind == "video" and t.encoder]
    if len(videos) != 1 or spec.cpu_whole_only:
        return None
    track = videos[0]
    if (track.video_fps is not None or track.video_segments or
            track.output_codec not in VIDEO_ENCODERS):
        return None
    stream = next(s for s in media.streams if s.index == track.index)
    duration = stream.duration or media.duration
    rate = stream.avg_frame_rate or stream.r_frame_rate
    if (not rate or not duration or not math.isfinite(duration) or duration < 60 or
            (stream.r_frame_rate and not math.isclose(rate, stream.r_frame_rate, rel_tol=0.001))):
        return None
    return min(1024, math.ceil(duration / 30))


def prepare(tools: Tools, media: MediaInfo, spec: OutputSpec, folder: Path,
            cancel: threading.Event | None, *, units: int | None = None, serial: bool = False) -> Layout:
    output, track = next((i, t) for i, t in enumerate(spec.tracks)
                         if t.video_segments or (units and t.kind == "video" and t.encoder))
    source = next(s for s in media.streams if s.index == track.index)
    count = units or track.video_segments
    rate = source.avg_frame_rate or source.r_frame_rate
    hardware = any(track.encoder in group.values() for group in HARDWARE_ENCODERS.values())
    if ((track.encoder not in VIDEO_ENCODERS.values() and not (serial and hardware)) or track.video_fps is not None
            or type(count) is not int or count < 2 or (not units and count > 8) or not rate or not 1 <= rate <= 240):
        raise _unsupported("分段并行需要保持原帧率的普通 CPU 视频转码")
    fps = Fraction(rate).limit_denominator(1_000_000)
    offset = (source.start_time - (media.start_time or 0.0)) if source.start_time is not None else 0.0
    frames = scan_index(media, source, fps, cancel, frozenset())
    indexed = frames is not None
    if not indexed:
        frames = _scan(tools, media, source, fps, folder, cancel)
    if frames < count:
        raise _unsupported("视频帧数少于分段数")
    if source.nb_frames and frames != source.nb_frames:
        raise _unsupported("视频帧数与封装信息不一致")
    cpus = getattr(os, "process_cpu_count", os.cpu_count)() or 1
    budget = track.video_threads or min(64, max(count, cpus))
    if units:
        # These are candidate cuts only. Each worker receives its budget on admission.
        budget = count
    elif not count <= budget <= 64:
        raise _unsupported("CPU 编码线程数不能少于分段数")
    per, extra = divmod(budget, count)
    # The x265 pool size may toggle wavefront coding in the picture parameter
    # set. MP4's hvc1 sample entry has only one such configuration for all parts.
    if track.encoder == "libx265":
        extra = 0
    parts = tuple(Part(i, frames * i // count, frames * (i + 1) // count, per + (i < extra))
                  for i in range(count))
    return Layout(output, fps, offset, frames, parts, serial=serial, indexed=indexed)


def _memory_pressure() -> bool:
    # Sample between parts, before starting the next encoder. Allow space
    # for a ~2.7 GB worker plus the desktop. No GPU counters are opened.
    load = LoadMeter(gpu=False).sample()
    return ((load.memory is not None and load.memory >= 80)
            or (load.free_bytes is not None and load.free_bytes < 4 * 1024**3))


def _part_args(head: list[str], media: MediaInfo, track: TrackAction, layout: Layout, part: Part,
               folder: Path) -> list[str]:
    source = next(s for s in media.streams if s.index == track.index)
    fps = layout.fps
    origin = source.start_time if source.start_time is not None else media.start_time or 0.0
    # Keep original PTS through the seek. Trim on the original timeline between
    # frames, so the preceding GOP and the next part never contribute a frame.
    begin = origin + (part.first - 0.5) / float(fps)
    end = origin + (part.end - 0.5) / float(fps)
    seek = max(0.0, layout.offset + (part.first - 2) / float(fps))
    gpu = layout.gpu
    accelerated = gpu is not None and not gpu.reason
    args = [*head, *device_args([track.encoder]), "-copyts"]
    if accelerated:
        args.extend(gpu.input_args())
        if gpu.backend == "nvenc":
            # Device frames need no software frame-thread pool. Trim and
            # setpts operate on references, as do the hardware filters.
            args.extend((f"-threads:{track.index}", "1", "-filter_threads", "1"))
    elif not layout.serial:
        args.extend(("-filter_threads", "1", f"-threads:{track.index}", str(min(2, part.threads))))
    elif (source.codec == "h264" and (source.width or 0) * (source.height or 0) >= 1920 * 1080
          and (getattr(os, "process_cpu_count", os.cpu_count)() or 1) > 4):
        # Avoid a second full pool of frame threads and decoded pictures
        # competing with the serial encoder. Keep its own budget unchanged.
        large = source.width * source.height >= 3840 * 2160
        limit = 3 if large and track.encoder == "libx264" else 4
        args.extend((f"-threads:{track.index}", str(min(limit, track.video_threads or limit))))
        if not track.video_width and not source.display_transform:
            args.extend(("-filter_threads", "1"))
    if part.first and layout.indexed and layout.offset == 0 and source.codec == "h264":
        # Seek directly to the cut, even at an IDR boundary. Let the existing
        # half-frame trim choose the first frame so rounding at the demuxer
        # cannot discard a fractional PTS. Other containers keep the preroll.
        args.extend(("-ss", f"{part.first / float(fps):.9f}", "-noaccurate_seek"))
    elif part.first and seek > 0:
        args.extend(("-ss", f"{seek:.9f}"))
    args.extend(("-protocol_whitelist", "file", "-i", str(media.source), "-map", f"0:{track.index}",
                 "-c:0", track.encoder))
    if accelerated:
        args.extend(("-pix_fmt:0", gpu.surface))
    action = track if layout.serial else replace(track, video_threads=part.threads, video_segments=None)
    opts = video_args(action, 0, filters=gpu.filters if accelerated else None)
    if ((layout.serial or action.video_cpu_auto) and action.encoder == "libx264" and source.codec == "h264"
            and (source.width or 0) * (source.height or 0) >= 3840 * 2160
            and (action.video_threads or 0) >= 12 and not track.video_width
            and not source.display_transform and "-crf:0" in opts and "-x264-params:0" not in opts):
        # A shallower handoff queue saves memory but can reduce throughput.
        # Keep the usual queue unless RAM is tight. RC lookahead stays intact.
        compact = (layout.serial and not action.video_cpu_auto
                   and action.video_threads <= 16 and action.video_preset in (None, "balanced")
                   and _memory_pressure())
        opts.extend(("-x264-params:0", "sync-lookahead=5" if compact else "sync-lookahead=8"))
    filters = f"trim=start={begin:.9f}:end={end:.9f},setpts=PTS-STARTPTS"
    if "-filter:0" in opts:
        index = opts.index("-filter:0") + 1
        opts[index] = filters + "," + opts[index]
    else:
        opts.extend(("-filter:0", filters))
    args.extend(opts)
    args.extend(("-frames:0", str(part.end - part.first), "-fps_mode:0", "passthrough",
                 "-enc_time_base:0", f"{fps.denominator}/{fps.numerator}",
                 "-video_track_timescale", str(fps.numerator), "-map_metadata", "-1", "-map_chapters", "-1",
                 "-f", "mp4", str(folder / part.filename)))
    return args


def _missing(parts: tuple[Part, ...], restored: list[Part]) -> list[Part]:
    """Subtract verified ranges from today's cuts, including old coalesced parts."""
    if not restored:
        return list(parts)
    gaps = []
    index = 0
    for proposed in parts:
        start = proposed.first
        while index < len(restored) and restored[index].first < proposed.end:
            old = restored[index]
            if start < old.first:
                gaps.append(replace(proposed, first=start, end=old.first))
            start = max(start, old.end)
            if old.end > proposed.end:
                break
            index += 1
        if start < proposed.end:
            gaps.append(replace(proposed, first=start))
    return gaps


def encode_parts(head: list[str], media: MediaInfo, spec: OutputSpec, layout: Layout, folder: Path,
                 cancel: threading.Event | None, run: Callable, progress: Callable,
                 live: LiveCpu | None = None, checkpoints: Checkpoints | None = None) -> tuple[Path, Layout]:
    """Resume by source frame range, then dispatch only unencoded gaps."""
    changes = queue.SimpleQueue()
    stop = threading.Event()
    track = spec.tracks[layout.output]
    if live:
        # CpuChoice.apply resolves the request for the normal FFmpeg path.
        # Keep the origin of this worker's budget local to the scheduler.
        track = replace(track, video_cpu_auto=True)
    submitted: list[Part] = []
    if checkpoints:
        variant = "cpu" if not layout.gpu else ("hybrid" if layout.gpu.reason else "gpu")
        if layout.serial and track.encoder == "libx265" and track.video_threads in (1, 2):
            # Wavefront coding is disabled with these tiny thread pools.
            variant += "-no-wpp"
        checkpoints.select(spec, layout.frames, layout.fps, variant, len(layout.parts))
        candidates = checkpoints.ranges()
        if candidates:
            progress({"out_time_us": "0", "_stage": "正在核验已保存的分段"})
        # Numbered paths are always generated locally. A last run may have
        # completed part 3 before part 2 or used a different number of workers.
        for first, end in candidates:
            _cancelled(cancel)
            if submitted and first < submitted[-1].end:
                continue
            part = Part(len(submitted), first, end, 0)
            if checkpoints.restore(first, end, folder / part.filename):
                submitted.append(part)
    pending = _missing(layout.parts, submitted)
    count = len(pending)
    active: dict[int, Part] = {}
    encoded = [p.end - p.first for p in submitted] + [0] * count
    sizes = [(folder / p.filename).stat().st_size for p in submitted] + [0] * count
    resumed_frames = sum(encoded)
    cursor, finished = 0, len(submitted)
    started = time.monotonic()
    capacity = 1 if layout.serial else live.capacity if live else len(layout.parts)

    def encode(part: Part) -> None:
        args = _part_args(head, media, track, layout, part, folder)
        run(args, stop, lambda block: changes.put((part.number, block)))

    def measure(*, completed: bool = False) -> None:
        if live and not layout.serial:
            live.observe(sum(encoded) - resumed_frames, tuple(p.threads for p in active.values()),
                         count - cursor, completed=completed)

    def emit() -> None:
        frames = sum(encoded)
        # Exclude restored frames from the measured encoding speed.
        seconds = (frames - resumed_frames) / float(layout.fps)
        duration = media.duration or layout.frames / float(layout.fps)
        total = len(submitted) + count - cursor
        if live:
            live.pending = cursor < count
            live.parts, live.active = total, len(active)
        if checkpoints:
            checkpoints.total = total
        progress({"out_time_us": str(int(950_000 * duration * frames / layout.frames)),
                  "total_size": str(sum(sizes)),
                  "speed": f"{seconds / max(time.monotonic()-started, 0.01):.2f}x" if seconds else "",
                  "_stage": f"分段编码 · 已完成 {finished}/{total} 段"})

    if live:
        live.begin()
    if submitted:
        emit()
    # Only the scheduler touches the store. Admit the next encoder before
    # hashing the finished part, without introducing another writer or a
    # backlog of work that would have to drain at shutdown.
    to_save = None

    def save_completed() -> None:
        nonlocal to_save
        if to_save is not None:
            completed, to_save = to_save, None
            checkpoints.save(completed.first, completed.end, folder / completed.filename)

    with ThreadPoolExecutor(max_workers=capacity, thread_name_prefix="video-part") as pool:
        try:
            while cursor < count or active:
                _cancelled(cancel)
                changed = live.poll() if live else False
                limit = min(capacity, live.choice.segments) if live else capacity
                while cursor < count and len(active) < limit:
                    _cancelled(cancel)
                    part = pending[cursor]
                    width = 1
                    if live and not layout.serial:
                        threads = live.next_threads(sum(p.threads for p in active.values()))
                        if not threads:
                            break
                        # Never coalesce across a gap already filled from the cache.
                        if cursor + 1 < count and part.end == pending[cursor+1].first:
                            width = live.group_size(count - cursor)
                        part = replace(part, end=pending[cursor + width - 1].end, threads=threads)
                    part = replace(part, number=len(submitted))
                    submitted.append(part)
                    cursor += width
                    active[part.number] = part
                    task = pool.submit(encode, part)
                    task.add_done_callback(lambda future, n=part.number: changes.put((n, future)))
                    changed = True
                    measure()
                if to_save is not None:
                    save_completed()
                    emit()
                elif changed and live:
                    emit()
                try:
                    number, data = changes.get(timeout=0.1)
                except queue.Empty:
                    continue
                part = active[number]
                length = part.end - part.first
                if isinstance(data, dict):
                    if data.get("frame", "").strip().isdecimal():
                        encoded[number] = max(encoded[number], min(length, int(data["frame"])))
                        measure()
                    if data.get("total_size", "").strip().isdecimal():
                        sizes[number] = int(data["total_size"])
                else:
                    data.result()
                    finished += 1
                    if checkpoints and encoded[number] == length:
                        to_save = part
                    encoded[number] = length
                    measure(completed=True)
                    del active[number]
                    sizes[number] = (folder / part.filename).stat().st_size
                    if to_save is not None:
                        if cursor < count:
                            continue
                        save_completed()
                emit()
        finally:
            stop.set()
            save_completed()

    _cancelled(cancel)
    # Completion and admission order need not be presentation order.
    actual = replace(layout, parts=tuple(sorted(submitted, key=lambda p: p.first)))
    manifest = folder / "join.ffconcat"
    with manifest.open("w", encoding="ascii", newline="\n") as stream:
        stream.write("ffconcat version 1.0\n")
        for part in actual.parts:
            stream.write(f"file {part.filename}\nduration {float((part.end-part.first) / layout.fps):.9f}\n")
    return manifest, actual


def verify(tools: Tools, original: MediaInfo, spec: OutputSpec, actual: MediaInfo, layout: Layout,
           folder: Path, cancel: threading.Event | None) -> None:
    video = next(s for s in actual.streams if s.kind == "video" and not s.attached_pic)
    cuts = frozenset(part.first for part in layout.parts)
    try:
        count = scan_index(actual, video, layout.fps, cancel, cuts, padding=layout.padding)
        if count is None:
            count = _scan(tools, actual, video, layout.fps, folder, cancel, cuts)
    except CoreError as exc:
        if exc.code != "SEGMENT_UNSUPPORTED":
            raise
        raise CoreError("VERIFY_FAILED", "分段成品时间戳不连续，未发布。请尝试整片转换。", detail=str(exc)) from exc
    if count != layout.frames:
        raise CoreError("VERIFY_FAILED", f"分段成品需要 {layout.frames} 帧，实际 {count} 帧，未发布。")
    source = {s.index: s for s in original.streams}
    source_video = source[spec.tracks[layout.output].index]
    audio = iter(s for s in actual.streams if s.kind == "audio")
    for action in spec.tracks:
        if action.kind != "audio":
            continue
        out = next(audio)
        a, v = source[action.index].start_time, source_video.start_time
        if action.encoder is None and None not in (a, v, out.start_time, video.start_time):
            if not math.isclose(a - v, out.start_time - video.start_time, abs_tol=0.003):
                raise CoreError("VERIFY_FAILED", "分段合并后音画起点发生变化，未发布。请尝试整片转换。")
