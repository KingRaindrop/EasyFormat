"""In-process desktop workbench for previews, batch scheduling and conversion events."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import stat
import subprocess
import threading
import time
import uuid
from collections import OrderedDict, deque
from contextlib import ExitStack, nullcontext
from copy import deepcopy
from dataclasses import asdict, dataclass
from pathlib import Path, PureWindowsPath
from typing import Annotated, Any, Callable, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from . import CoreError, Event, MediaInfo, Plan, Request, Tools, capabilities, make_plan, probe, run_plan
from .cpu_auto import CpuSampler
from .doc_core import DOC_INPUT_EXTENSIONS, DOC_OUTPUT_FORMATS, convert_doc, is_doc_path, plan_doc, probe_doc
from .engines import bundled_ffmpeg_dir, engine_summary
from .explorer_menu import ExplorerMenu
from .image_core import (IMAGE_INPUT_EXTENSIONS, IMAGE_OUTPUT_FORMATS, convert_decoded_image,
                         is_image_path, open_image_source, plan_image, probe_image)
from .model import Capabilities, Issue, VIDEO_REQUEST_FIELDS, request_fields
from .output import SourceReplacement, observe_publications
from .planner import FORMAT_ALIASES, VIDEO_CODEC_MODE_ISSUE, VIDEO_ENCODERS
from .probe import parse_probe
from .scheduler import DEFAULT_PARALLEL, GPU_THRESHOLD, MAX_GPU_PARALLEL, MAX_PARALLEL, run_batch, workload
from .serialize import container_details_fields, estimate_fields, event_fields, output_fields, stream_fields
from .video import video_options_enabled

_LOG = logging.getLogger(__name__)
MAX_BATCH = 1000
# One queue of normal clips, bounded separately for track-heavy files and large tags.
_PREVIEW_BUDGET = 4 * MAX_BATCH
_SURROGATES = re.compile(r"[\ud800-\udfff]")
_MAX_TRACKS = 128
_MAX_CHAPTERS = 512
_MAX_JOBS = 12
_MAX_OPEN_PATHS = 2048
_JOB_RETENTION = 30 * 60
_JOB_TIMEOUT = 2 * 60 * 60
_PROBE_TIMEOUT = 12
_BAD_WIN_COMPONENT = re.compile(r'[<>:"|?*\x00-\x1f]|[. ]$')
_WIN_DEVICE = re.compile(r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³])", re.I)
_MEDIA_EXTENSIONS = frozenset("mp4 mkv mov webm avi ts m2ts mts m4v flv m4a mp3 flac opus ogg oga ogv wav mka ac3 eac3 dts aac mpg mpeg vob wma wmv asf aif aiff aifc caf amr 3gp 3g2 mxf m4b m4p mp2 rm rmvb ape wv au ra tak tta".split())
INPUT_EXTENSIONS = _MEDIA_EXTENSIONS | IMAGE_INPUT_EXTENSIONS | DOC_INPUT_EXTENSIONS
_PUBLISHED_EXTENSIONS = frozenset(f".{fmt}" for fmt in (*FORMAT_ALIASES, *IMAGE_OUTPUT_FORMATS, *DOC_OUTPUT_FORMATS))

PathInput = Annotated[str, StringConstraints(max_length=1024)]


def _display_text(value: str, limit: int = 512) -> str:
    text = value[:limit]
    return text if text.isascii() else _SURROGATES.sub("?", text)


def _error(exc: CoreError) -> dict[str, str | int]:
    error: dict[str, str | int] = {"code": exc.code, "message": _display_text(str(exc), 4096),
                                  "detail": _display_text(exc.detail[-16384:], 16384)}
    if exc.returncode:
        error["returncode"] = exc.returncode
    return error


def _unexpected() -> CoreError:
    _LOG.exception("桌面工作台发生未处理的错误")
    return CoreError("INTERNAL_ERROR", "处理任务时发生内部错误，请重试。")


def _windows_absolute(raw: str) -> PureWindowsPath:
    path = PureWindowsPath(raw)
    if not re.fullmatch(r"[A-Za-z]:", path.drive) or path.root != "\\":
        raise ValueError("仅支持本地盘的绝对路径，不支持 UNC、设备或相对路径")
    # Validate original components as well as PureWindowsPath's normalized value.
    for part in raw[3:].replace("/", "\\").split("\\"):
        if part and (_BAD_WIN_COMPONENT.search(part) or _WIN_DEVICE.fullmatch(part.split(".", 1)[0].rstrip())):
            raise ValueError("不支持设备名称、备用数据流或其他特殊路径")
    return path


def _local_path(raw: str | Path, *, kind: Literal["file", "directory"], missing_leaf: bool = False) -> Path:
    return _checked_path(raw, kind=kind, missing_leaf=missing_leaf)[0]


def _checked_path(raw: str | Path, *, kind: Literal["file", "directory"], missing_leaf: bool = False,
                  checked_parent: Path | None = None) -> tuple[Path, os.stat_result | None]:
    """Reuse a validated leaf stat. A shared parent is scoped to one tool-pair check."""
    try:
        text = os.fspath(raw)
        if not text or len(text) > 1024 or any(ord(c) < 32 or 0xd800 <= ord(c) <= 0xdfff for c in text):
            raise ValueError("路径为空、过长或包含无效字符")
        if os.name == "nt":
            import ctypes

            windows = _windows_absolute(text)
            if ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(windows.anchor)) not in (2, 3, 5, 6):
                raise ValueError("不支持网络映射盘或其他非本地存储")
            path = Path(windows)
        else:
            path = Path(text)
            if not path.is_absolute() or text.startswith("//") or ".." in path.parts:
                raise ValueError("仅支持本地绝对路径")
        components = (path,) if checked_parent is not None and path.parent == checked_parent else reversed((path, *path.parents))
        for component in components:
            try:
                info = component.lstat()
            except FileNotFoundError:
                if missing_leaf and component == path:
                    return path, None
                raise
            if (stat.S_ISLNK(info.st_mode)
                    or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 1024)):
                raise ValueError("不支持符号链接、目录联接或其他重解析点")
            expected = stat.S_ISREG if component == path and kind == "file" else stat.S_ISDIR
            if not expected(info.st_mode):
                raise ValueError(f"路径不是{('常规文件' if expected is stat.S_ISREG else '目录')}")
        return path, info
    except (OSError, TypeError, RuntimeError, ValueError) as exc:
        raise CoreError("INVALID_PATH", "请选择有效的本地文件或目录。", detail=str(exc)) from exc


def _input_file(raw: str) -> Path:
    return _input_snapshot(raw)[0]


def _input_snapshot(raw: str) -> tuple[Path, os.stat_result]:
    path, info = _checked_path(raw, kind="file")
    assert info is not None
    ext = path.suffix.lower().lstrip(".")
    if ext not in INPUT_EXTENSIONS:
        raise CoreError("INVALID_INPUT", "请选择受支持的本地音视频、图片或文档文件；不接受脚本、快捷方式或播放列表。")
    return path, info


def _probe_media(raw: str, tools: Tools) -> MediaInfo:
    return _probe_file(_input_file(raw), tools)


def _probe_file(path: Path, tools: Tools) -> MediaInfo:
    if is_image_path(path):
        return probe_image(path, tools)
    if is_doc_path(path):
        return probe_doc(path)
    media = probe(path, tools, timeout=_PROBE_TIMEOUT)
    if len(media.streams) > _MAX_TRACKS or len(media.chapters) > _MAX_CHAPTERS:
        raise CoreError("MEDIA_LIMIT", "输入文件的轨道或章节数量超过桌面应用限制。")
    return media


def _fingerprint(info: os.stat_result) -> tuple[int, ...]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _tool_stamps(ffmpeg: Path, ffprobe: Path) -> tuple[tuple[int, ...], tuple[int, ...]]:
    # Validate the entire chain on every verification. The two local executables
    # share an ancestor walk, but each leaf must pass its own reparse/type check.
    first, one = _checked_path(ffmpeg, kind="file")
    _, two = _checked_path(ffprobe, kind="file", checked_parent=first.parent)
    assert one is not None and two is not None
    return _fingerprint(one), _fingerprint(two)


@dataclass
class _Toolchain:
    root: Path
    tools: Tools
    stamps: tuple[tuple[int, ...], tuple[int, ...]]
    caps: Capabilities | None = None

    def verify(self) -> None:
        try:
            if _tool_stamps(Path(self.tools.ffmpeg), Path(self.tools.ffprobe)) == self.stamps:
                return
        except (CoreError, OSError):
            pass
        raise CoreError("TOOLS_CHANGED", "FFmpeg 工具已发生变化，请重新确认工具目录或重启应用。")

    def resolve(self, refresh: bool = False) -> tuple[Tools, Capabilities]:
        self.verify()
        if self.caps is None or refresh:
            caps = capabilities(self.tools)
            self.verify()
            self.caps = caps
        return self.tools, self.caps


def _read_toolchain(folder: str | Path) -> _Toolchain:
    try:
        root = _local_path(folder, kind="directory")
        suffix = ".exe" if os.name == "nt" else ""
        ffmpeg, ffprobe = root / f"ffmpeg{suffix}", root / f"ffprobe{suffix}"
        stamps = _tool_stamps(ffmpeg, ffprobe)
        if os.name != "nt" and not all(os.access(p, os.X_OK) for p in (ffmpeg, ffprobe)):
            raise ValueError("工具缺少执行权限")
        return _Toolchain(root, Tools(str(ffmpeg), str(ffprobe)), stamps)
    except (CoreError, OSError, ValueError) as exc:
        raise CoreError("TOOLS_MISSING", "目录中必须包含一对本地 FFmpeg/ffprobe 可执行文件。",
                        detail=exc.detail if isinstance(exc, CoreError) else str(exc)) from exc


def _startup_tools(folder: str | None) -> _Toolchain | CoreError:
    if folder is not None:
        try:
            return _read_toolchain(folder)
        except CoreError as exc:
            return exc
    for entry in os.get_exec_path():
        try:
            path = Path(entry.strip('"') if os.name == "nt" else entry)
            if not path.is_absolute() or path == Path.cwd():
                continue
            return _read_toolchain(path)
        except CoreError:
            continue
    return CoreError("TOOLS_MISSING", "启动时的本地绝对 PATH 上未找到一对 FFmpeg/ffprobe，请在设置中选用可信工具。")


def _open_explorer(target: Path, is_file: bool) -> None:
    if os.name != "nt":
        raise OSError("仅在 Windows 支持资源管理器")
    import ctypes

    buffer = ctypes.create_unicode_buffer(32768)
    count = ctypes.windll.kernel32.GetSystemWindowsDirectoryW(buffer, len(buffer))
    if not 0 < count < len(buffer):
        raise ctypes.WinError()
    explorer = Path(buffer.value) / "explorer.exe"
    # No PATH lookup, shell invocation, or file-association launch. Quote separately
    # for Explorer's /select, grammar; validated Windows paths cannot contain quotes.
    if is_file:
        args = f'"{explorer}" /select,"{target}"'
    else:
        args = [str(explorer), str(target)]
    subprocess.Popen(args, executable=str(explorer), cwd=explorer.parent, shell=False, stdin=subprocess.DEVNULL)


def _source_dict(media: MediaInfo) -> dict[str, Any]:
    stamp = media.stamp
    return {
        "source": str(media.source),
        "stamp": None if stamp is None else {"size": stamp.size, "mtime_ns": str(stamp.mtime_ns)},
    }


def serialize_media(media: MediaInfo) -> dict[str, Any]:
    def safe_texts(record: dict[str, Any]) -> dict[str, Any]:
        return {key: _display_text(value) if isinstance(value, str) else value for key, value in record.items()}

    return {
        **_source_dict(media),
        "format_names": [_display_text(fmt) for fmt in media.format_names],
        "format_long_name": _display_text(media.format_long_name) if media.format_long_name else None,
        "duration": media.duration,
        "bit_rate": media.bit_rate,
        "chapters": [safe_texts(asdict(c)) for c in media.chapters],
        "streams": [safe_texts(stream_fields(s)) for s in media.streams],
        **container_details_fields(media),
    }


def serialize_plan(plan: Plan) -> dict[str, Any]:
    fields = {
        **_source_dict(plan.media),
        "request": request_fields(plan.request),
        "ready": plan.ready,
        "excluded": list(plan.excluded),
        "issues": [asdict(i) for i in plan.issues],
        "outputs": output_fields(plan),
    }
    # Matches cli._plan canonical SHA-256 fingerprint format.
    encoded = json.dumps({"v": 1, **fields}, ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(",", ":"))
    return {**fields, "plan_id": hashlib.sha256(encoded.encode("ascii")).hexdigest(), **estimate_fields(plan)}


class ToolsConfigPayload(BaseModel):
    tools_dir: PathInput | None = None


class RequestPayload(BaseModel):
    mode: Literal["remux", "extract", "transcode"]
    target: Annotated[str, StringConstraints(max_length=24)] = "auto"
    indices: list[Annotated[int, Field(ge=0, le=2**31 - 1, strict=True)]] | None = Field(default=None, max_length=_MAX_TRACKS)
    encode_audio: bool = False
    video_codec: Annotated[str, StringConstraints(max_length=24)] | None = None
    video_acceleration: Literal["auto", "cpu", "nvenc", "qsv", "amf"] | None = None
    audio_sample_rate: int | None = Field(default=None, strict=True, gt=0, le=768000)
    audio_bitrate_kbps: int | None = Field(default=None, strict=True, gt=0, le=1536)
    audio_channels: int | None = Field(default=None, strict=True, ge=1, le=2)
    video_rate_mode: Literal["smart", "source", "vbr", "cbr", "size", "quality"] | None = None
    video_bitrate_kbps: int | None = Field(default=None, strict=True, ge=10, le=1_000_000)
    video_target_bytes: int | None = Field(default=None, strict=True, gt=0, le=2**63 - 1)
    video_quality: int | None = Field(default=None, strict=True, ge=1, le=51)
    video_preset: Literal["fast", "balanced", "quality"] | None = None
    video_width: int | None = Field(default=None, strict=True, ge=64, le=8192)
    video_height: int | None = Field(default=None, strict=True, ge=64, le=8192)
    video_fps: float | None = Field(default=None, strict=True, ge=1, le=240, allow_inf_nan=False)
    video_threads: int | None = Field(default=None, strict=True, ge=1, le=64)
    video_segments: int | None = Field(default=None, strict=True, ge=2, le=8)
    video_cpu_auto: bool | None = Field(default=None, strict=True)


class PlanPayload(BaseModel):
    path: PathInput
    request: RequestPayload


class DemoPlanPayload(BaseModel):
    request: RequestPayload


class JobItemPayload(BaseModel):
    item_id: Annotated[str, StringConstraints(min_length=1, max_length=128)]
    path: PathInput
    request: RequestPayload
    expect_plan: Annotated[str, StringConstraints(max_length=64)] | None = None


class ResourceSettings(BaseModel):
    """Execution policy snapshotted per batch, independent of output and resume identity."""
    model_config = ConfigDict(frozen=True, extra="forbid")
    priority: Literal["idle", "below_normal", "normal", "above_normal"] = "normal"
    cpu_limit: int = Field(0, ge=0, le=100, strict=True)
    gpu_threshold: int = Field(GPU_THRESHOLD, ge=1, le=100, strict=True)
    gpu_parallel: int = Field(MAX_GPU_PARALLEL, ge=1, le=MAX_GPU_PARALLEL, strict=True)
    max_parallel: int = Field(DEFAULT_PARALLEL, ge=1, le=MAX_PARALLEL, strict=True)


class StartJobPayload(BaseModel):
    resources: ResourceSettings = Field(default_factory=ResourceSettings)
    items: list[JobItemPayload] = Field(min_length=1, max_length=MAX_BATCH)
    out_dir: PathInput | None = None
    source_folder: bool = Field(default=False, strict=True)
    overwrite_source: bool = Field(default=False, strict=True)


class OpenPathPayload(BaseModel):
    path: PathInput


class _JobState:
    def __init__(self) -> None:
        self.cancel = threading.Event()
        self.finished = threading.Event()
        self.finished_at: float | None = None
        self.lock = threading.Lock()
        self.last_activity = time.monotonic()
        self.stop_error = CoreError("CANCELLED", "任务已取消。")
        self.sequence = 0
        self.durable: list[tuple[int, dict[str, Any]]] = []
        self.progress: deque[tuple[int, dict[str, Any]]] = deque(maxlen=256)

    def watch(self) -> None:
        """Enforce an idle timeout across the batch, never a file duration limit."""
        remaining = _JOB_TIMEOUT
        while not self.finished.wait(remaining):
            with self.lock:
                if self.finished.is_set() or self.cancel.is_set():
                    return
                remaining = _JOB_TIMEOUT - (time.monotonic() - self.last_activity)
                if remaining <= 0:
                    self.stop_error = CoreError("JOB_TIMEOUT", "连续两小时未检测到转换进度，已停止本批任务。请检查磁盘和转换工具后重试。")
                    self.cancel.set()
                    return

    def _push(self, payload: dict[str, Any], *, progress: bool = False) -> None:
        # The worker hands off a fresh event. Keep it in memory without a text round trip.
        self.sequence += 1
        (self.progress if progress else self.durable).append((self.sequence, payload))

    def push(self, payload: dict[str, Any], *, progress: bool = False, advanced: bool = False) -> None:
        with self.lock:
            if advanced:
                self.last_activity = time.monotonic()
            self._push(payload, progress=progress)

    def finish(self) -> None:
        with self.lock:
            cancelled = self.cancel.is_set() and self.stop_error.code == "CANCELLED"
            self._push({"type": "job_done", "cancelled": cancelled})
            self.finished_at = time.monotonic()
            self.finished.set()

    def request_cancel(self) -> None:
        with self.lock:
            if self.finished_at is None:
                self.cancel.set()

    def snapshot(self, after: int, *, consume: bool = False) -> tuple[list[tuple[int, dict[str, Any]]], bool]:
        with self.lock:
            finished = self.finished_at is not None
            if after >= self.sequence:
                return [], finished
            # Both histories are append-only in sequence order. A poll needs just
            # their new tails, even if old progress frames have been evicted.
            batch = []
            for history in (self.durable, self.progress):
                for entry in reversed(history):
                    if entry[0] <= after:
                        break
                    batch.append(entry)
            if consume:
                # The desktop is the sole reader and keeps its own per-file state.
                # Move events out of storage so old plans don't accumulate across jobs.
                self.durable.clear()
                self.progress.clear()
        batch.sort()
        if consume:
            return batch, finished
        # The UI can update its local state without changing a later snapshot.
        return [(seq, deepcopy(payload)) for seq, payload in batch], finished


def _demo_media() -> MediaInfo:
    """Offline demonstration fixture — clearly marked in the UI and never executed."""
    return parse_probe(
        {
            "format": {"format_name": "matroska,webm", "duration": "184.5", "bit_rate": "9780000"},
            "streams": [
                {"index": 0, "codec_type": "video", "codec_name": "h264", "width": 1920, "height": 1080,
                 "avg_frame_rate": "30/1", "bit_rate": "6500000", "disposition": {"default": 1}},
                {"index": 2, "codec_type": "audio", "codec_name": "aac", "channels": 2, "sample_rate": "48000",
                 "channel_layout": "stereo", "tags": {"language": "zho", "title": "国语配音"}},
                {"index": 5, "codec_type": "audio", "codec_name": "flac", "channels": 6, "sample_rate": "48000",
                 "channel_layout": "5.1(side)", "tags": {"language": "eng", "title": "英语原声无损"}},
                {"index": 7, "codec_type": "subtitle", "codec_name": "ass", "tags": {"language": "zho", "title": "双语特效字幕"}},
                {"index": 9, "codec_type": "video", "codec_name": "mjpeg", "width": 600, "height": 600,
                 "disposition": {"attached_pic": 1}},
            ],
            "chapters": [
                {"start_time": "0.0", "end_time": "62.0", "tags": {"title": "序幕"}},
                {"start_time": "62.0", "end_time": "184.5", "tags": {"title": "正片"}},
            ],
        },
        Path("示例样片_双语多轨.mkv"),
    )


class ExplorerPreference(BaseModel):
    enabled: bool = Field(strict=True)


class WorkbenchError(Exception):
    """A service failure that a caller can report directly to the user."""


def _preview_cost(media: MediaInfo) -> int:
    # A large title can otherwise retain most of a 4 MiB ffprobe response.
    chars = sum(len(name) + 64 for name in media.format_names) + len(media.format_long_name or "")
    chars += sum(len(chapter.title or "") for chapter in media.chapters)
    for stream in media.streams:
        chars += sum(len(value) for value in vars(stream).values() if isinstance(value, str))
        chars += sum(len(flag) + 64 for flag in stream.dispositions)
    return 1 + len(media.streams) + len(media.chapters) + chars // 512


@dataclass(frozen=True, slots=True)
class _CachedPreview:
    signature: tuple
    expires: float
    media: MediaInfo
    cost: int


class WorkbenchService:
    """Thread-safe workbench used directly by the Qt controller."""

    def __init__(
        self,
        *,
        initial_tools_dir: str | None = None,
        confirm_tools_fn: Callable[[Path], bool] | None = None,
        explorer_menu: ExplorerMenu | None = None,
    ) -> None:
        self._jobs_lock = threading.Lock()
        self._jobs: dict[str, _JobState] = {}
        self._stopping = False
        self._open_paths: OrderedDict[Path, bool] = OrderedDict()
        self._probe_slots = threading.BoundedSemaphore(2)
        self._tools_lock = threading.Lock()
        self._preview_lock = threading.Lock()
        self._preview_cache: OrderedDict[Path, _CachedPreview] = OrderedDict()
        self._preview_cost = 0
        bundled_ff = bundled_ffmpeg_dir()
        self._default_dir = (
            (str(bundled_ff) if bundled_ff is not None else None)
            or (os.environ.get("FORMAT_FACTORY_FFMPEG_DIR") or None)
        )
        self._default_chain = _startup_tools(self._default_dir)
        self._configured = initial_tools_dir if initial_tools_dir is not None else self._default_dir
        self._chain = _startup_tools(initial_tools_dir) if initial_tools_dir is not None else self._default_chain
        self._confirm_tools = confirm_tools_fn
        self._explorer_menu = explorer_menu

    def cancel_jobs(self) -> list[_JobState]:
        with self._jobs_lock:
            self._stopping = True
            active = [job for job in self._jobs.values() if not job.finished.is_set()]
            for job in active:
                job.request_cancel()
            return active

    def get_explorer_menu(self) -> dict[str, Any]:
        if self._explorer_menu is None:
            return {"available": False, "enabled": False, "needs_repair": False}
        try:
            return self._explorer_menu.status()
        except OSError as exc:
            raise WorkbenchError("无法读取当前用户的右键菜单设置。") from exc

    def set_explorer_menu(self, payload: ExplorerPreference) -> dict[str, Any]:
        if self._explorer_menu is None:
            raise WorkbenchError("仅 Windows 桌面窗口可以设置资源管理器菜单。")
        try:
            return self._explorer_menu.apply(payload.enabled)
        except CoreError as exc:
            raise WorkbenchError(str(exc)) from exc

    @staticmethod
    def _load_chain(candidate: _Toolchain | CoreError, *, refresh: bool = False) -> tuple[_Toolchain, Tools, Capabilities]:
        if isinstance(candidate, CoreError):
            raise CoreError(candidate.code, str(candidate), detail=candidate.detail, returncode=candidate.returncode)
        tools, caps = candidate.resolve(refresh)
        return candidate, tools, caps

    def _resolve_tools(self) -> tuple[_Toolchain, Tools, Capabilities]:
        if not self._tools_lock.acquire(blocking=False):
            raise CoreError("TOOLS_BUSY", "工具设置或能力探测正在进行，请稍后重试。")
        try:
            return self._load_chain(self._chain)
        finally:
            self._tools_lock.release()

    def _preview_media(self, raw: str, selected: _Toolchain, tools: Tools) -> MediaInfo:
        # This cache is only for previews. Job execution still probes the actual file again.
        path, info = _input_snapshot(raw)
        before = _fingerprint(info)
        signature = tools, getattr(selected, "stamps", None), before
        with self._preview_lock:
            hit = self._preview_cache.get(path)
            if hit is not None and hit.signature == signature and time.monotonic() < hit.expires:
                self._preview_cache.move_to_end(path)
                return hit.media
        media = _probe_file(path, tools)
        if _fingerprint(path.stat()) != before:
            raise CoreError("SOURCE_CHANGED", "源文件在分析期间发生变化，请重新预览。")
        cost = _preview_cost(media)
        with self._preview_lock:
            previous = self._preview_cache.pop(path, None)
            if previous is not None:
                self._preview_cost -= previous.cost
            if cost <= _PREVIEW_BUDGET:
                self._preview_cache[path] = _CachedPreview(signature, time.monotonic() + 30, media, cost)
                self._preview_cost += cost
                while len(self._preview_cache) > MAX_BATCH or self._preview_cost > _PREVIEW_BUDGET:
                    self._preview_cost -= self._preview_cache.popitem(last=False)[1].cost
        return media

    @staticmethod
    def _show_tools(folder: str | None, tools: Tools, caps: Capabilities) -> dict[str, Any]:
        return {"ok": True, "configured_dir": folder, "ffmpeg": tools.ffmpeg, "ffprobe": tools.ffprobe,
                "muxers": sorted(caps.muxers), "encoders": sorted(caps.encoders),
                "hardware_encoders": sorted(caps.hardware_encoders), "engines": engine_summary()}

    @staticmethod
    def _tool_error(folder: str | None, exc: CoreError) -> dict[str, Any]:
        return {"ok": False, "configured_dir": folder, "error": _error(exc)}

    @staticmethod
    def _to_request(req: RequestPayload) -> Request:
        return Request(
            mode=req.mode,
            target=req.target.strip().lower(),
            indices=None if req.indices is None else tuple(req.indices),
            encode_audio=req.encode_audio,
            video_codec=None if req.video_codec is None else req.video_codec.strip().lower(),
            video_acceleration=req.video_acceleration, audio_sample_rate=req.audio_sample_rate,
            audio_bitrate_kbps=req.audio_bitrate_kbps, audio_channels=req.audio_channels,
            **{key: getattr(req, key) for key in VIDEO_REQUEST_FIELDS},
        )

    @staticmethod
    def _plan_for(media: MediaInfo, req: Request, caps: Capabilities) -> Plan:
        kind = media.streams[0].kind if media.streams else ""
        if kind in ("image", "document"):
            if req.video_codec is not None:
                return Plan(media, req, (), (VIDEO_CODEC_MODE_ISSUE,))
            if any(v is not None for v in (req.video_acceleration, req.audio_sample_rate,
                                             req.audio_bitrate_kbps, req.audio_channels)) or video_options_enabled(req):
                return Plan(media, req, (), (Issue("INVALID_OPTION", "图片与文档不支持音视频编码参数。"),))
            return plan_image(media, req) if kind == "image" else plan_doc(media, req)
        return make_plan(media, req, caps)

    @staticmethod
    def _busy_probing() -> CoreError:
        return CoreError("PROBE_BUSY", "当前已有媒体探测请求，请稍后重试。")

    def get_tools(self, *, refresh: bool = False) -> dict[str, Any]:
        if not self._tools_lock.acquire(blocking=False):
            return self._tool_error(self._configured, CoreError("TOOLS_BUSY", "工具设置或能力探测正在进行，请稍后重试。"))
        try:
            _, tools, caps = self._load_chain(self._chain, refresh=refresh)
            return self._show_tools(self._configured, tools, caps)
        except CoreError as exc:
            return self._tool_error(self._configured, exc)
        except Exception:
            return self._tool_error(self._configured, _unexpected())
        finally:
            self._tools_lock.release()

    def set_tools(self, payload: ToolsConfigPayload) -> dict[str, Any]:
        cleaned = (payload.tools_dir or "").strip() or None
        folder = cleaned if cleaned is not None else self._default_dir
        if not self._tools_lock.acquire(blocking=False):
            return self._tool_error(folder, CoreError("TOOLS_BUSY", "工具设置或能力探测正在进行，请稍后重试。"))
        try:
            if cleaned is None:
                candidate = self._default_chain
            else:
                candidate = _read_toolchain(cleaned)
                if self._confirm_tools is None or not self._confirm_tools(candidate.root):
                    raise CoreError("TOOLS_NOT_TRUSTED", "请在桌面设置中确认工具目录后再使用。")
                folder = str(candidate.root)
            _, tools, caps = self._load_chain(candidate)
            self._configured, self._chain = folder, candidate
            return self._show_tools(folder, tools, caps)
        except CoreError as exc:
            return self._tool_error(folder, exc)
        except Exception:
            return self._tool_error(folder, _unexpected())
        finally:
            self._tools_lock.release()

    def build_plan(self, payload: PlanPayload) -> dict[str, Any]:
        if not self._probe_slots.acquire(blocking=False):
            return {"ok": False, "error": _error(self._busy_probing())}
        try:
            # Serialize only the brief toolchain check. Concurrent previews
            # must not see a spurious TOOLS_BUSY from each other's verification.
            with self._preview_lock:
                selected, tools, caps = self._resolve_tools()
            media = self._preview_media(payload.path, selected, tools)
            req = self._to_request(payload.request)
            plan = self._plan_for(media, req, caps)
            return {"ok": True, "media": serialize_media(media), "plan": serialize_plan(plan)}
        except CoreError as exc:
            return {"ok": False, "error": _error(exc)}
        except Exception:
            return {"ok": False, "error": _error(_unexpected())}
        finally:
            self._probe_slots.release()

    def demo_plan(self, payload: DemoPlanPayload) -> dict[str, Any]:
        """Preview planning rules against the built-in multi-track fixture using real or fallback caps."""
        try:
            media = _demo_media()
            try:
                _, _, caps = self._resolve_tools()
            except CoreError:
                caps = Capabilities(
                    frozenset("mp4 mov matroska webm ipod mp3 flac wav opus ogg ac3 eac3 dts gif apng".split()),
                    frozenset(VIDEO_ENCODERS.values()) | frozenset("libopus aac libmp3lame flac pcm_s16le gif apng".split()),
                )
            plan = make_plan(media, self._to_request(payload.request), caps)
            return {"ok": True, "demo": True, "media": serialize_media(media), "plan": serialize_plan(plan)}
        except CoreError as exc:
            return {"ok": False, "error": _error(exc)}
        except Exception:
            return {"ok": False, "error": _error(_unexpected())}

    def _prune_jobs(self) -> None:
        cutoff = time.monotonic() - _JOB_RETENTION
        for job_id, job in list(self._jobs.items()):
            with job.lock:
                if job.finished_at is not None and job.finished_at < cutoff:
                    del self._jobs[job_id]

    def find_job(self, job_id: str) -> _JobState:
        with self._jobs_lock:
            self._prune_jobs()
            job = self._jobs.get(job_id)
        if job is None:
            raise WorkbenchError("找不到对应的批处理任务。")
        return job

    def _remember_published(self, path: Path, directory: Path) -> None:
        if path.parent != directory or path.suffix.lower() not in _PUBLISHED_EXTENSIONS:
            return
        with self._jobs_lock:
            for entry, is_file in ((directory, False), (path, True)):
                self._open_paths[entry] = is_file
                self._open_paths.move_to_end(entry)
            while len(self._open_paths) > _MAX_OPEN_PATHS:
                self._open_paths.popitem(last=False)

    def start_job(self, payload: StartJobPayload, *,
                  checkpoint: Callable[[str, str], None] | None = None) -> dict[str, Any]:
        """Report the first publication and terminal state on each item's worker thread."""
        if len({item.item_id for item in payload.items}) != len(payload.items):
            raise WorkbenchError("同一批次中的 item_id 不得重复。")
        if payload.source_folder and payload.out_dir is not None:
            raise WorkbenchError("原文件夹与自定义目录不能同时选择。")
        if payload.overwrite_source:
            if not payload.source_folder:
                raise WorkbenchError("覆盖原文件时请选择「原文件夹」。")
            if len({os.path.normcase(os.path.normpath(i.path)) for i in payload.items}) != len(payload.items):
                raise WorkbenchError("覆盖原文件时不能重复提交同一文件。")
        job_id, job = uuid.uuid4().hex, _JobState()
        out_dir = payload.out_dir if payload.out_dir and payload.out_dir.strip() else None

        def worker() -> None:
            completed: set[str] = set()

            def record(item: JobItemPayload, state: str) -> None:
                if checkpoint is not None:
                    try:
                        checkpoint(item.item_id, state)
                    except Exception:
                        _LOG.exception("Failed to checkpoint conversion state %s", state)

            def result(item: JobItemPayload, token: str | None, paths: dict[str, None], error: CoreError | None,
                       *, partial: bool = False) -> None:
                # Never downgrade a partial output to a retryable failure. Keep
                # file I/O outside the lock used for UI polling and cancellation.
                if error is None:
                    record(item, "done")
                elif not partial:
                    record(item, "held")
                with job.lock:
                    job.last_activity = time.monotonic()
                    job._push({"type": "result", "item_id": item.item_id, "ok": error is None, "plan_id": token,
                               "published": list(paths), "error": None if error is None else _error(error)})
                    completed.add(item.item_id)

            try:
                threading.Thread(target=job.watch, daemon=True, name="format-job-watchdog").start()
                if job.cancel.is_set():
                    raise job.stop_error
                # Each job re-probes its inputs. Drop committed preview metadata
                # before encoding but keep any unrelated drafts warm.
                with self._preview_lock:
                    for item in payload.items:
                        previous = self._preview_cache.pop(Path(item.path), None)
                        if previous is not None:
                            self._preview_cost -= previous.cost
                            del previous
                explicit_destination = _local_path(out_dir, kind="directory") if out_dir is not None else None
                selected, tools, caps = self._resolve_tools()

                def run_item(item: JobItemPayload) -> None:
                    if job.cancel.is_set():
                        return  # Reported with any undispatched items after all workers finish.
                    published: dict[str, None] = {}
                    partial = False
                    token = None
                    destination = None

                    def mark_published(path: Path, *, provisional: bool = False) -> None:
                        nonlocal partial
                        if not partial:
                            partial = True
                            record(item, "partial")
                        # The Shell may rename the output over the source. Wait
                        # for the final event before exposing its path in that case.
                        if provisional and payload.overwrite_source:
                            return
                        if str(path) in published:
                            return
                        published[str(path)] = None
                        if destination is not None:
                            self._remember_published(path, destination)

                    # Each item has its own clock position. Keep it independent
                    # of the UI history, which can be consumed or evicted.
                    position = (0.0, 0.0, 0, 0, 0)

                    def on_event(e: Event) -> None:
                        nonlocal position
                        if e.kind == "published" and e.path is not None:
                            mark_published(e.path)
                        fields = event_fields(e, preview)
                        if e.kind == "published" and preview.get("estimate"):
                            fields["elapsed_seconds"] = time.monotonic() - began
                        advanced = e.kind in ("started", "published")
                        if e.kind == "started":
                            position = (0.0, 0.0, 0, 0, 0)
                        elif e.kind == "progress":
                            # Repeated CPU telemetry or a changing speed while
                            # FFmpeg is stuck is not forward progress. Reset
                            # counters on a bitrate or compatibility retry.
                            resumed = e.resume or {}
                            current = (e.seconds or 0.0, e.fraction or 0.0, e.output_bytes or 0,
                                       resumed.get("saved", 0), resumed.get("reused", 0))
                            advanced = any(new > old for new, old in zip(current, position))
                            position = current
                        job.push({"type": "event", "item_id": item.item_id, "event": fields},
                                 progress=e.kind == "progress", advanced=advanced)

                    try:
                        if item.expect_plan is None or not re.fullmatch(r"[0-9a-f]{64}", item.expect_plan):
                            raise CoreError("PLAN_REQUIRED", "必须先预览并确认此项目的转换计划。")
                        selected.verify()
                        with ExitStack() as resources:
                            # Overlap load measurement with the mandatory fresh source probe.
                            sampler = CpuSampler() if item.request.video_cpu_auto else None
                            if sampler is not None:
                                resources.callback(sampler.close)
                            decoded = None
                            if is_image_path(item.path):
                                # Re-probe at execution time, retaining only this job's pixels.
                                source = _input_file(item.path)
                                decoded = resources.enter_context(open_image_source(source, tools))
                                media = decoded.media
                            else:
                                media = _probe_media(item.path, tools)
                            req = self._to_request(item.request)
                            kind = media.streams[0].kind if media.streams else ""
                            plan = self._plan_for(media, req, caps)
                            preview = serialize_plan(plan)
                            token = preview["plan_id"]
                            job.push({"type": "plan", "item_id": item.item_id, "plan": preview})
                            if job.cancel.is_set():
                                raise CoreError("CANCELLED", "任务已取消。")
                            if token != item.expect_plan:
                                raise CoreError("PLAN_CHANGED", "当前计划与预览不一致，请重新确认。")
                            if not plan.ready:
                                raise CoreError("PLAN_BLOCKED", "转换计划未通过检查，请查看阻塞原因。")
                            if payload.source_folder:
                                destination = _local_path(media.source.parent, kind="directory")
                            elif explicit_destination is not None:
                                destination = _local_path(explicit_destination, kind="directory")
                            else:
                                destination = _local_path(media.source.parent / "已转换", kind="directory", missing_leaf=True)
                            selected.verify()
                            if job.cancel.is_set():
                                raise CoreError("CANCELLED", "任务已取消。")
                            began = time.monotonic()
                            if checkpoint is not None:
                                resources.enter_context(observe_publications(
                                    lambda path: mark_published(path, provisional=True)))
                            if decoded is not None or kind == "document":
                                replacement = SourceReplacement(plan, destination) if payload.overwrite_source else None
                                on_event(Event("started", 0))
                                paths = (convert_decoded_image(plan, decoded, destination) if decoded is not None
                                         else convert_doc(plan, destination))
                                resources.close()  # Release source handles before the Windows Shell move.
                                for out_idx, path in enumerate(paths):
                                    notice = None
                                    if replacement:
                                        if len(paths) == 1:
                                            path, notice = replacement.commit(path, job.cancel)
                                        else:
                                            notice = "生成了多个文件，已保留原文件。"
                                    on_event(Event("published", out_idx, fraction=1.0, path=path, source_notice=notice))
                            else:
                                runtime = {"cpu_load": sampler.read(job.cancel)} if sampler else {}
                                if resource_job is not None:
                                    runtime["resource_job"] = resource_job
                                if payload.overwrite_source:
                                    runtime["overwrite_source"] = True
                                for path in run_plan(plan, tools, destination, on_event=on_event,
                                                     cancel=job.cancel, **runtime):
                                    mark_published(path)
                        result(item, token, published, None)
                    except CoreError as exc:
                        for path in exc.published:
                            mark_published(path)
                        if exc.code == "CANCELLED":
                            job.request_cancel()
                        result(item, token, published, job.stop_error if job.cancel.is_set() else exc, partial=partial)
                    except Exception:
                        error = _unexpected()
                        result(item, token, published, job.stop_error if job.cancel.is_set() else error, partial=partial)

                limits = payload.resources
                cpu_limit = limits.cpu_limit if limits.cpu_limit < 100 else 0
                guard = nullcontext()
                if (cpu_limit or limits.priority != "normal") and any(
                        not is_image_path(i.path) and not is_doc_path(i.path) for i in payload.items):
                    from .resource_job import ResourceJob
                    guard = ResourceJob(cpu_limit, limits.priority)
                # Every FFmpeg child in the batch shares one Windows CPU quota.
                with guard as resource_job:
                    run_batch(payload.items, run_item,
                              lambda item: workload(item.path, self._to_request(item.request), caps), job.cancel,
                              max_parallel=limits.max_parallel, gpu_threshold=limits.gpu_threshold,
                              gpu_parallel=limits.gpu_parallel)
                if job.cancel.is_set():
                    raise job.stop_error
            except Exception as exc:
                error = exc if isinstance(exc, CoreError) else _unexpected()
                for item in payload.items:
                    if item.item_id not in completed:
                        result(item, None, {}, job.stop_error if job.cancel.is_set() else error)
            finally:
                job.finish()

        with self._jobs_lock:
            self._prune_jobs()
            if self._stopping or any(not active.finished.is_set() for active in self._jobs.values()):
                raise WorkbenchError("已有批处理正在运行，或应用正在退出。")
            if len(self._jobs) >= _MAX_JOBS:
                del self._jobs[next(iter(self._jobs))]
            self._jobs[job_id] = job
            try:
                threading.Thread(target=worker, daemon=True, name=f"format-job-{job_id[:8]}").start()
            except RuntimeError as exc:
                del self._jobs[job_id]
                raise WorkbenchError("无法启动批处理任务。") from exc
        return {"ok": True, "job_id": job_id}

    def snapshot_job(self, job_id: str, after: int = 0, *, consume: bool = False) -> tuple[list[tuple[int, dict[str, Any]]], bool]:
        """Get a replayable copy, or transfer pending events to the sole desktop consumer."""
        return self.find_job(job_id).snapshot(after, consume=consume)

    def cancel_job(self, job_id: str) -> dict[str, Any]:
        self.find_job(job_id).request_cancel()
        return {"ok": True, "job_id": job_id}

    def open_path(self, payload: OpenPathPayload) -> dict[str, Any]:
        target = Path(payload.path)
        with self._jobs_lock:
            is_file = self._open_paths.get(target)
        if is_file is None:
            return {"ok": False, "error": _error(CoreError("OPEN_NOT_ALLOWED", "只允许定位本次会话发布的文件或其输出目录。"))}
        try:
            target = _local_path(payload.path, kind="file" if is_file else "directory")
            _open_explorer(target, is_file)
            return {"ok": True}
        except CoreError as exc:
            return {"ok": False, "error": _error(exc)}
        except OSError as exc:
            return {"ok": False, "error": _error(CoreError("OPEN_FAILED", "无法在资源管理器中打开路径。", detail=str(exc)))}


def create_workbench(
    *,
    initial_tools_dir: str | None = None,
    confirm_tools_fn: Callable[[Path], bool] | None = None,
    explorer_menu: ExplorerMenu | None = None,
) -> WorkbenchService:
    return WorkbenchService(
        initial_tools_dir=initial_tools_dir,
        confirm_tools_fn=confirm_tools_fn,
        explorer_menu=explorer_menu,
    )
