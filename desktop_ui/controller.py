"""Native UI state and threaded access to the in-process workbench."""
from __future__ import annotations

import time
from collections import OrderedDict
from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from PySide6.QtCore import QObject, QSettings, QTimer, Qt, Signal, Slot

from format_core.doc_core import DOC_INPUT_EXTENSIONS
from format_core.image_core import IMAGE_INPUT_EXTENSIONS
from format_core.model import CoreError
from format_core.workbench import (MAX_BATCH, DemoPlanPayload, JobItemPayload, OpenPathPayload,
                                   PlanPayload, RequestPayload,
                                   ResourceSettings, StartJobPayload, ToolsConfigPayload, create_workbench)
from .failures import failure_hint
from .i18n import message, tr
from .recovery import PendingVideo, Recovery, path_key
from .session import QueueSession

MEDIA_TARGETS = ("mp4", "mkv", "mov", "webm")
ANIM_TARGETS = ("gif", "apng")
AUDIO_TARGETS = ("mp3", "m4a", "flac", "wav")
EXTRACT_TARGETS = ("auto", "m4a", "mp3", "flac", "opus", "ogg", "wav", "mka", "ac3", "eac3", "dts")
IMAGE_TARGETS = ("jpg", "png", "webp", "bmp", "pdf")
DOC_TARGETS = {
    "pdf": ("png", "jpg"), "docx": ("txt", "md", "pdf", "odt", "rtf"),
    "doc": ("docx", "pdf", "odt", "rtf"), "odt": ("docx", "pdf", "rtf"),
    "rtf": ("docx", "pdf", "odt"), "xlsx": ("csv",), "csv": ("xlsx",),
}
STATUS = {"probing": "分析中", "ready": "就绪", "blocked": "需调整", "running": "处理中",
          "done": "已完成", "error": "失败", "cancelled": "已取消"}
MAX_FILES = MAX_BATCH
_PREVIEW_WORKERS = 2  # Matches WorkbenchService's media probe slots.


def request_for(mode: str, target: str | None = None) -> dict[str, Any]:
    target = target or ("auto" if mode == "extract" else "mp4")
    video = mode == "transcode" and target in MEDIA_TARGETS
    return {"mode": mode, "target": target, "indices": None, "encode_audio": False, "video_codec": None,
            "video_rate_mode": "smart" if video else None,
            "video_acceleration": "auto" if video else None,
            "audio_sample_rate": None, "audio_channels": None, "audio_bitrate_kbps": None}


def audio_only(request: dict) -> bool:
    return request["mode"] == "extract" or (request["mode"] == "transcode" and request["target"] in AUDIO_TARGETS)


@dataclass(slots=True)
class Item:
    path: str
    is_demo: bool = False
    id: str = field(default_factory=lambda: uuid4().hex)
    request: dict = field(init=False)
    status: str = "probing"
    revision: int = 0
    media: dict | None = None
    plan: dict | None = None
    error: dict | None = None
    progress: dict | None = None
    published: list[str] = field(default_factory=list)
    source_notice: str = ""
    video_expanded: bool = False
    restored_plan_id: str | None = None
    priority: bool = False
    review: str | None = None
    _key_path: str | None = field(init=False, repr=False, default=None, compare=False)
    _key: str = field(init=False, repr=False, default="", compare=False)

    def __post_init__(self) -> None:
        ext = self.ext
        self.request = (request_for("transcode", "png") if not self.is_demo and ext in IMAGE_INPUT_EXTENSIONS else
                        request_for("transcode", DOC_TARGETS[ext][0]) if not self.is_demo and ext in DOC_INPUT_EXTENSIONS else
                        request_for("extract"))

    @property
    def queue_key(self) -> str:
        if self._key_path != self.path:
            self._key_path, self._key = self.path, path_key(self.path)
        return self._key

    @property
    def name(self) -> str:
        return tr("双语样片.mkv") if self.is_demo else Path(self.path).name

    @property
    def ext(self) -> str:
        return Path(self.path).suffix.lower().lstrip(".")

    @property
    def kind(self) -> str:
        if self.media and self.media["streams"]:
            return self.media["streams"][0]["kind"]
        if self.ext in IMAGE_INPUT_EXTENSIONS:
            return "image"
        if self.ext in DOC_INPUT_EXTENSIONS:
            return "document"
        return "unknown"

    @property
    def streams(self) -> list[dict]:
        return self.media["streams"] if self.media else []

    @property
    def indices(self) -> list[int]:
        chosen = self.request["indices"]
        return chosen if chosen is not None else [s["index"] for s in self.streams
                                                  if not audio_only(self.request) or s["kind"] == "audio"]

    @property
    def ready(self) -> bool:
        return not self.is_demo and self.status == "ready" and bool(self.plan and self.plan["ready"])

    @property
    def replaceable(self) -> bool:
        plan = self.plan or {}
        first = self.streams[0] if self.streams else {}
        return (not self.is_demo and bool(first) and bool(plan.get("ready")) and len(plan.get("outputs", [])) == 1
                and not plan.get("excluded") and self.request["mode"] != "extract"
                and not (self.kind == "document" and first.get("codec") == "pdf")
                and not (self.kind == "image" and "animated" in (first.get("dispositions") or ())))

    @property
    def music(self) -> bool:
        return any(s["kind"] == "audio" for s in self.streams) and not any(
            s["kind"] == "video" and not s.get("attached_pic") for s in self.streams)

    @property
    def category(self) -> str | None:
        if not self.streams:
            return None
        if self.kind == "document":
            return "document-" + self.ext
        if self.kind == "image":
            return "image"
        if any(s["kind"] == "video" and not s.get("attached_pic") for s in self.streams):
            return "video"
        return "audio" if self.music else None

    @property
    def targets(self) -> tuple[str, ...]:
        if self.kind == "image":
            return IMAGE_TARGETS
        if self.kind == "document":
            return DOC_TARGETS.get(self.ext, ("pdf",))
        mode = self.request["mode"]
        if self.music and mode == "transcode" and self.request["target"] in AUDIO_TARGETS:
            return AUDIO_TARGETS
        return EXTRACT_TARGETS if mode == "extract" else MEDIA_TARGETS if mode == "remux" else MEDIA_TARGETS + ANIM_TARGETS + AUDIO_TARGETS


class WorkbenchController(QObject):
    changed = Signal()
    progress_changed = Signal()
    message = Signal(str, str)
    tools_finished = Signal(object)
    _answer = Signal(object, object)

    def __init__(self, *, tools_dir: str | None = None, explorer_menu=None,
                 settings: QSettings | None = None, parent=None) -> None:
        super().__init__(parent)
        self._approved_tools: Path | None = None
        self.service = create_workbench(initial_tools_dir=tools_dir, explorer_menu=explorer_menu,
                                        confirm_tools_fn=lambda directory: directory == self._approved_tools)
        self.items: OrderedDict[str, Item] = OrderedDict()
        self.selected_id: str | None = None
        self.out_dir: str | None = None
        self.source_folder = False
        self.tools: dict | None = None
        self.tools_busy = False
        self.active = False
        self.cancelling = False
        self.job_id: str | None = None
        self._cursor = 0
        self._active_ids: set[str] = set()
        self._result_ids: set[str] = set()
        self.recovery = Recovery(settings)
        self.session = (QueueSession(Path(settings.fileName()).parent)
                        if settings and settings.format() == QSettings.Format.IniFormat else None)
        self.recovery_prompt = self._session_warned = False
        self._submitted: dict[str, str] = {}
        self.interrupted: dict[str, str] = {}
        self._resume_destination: tuple[str | None, bool] | None = None
        self.resources = ResourceSettings()
        self._recorded: dict[str, PendingVideo] = {}
        self._settled_videos: list[PendingVideo] = []
        self._waiting: OrderedDict[str, str] = OrderedDict()
        self._needs_plan: OrderedDict[str, None] = OrderedDict()
        self._planning: dict[str, Item] = {}
        self._after_plans = None
        self._closing = False
        self._executor = ThreadPoolExecutor(max_workers=_PREVIEW_WORKERS, thread_name_prefix="easyformat-ui")
        self._answer.connect(self._receive, Qt.ConnectionType.QueuedConnection)
        # Coalesce background previews without delaying the selected file or the last result.
        self._plan_updates = QTimer(self, interval=33, singleShot=True)
        self._plan_updates.timeout.connect(self.changed.emit)
        self.changed.connect(self._plan_updates.stop)
        self._save_selection = QTimer(self, interval=300, singleShot=True)
        self._save_selection.timeout.connect(self._save_edit)
        self._poll = QTimer(self, interval=100)
        self._poll.timeout.connect(self._poll_job)

    def _queue_row(self, item: Item) -> dict:
        plan = self._submitted.get(item.id)
        if plan and not self.cancelling:
            state = "active"
        elif item.status == "done":
            state = "done"
        elif item.published or item.review == "partial":
            state = "partial"
        elif item.review or item.status in ("cancelled", "error") or plan:
            state = "held"
        else:
            state = "draft"
        return dict(id=item.id, path=item.path, request=item.request, priority=item.priority, state=state, plan=plan)

    def _save_edit(self, item: Item | None = None, *, remove: str | None = None) -> None:
        if not self.session or self._closing or self.recovery_prompt:
            return
        self._save_selection.stop()
        if not self.session.edit(self.selected_id, self.destination,
                                 change=self._queue_row(item) if item else None, remove=remove):
            self._save_session()

    def _save_session(self, *, begin=False) -> None:
        """Persist structural changes. Progress never rewrites the queue."""
        if self.session is None or self._closing or self.recovery_prompt:
            return
        self._save_selection.stop()
        rows = [self._queue_row(item) for item in self.items.values() if not item.is_demo]
        # Files opened while revalidating a restored queue are new drafts.
        # Preserve the original plan only for the interrupted, unchanged rows.
        if self.resuming and self.destination == self._resume_destination:
            for row in rows:
                if row["state"] == "draft" and row["id"] in self.interrupted:
                    row.update(state="checking", plan=self.interrupted[row["id"]])
        for path in self._waiting.values():
            item = Item(path)
            rows.append(dict(id=item.id, path=path, request=item.request))
        if not self.session.save(rows, self.selected_id, self.destination, begin=begin):
            self._warn_session()

    def _warn_session(self) -> None:
        if not self._session_warned:
            self._session_warned = True
            self.message.emit("warn", tr("无法保存队列。请检查磁盘空间和用户目录权限，意外退出后可能无法恢复最新进度。"))

    def restore_session(self) -> bool:
        """Load rows before accepting launch files. No tools, media or outputs are opened here."""
        if not self.session or self.items:
            return False
        try:
            snapshot = self.session.load()
        except (CoreError, OSError, ValueError, RecursionError, OverflowError):
            self.message.emit("warn", tr("上次的队列记录不完整或无法读取。已跳过自动恢复，原文件和成品不受影响。"))
            return False
        if snapshot is None:
            return False
        self.out_dir, self.source_folder = snapshot.out_dir, snapshot.source_folder
        completed = {}
        for row in snapshot.rows:
            item = Item(row.path, id=row.id, priority=row.priority)
            req = row.request
            item.request = {**request_for(req.mode, req.target), **req.model_dump(exclude_unset=True)}
            self.items[item.id] = item
            if row.state == "done":
                item.status = "done"
                completed[path_key(item.path)] = row.plan
            elif row.state in ("partial", "held") or (row.state == "active" and not row.plan):
                item.status, item.review = "blocked", "partial" if row.state == "partial" else "held"
            else:
                if row.state == "active":
                    item.restored_plan_id = row.plan
                    self.interrupted[item.id] = row.plan
                self._request_plan(item)
        # A process can exit after the worker writes completion but before the next Qt timer.
        self.recovery.forget([r for r in self.recovery.records if r.destination == self.destination
                              and completed.get(path_key(r.path)) == r.plan_id])
        self.selected_id = snapshot.selected if snapshot.selected in self.items else next(iter(self.items))
        self.recovery_prompt = True
        self.changed.emit()
        return True

    def decide_recovery(self, choice: str) -> None:
        if not self.recovery_prompt:
            return
        self.recovery_prompt = False
        if choice == "discard":
            self.items.clear()
            self._needs_plan.clear()
            self.interrupted.clear()
            self.out_dir, self.source_folder, self.selected_id = None, False, None
            self._save_session()
        elif choice == "continue" and self.interrupted:
            self._resume_destination = self.destination
        self.changed.emit()

    @property
    def resuming(self) -> bool:
        return self._resume_destination is not None

    def _continue_recovered(self) -> None:
        if self._resume_destination is None or self.analyzing or self.tools_busy or self.active or self._closing:
            return
        destination, self._resume_destination = self._resume_destination, None
        eligible = {item.id for item in self.ready if item.id in self.interrupted and
                    item.plan.get("plan_id") == self.interrupted[item.id]}
        if self.destination != destination or not eligible or not (self.tools and self.tools.get("ok")):
            self.changed.emit()
            self.message.emit("warn", tr("未能继续上次的转换。请检查源文件、输出位置和引擎状态，再手动开始。"))
            return
        if len(eligible) < len(self.interrupted):
            self.message.emit("warn", tr("已跳过 {count} 项未通过核验的任务，请在队列中查看原因。",
                                         count=len(self.interrupted) - len(eligible)))
        self.start(only=eligible)

    @property
    def selected(self) -> Item | None:
        return self.items.get(self.selected_id) or next(iter(self.items.values()), None)

    @property
    def ready(self) -> list[Item]:
        return [item for item in self.items.values() if item.ready]

    @property
    def cancelled_videos(self) -> list[Item]:
        # Never silently re-run cancelled items alongside newly added files.
        return [i for i in self.items.values() if i.status == "cancelled" and (i.plan or {}).get("ready")
                and i.request["mode"] == "transcode" and i.request["target"] in MEDIA_TARGETS
                and not i.music and not i.is_demo]

    @property
    def destination(self) -> tuple[str | None, bool]:
        return self.out_dir, self.source_folder

    @property
    def start_items(self) -> list[Item]:
        # Stable ordering within each group, without reordering the visible queue.
        return sorted(self.ready or self.cancelled_videos, key=lambda item: not item.priority)

    @property
    def batch_progress(self) -> tuple[int, int]:
        return len(self._result_ids), len(self._active_ids)

    @property
    def analyzing(self) -> bool:
        return bool(self._planning or self._needs_plan)

    @property
    def can_overwrite(self) -> bool:
        if not self.source_folder or self.active:
            return False
        items = self.start_items
        return bool(items) and all(item.replaceable for item in items)

    @property
    def pending_videos(self) -> list[PendingVideo]:
        if self.active or not self.recovery.records:
            return []
        queued = {i.queue_key: i for i in self.items.values() if not i.is_demo}
        pending = []
        for record in self.recovery.records:
            item = queued.get(record.key[0])
            if (item is None or item.status in ("error", "cancelled") or self.destination != record.destination
                    or item.request != record.request_data):
                pending.append(record)
        # An output folder is shared by all items. Only restore compatible
        # groups, leaving any other groups to be restored separately.
        if pending:
            directory = next((r.destination for r in pending if r.destination == self.destination), pending[0].destination)
            return [r for r in pending if r.destination == directory]
        return []

    def restore_videos(self) -> None:
        if self.active or self.tools_busy or self._closing or self.tools is None:
            return
        pending = self.pending_videos
        if not pending:
            return
        queued = {i.queue_key: i for i in self.items.values() if not i.is_demo}
        directory = pending[0].destination
        if self.destination != directory and (queued or self._waiting or self.destination != (None, False)):
            self.message.emit("warn", tr("请先将输出位置切换到原目录，再恢复任务。当前队列未更改。"))
            return
        restored = []
        for record in pending:
            key = path_key(record.path)
            req = {**request_for("transcode", record.request.target), **record.request.model_dump(exclude_unset=True)}
            item = queued.get(key)
            if key in self._waiting:
                continue
            if item is not None:
                if item.status not in ("error", "cancelled") or item.request != req:
                    continue
            else:
                if len(queued) + len(self._waiting) >= MAX_FILES:
                    continue
                item = Item(record.path)
                self.items[item.id] = queued[key] = item
                item.request = req
            item.restored_plan_id = record.plan_id
            self._request_plan(item)
            restored.append(item.id)
        if restored:
            self.out_dir, self.source_folder = directory
            self.selected_id = restored[0]
            self._save_session()
            self.changed.emit()
            self._pump_plans()
        if len(restored) != len(pending):
            self.message.emit("warn", tr("同名路径已在队列中或队列已满。请移除冲突项，再恢复其余任务。"))
        else:
            self.message.emit("info", tr("已恢复原设置和输出位置。请核对预览，确认后再开始转换。")
                              + (tr("如需覆盖原文件，请重新勾选。") if self.source_folder else ""))

    def dismiss_videos(self) -> None:
        if not self.active:
            if not self.recovery.forget(self.pending_videos):
                self.message.emit("warn", tr("无法更新本机恢复记录。"))
            self.changed.emit()

    def _remember_videos(self, payload: StartJobPayload) -> None:
        self._recorded = {
            task.item_id: PendingVideo(path=task.path, out_dir=payload.out_dir, source_folder=payload.source_folder,
                                       request=task.request,
                                       plan_id=task.expect_plan)
            for task in payload.items if task.request.mode == "transcode" and task.request.target in MEDIA_TARGETS
            and not self.items[task.item_id].music
        }
        if not self.recovery.remember(list(self._recorded.values())):
            self.message.emit("warn", tr("无法保存任务设置。重启后请手动选择原文件、设置和输出位置。"))

    def _forget_successes(self, events) -> None:
        completed = []
        for _, event in events:
            if ((event["type"] == "result" and event["ok"]) or
                    (event["type"] == "event" and event["event"]["kind"] == "published")):
                # A video conversion publishes one complete file per request.
                if record := self._recorded.pop(event["item_id"], None):
                    completed.append(record)
        self._settled_videos.extend(completed)
        # The crash snapshot already tracks every completed file. For a large
        # batch, compact the separate video-only INI once, not after each poll.
        if (not self.session or self.session.failed or self._closing or self.cancelling
                or len(self._submitted) < 16):
            self._flush_videos()

    def _flush_videos(self) -> None:
        if not self._settled_videos:
            return
        completed, self._settled_videos = self._settled_videos, []
        if not self.recovery.forget(completed) and not self._closing:
            self.message.emit("warn", tr("成品已写出，但本机恢复记录未能更新。"))

    def submit(self, operation: Callable[[], Any], callback: Callable[[Any, Exception | None], None]) -> None:
        if self._closing:
            return
        future = self._executor.submit(operation)
        future.add_done_callback(lambda value: self._answer.emit(callback, value) if not self._closing else None)

    @Slot(object, object)
    def _receive(self, callback, future: Future) -> None:
        if not self._closing:
            try:
                result = future.result()
            except Exception as exc:
                callback(None, exc)
            else:
                callback(result, None)

    @staticmethod
    def brief(exc: Exception | None, result: dict | None = None, fallback: str = "无法完成操作。") -> str:
        return message(WorkbenchController._error_text(exc, result, fallback))

    @staticmethod
    def _error_text(exc: Exception | None, result: dict | None, fallback: str = "无法完成操作。") -> str:
        if exc is not None:
            return str(getattr(exc, "detail", None) or exc) or fallback
        return (result or {}).get("error", {}).get("message") or fallback

    def refresh_tools(self, refresh: bool = False, *, apply: bool = False, approved: Path | None = None) -> None:
        if self.active or self.tools_busy:
            return
        self.tools_busy = True
        self._approved_tools = approved
        self.changed.emit()

        def operation():
            if apply:
                return self.service.set_tools(ToolsConfigPayload(tools_dir=str(approved) if approved is not None else None))
            return self.service.get_tools(refresh=refresh)

        def done(result, exc):
            self._approved_tools = None
            self.tools_busy = False
            status = result if exc is None else {"ok": False, "error": {"message": self._error_text(exc, None)}}
            if not apply or status["ok"]:
                self.tools = status
            if status["ok"] and (apply or refresh):
                for item in self.items.values():
                    if item.status != "done" and not item.review:
                        self._request_plan(item)
            self.tools_finished.emit(status)
            self._drain_paths()
            self.changed.emit()
            self._pump_plans()

        self._submit_after_plans(operation, done)

    def select(self, item_id: str) -> None:
        if item_id != self.selected_id and item_id in self.items:
            self.selected_id = item_id
            if self.session and not self.resuming and not self.interrupted:
                self._save_selection.start()
            self.changed.emit()

    def toggle_priority(self, item_id: str) -> None:
        item = self.items.get(item_id)
        if item and not self.active and not item.is_demo and item.status != "done":
            item.priority = not item.priority
            self._save_edit(item)
            self.changed.emit()

    def similar_items(self, source: Item) -> list[Item]:
        return list(self._iter_similar(source))

    def has_similar_items(self, source: Item) -> bool:
        return next(self._iter_similar(source), None) is not None

    def _iter_similar(self, source: Item) -> Iterator[Item]:
        if (self.active or self.tools_busy or self._closing or self.analyzing or
                self.selected is not source or not source.ready or not (category := source.category)):
            return
        request = dict(source.request, indices=None)
        for item in self.items.values():
            if (item is not source and not item.is_demo and item.status in ("ready", "blocked")
                    and not item.published and not item.restored_plan_id and item.request["indices"] is None
                    and item.request != request and item.category == category):
                yield item

    def apply_to_similar(self, source: Item, confirm: Callable[[list[Item]], bool]) -> None:
        targets = self.similar_items(source)
        revision = source.revision
        snapshot = [(item.id, item.revision) for item in targets]
        if not targets or not confirm(targets):
            return
        if revision != source.revision or snapshot != [(i.id, i.revision) for i in self.similar_items(source)]:
            self.message.emit("warn", tr("转换队列已变化，请核对后重新应用。"))
            return
        for item in targets:
            # Stream indices are local to each file. Let the planner choose defaults.
            item.request = dict(source.request, indices=None)
            self._request_plan(item)
        self._save_session()
        self.changed.emit()
        self._pump_plans()

    def offer_paths(self, paths: list[str]) -> None:
        if not paths or self._closing:
            return
        local = [item for item in self.items.values() if not item.is_demo]
        known = {item.queue_key for item in local} | self._waiting.keys()
        room = max(0, MAX_FILES - len(local) - len(self._waiting))
        distinct = {}
        overflow = False
        for path in paths:
            if not path:
                continue
            key = path_key(path)
            if key in known:
                continue
            if len(distinct) == room and key not in distinct:
                overflow = True
                break
            distinct[key] = path
        self._waiting.update(distinct)
        if overflow:
            self.message.emit("warn", tr("队列最多保留 {limit} 个本地文件，请先清理部分项目。", limit=MAX_FILES))
        elif not distinct:
            self.message.emit("info", tr("这些文件已在队列中。"))
        elif self.active:
            self.message.emit("info", tr("文件将在当前批次结束后导入。"))
        drained = self._drain_paths()
        if distinct:
            self._save_session()
        if drained:
            self.changed.emit()
            self._pump_plans()

    def _drain_paths(self) -> bool:
        if self.active or self.tools_busy or self.tools is None or not self._waiting:
            return False
        first = None
        for path in self._waiting.values():
            item = Item(path)
            self.items[item.id] = item
            self._request_plan(item)
            first = first or item.id
        self._waiting.clear()
        self.selected_id = first
        return True

    def add_demo(self) -> None:
        if self.active:
            return
        old = next((item for item in self.items.values() if item.is_demo), None)
        if old:
            self.select(old.id)
            return
        item = Item("双语样片.mkv", is_demo=True)
        self.items[item.id] = item
        self.selected_id = item.id
        self._request_plan(item)
        self.changed.emit()
        self._pump_plans()

    def remove(self, item_id: str) -> None:
        if not self.active and self.items.pop(item_id, None) is not None:
            self._needs_plan.pop(item_id, None)
            self.interrupted.pop(item_id, None)
            if item_id == self.selected_id:
                self.selected_id = next(iter(self.items), None)
            self._save_edit(remove=item_id)
            self.changed.emit()

    def clear_done(self) -> None:
        if self.active:
            return
        for item_id in [item.id for item in self.items.values() if item.status == "done"]:
            self.items.pop(item_id)
        if self.selected_id not in self.items:
            self.selected_id = next(iter(self.items), None)
        self._save_session()
        self.changed.emit()

    def set_output(self, path: str | None, *, source_folder: bool = False) -> None:
        if not self.active:
            output = None if source_folder else path
            if self.destination == (output, source_folder):
                return
            self.out_dir = output
            self.source_folder = source_folder
            self._save_edit()
            self.changed.emit()

    def change(self, item: Item, request: dict) -> None:
        if self.active or self.tools_busy or self.items.get(item.id) is not item:
            return
        if item.request != request or item.review:
            item.restored_plan_id = item.review = None
            self.interrupted.pop(item.id, None)
        item.request = request
        self._request_plan(item)
        self._save_edit(item)
        self.changed.emit()
        self._pump_plans()

    def _request_plan(self, item: Item) -> None:
        item.revision += 1
        item.status, item.plan, item.error, item.progress = "probing", None, None, None
        self._needs_plan[item.id] = None

    def _submit_after_plans(self, operation, done) -> None:
        # Tool changes and job start both lock the UI before reaching here.
        # Drain the active probes first, without blocking the Qt event loop.
        if self._planning:
            self._after_plans = operation, done
        else:
            self.submit(operation, done)

    @staticmethod
    def _media_probe(item: Item) -> bool:
        # Keep in-process PDF and image decoders exclusive. Only ffprobe runs in parallel.
        return not item.is_demo and item.ext not in DOC_INPUT_EXTENSIONS and item.ext not in IMAGE_INPUT_EXTENSIONS

    def _pump_plans(self) -> None:
        if self._closing:
            return
        if not self._planning and self._after_plans:
            operation, done = self._after_plans
            self._after_plans = None
            self.submit(operation, done)
        if self.active or self.tools_busy or self.recovery_prompt:
            return
        self._continue_recovered()
        if self.active:
            return
        if self.selected_id in self._needs_plan:
            self._needs_plan.move_to_end(self.selected_id, last=False)
        while self._needs_plan and len(self._planning) < _PREVIEW_WORKERS:
            # Several edits during a probe coalesce into one new revision. Never
            # probe the same item twice at once, even with a second worker free.
            key = next((k for k in self._needs_plan if k not in self._planning), None)
            if key is None:
                return
            item = self.items[key]
            if self._planning and (not self._media_probe(item) or
                                   not all(map(self._media_probe, self._planning.values()))):
                return
            del self._needs_plan[key]
            group = [item]
            # Keep the selected row fast, media probes parallel and documents exclusive.
            # Amortize cross-thread delivery only for consecutive background images.
            if (key != self.selected_id and len(self._needs_plan) >= 7
                    and item.ext in IMAGE_INPUT_EXTENSIONS):
                while self._needs_plan and len(group) < 24:
                    next_id = next(iter(self._needs_plan))
                    following = self.items[next_id]
                    if following.ext not in IMAGE_INPUT_EXTENSIONS:
                        break
                    del self._needs_plan[next_id]
                    group.append(following)
            self._start_previews(group)

    def _start_previews(self, group: list[Item]) -> None:
        requests = [(i, i.revision, i.path, i.request.copy()) for i in group]
        for item in group:
            self._planning[item.id] = item

        def operation():
            results = []
            deadline = time.monotonic() + .020
            for item, _, src, req in requests:
                if results and (time.monotonic() >= deadline or self._closing):
                    break
                try:
                    result = (self.service.demo_plan(DemoPlanPayload(request=req)) if item.is_demo else
                              self.service.build_plan(PlanPayload(path=src, request=req)))
                    results.append((result, None))
                except Exception as exc:
                    results.append((None, exc))
            return results

        def done(results, exc):
            if exc:
                results = [(None, exc)] * len(requests)
            updated = selected = False
            for item in group:
                del self._planning[item.id]
            # A slow decode used the time budget. Keep the rest in their original
            # order and let any newer selection, revision or tool change go first.
            for item, revision, _, _ in reversed(requests[len(results):]):
                if self.items.get(item.id) is item and item.revision == revision:
                    self._needs_plan[item.id] = None
                    self._needs_plan.move_to_end(item.id, last=False)
            for (item, revision, _, _), (result, error) in zip(requests, results):
                if self.items.get(item.id) is not item or item.revision != revision:
                    continue
                if result and result.get("ok"):
                    item.media, item.plan = result["media"], result["plan"]
                    if not item.is_demo:
                        item.path = item.media["source"]
                    item.status = "ready" if item.plan["ready"] else "blocked"
                    if item.id in self.interrupted and self.interrupted[item.id] != item.plan["plan_id"]:
                        item.status, item.review = "blocked", "changed"
                else:
                    item.status = "error"
                    item.error = (result or {}).get("error") or {"message": self._error_text(error, result)}
                updated = True
                selected |= item.id == self.selected_id
            if updated:
                if selected or not self.analyzing or self.active or self.tools_busy:
                    self.changed.emit()
                elif not self._plan_updates.isActive():
                    self._plan_updates.start(100 if len(self.items) > 100 else 33)
            self._pump_plans()

        self.submit(operation, done)

    def start(self, *, confirm_overwrite: Callable[[list[Item]], bool] | None = None,
              only: set[str] | None = None) -> None:
        if self.recovery_prompt or self._resume_destination is not None or self._closing:
            return
        ready = [i for i in self.start_items if only is None or i.id in only]
        if self.active or self.tools_busy or not (self.tools and self.tools.get("ok")) or not ready:
            return
        overwrite = confirm_overwrite is not None
        if overwrite:
            if not self.can_overwrite:
                self.message.emit("warn", tr("覆盖原文件仅适用于保留全部轨道、每个源文件生成一个完整成品的转换。"))
                return
            # Qt runs a nested event loop while the confirmation is open.
            # Never extend that confirmation to newly opened or edited files.
            snapshot = [(i.id, i.revision) for i in ready]
            if not confirm_overwrite(ready):
                return
            if (not self.can_overwrite or self.tools_busy or self._closing
                    or snapshot != [(i.id, i.revision) for i in self.start_items]):
                self.message.emit("warn", tr("转换队列已变化，请核对后重新确认。"))
                return
        # Identical adjacent settings are read-only during the job. Keep the
        # editable queue dictionaries separate from this validated snapshot.
        tasks = []
        previous = validated = None
        for item in ready:
            if validated is None or previous != item.request:
                validated = RequestPayload.model_validate(item.request)
                previous = item.request
            tasks.append(JobItemPayload(item_id=item.id, path=item.path, request=validated,
                                        expect_plan=item.plan["plan_id"]))
        payload = StartJobPayload(items=tasks, resources=self.resources, out_dir=self.out_dir,
                                  source_folder=self.source_folder, overwrite_source=overwrite)
        self._remember_videos(payload)
        self.active, self.cancelling = True, False
        self._active_ids = {item.id for item in ready}
        self._result_ids.clear()
        self._cursor = 0
        self._submitted = {task.item_id: task.expect_plan for task in payload.items}
        self._save_session(begin=True)
        self.changed.emit()

        def started(result, exc):
            if exc or not result or not result.get("ok"):
                self.message.emit("error", self.brief(exc, result, "无法启动转换。"))
                self._finish()
            else:
                self.job_id = result["job_id"]
                self.changed.emit()  # Enable cancellation even before the first worker event.
                self._poll.start()
                self._poll_job()

        def launch():
            if self.session is not None:
                return self.service.start_job(payload, checkpoint=self.session.checkpoint)
            return self.service.start_job(payload)

        self._submit_after_plans(launch, started)

    def cancel(self) -> None:
        if self.job_id is None or self.cancelling:
            return
        self.cancelling = True
        self._flush_videos()
        self._save_session()
        try:
            self.service.cancel_job(self.job_id)
        except Exception as exc:
            self.cancelling = False
            self.message.emit("error", self.brief(exc))
        self.changed.emit()

    def _poll_job(self) -> None:
        if self.job_id is None:
            return
        try:
            events, finished = self.service.snapshot_job(self.job_id, self._cursor, consume=True)
        except Exception as exc:
            self.message.emit("error", self.brief(exc, fallback="无法读取转换进度。"))
            try:
                self.service.cancel_job(self.job_id)
            except Exception:
                pass
            self._finish("error")
            return
        progress_only = True
        self._forget_successes(events)
        for self._cursor, event in events:
            kind = event["type"]
            if kind == "job_done":
                cancelled = event["cancelled"]
                failures = [self.items[key] for key in self._active_ids if self.items[key].status == "error"]
                if cancelled:
                    summary = tr("批次已取消")
                elif len(failures) == 1:
                    error = failures[0].error or {}
                    summary = failure_hint(error) or self.brief(None, {"error": error})
                elif failures:
                    summary = tr("有 {count} 个文件转换失败。请在队列中选中失败项，查看原因和处理建议。", count=len(failures))
                else:
                    summary = tr("转换完成")
                if any(self.items[key].source_notice for key in self._active_ids):
                    summary = tr("{summary}。请在文件队列中查看各原文件的处理结果。", summary=summary)
                self.message.emit("warn" if cancelled else "error" if failures else "success", summary)
                self._finish("cancelled" if cancelled else "error")
                return
            item = self.items.get(event.get("item_id"))
            if item is None or item.status != "running" or kind != "event" or event["event"]["kind"] != "progress":
                progress_only = False
            if item is None:
                continue
            if kind == "plan":
                item.status, item.progress, item.error = "running", None, None
                item.source_notice = ""
            elif kind == "event":
                update = event["event"]
                if update["kind"] == "published" and update.get("source_notice"):
                    item.source_notice = update["source_notice"]
                if update["kind"] not in ("failed", "cancelled"):
                    item.status, item.progress = "running", update
                elif update.get("resume"):
                    item.progress = {**(item.progress or {}), "resume": update["resume"]}
            elif kind == "result":
                self._result_ids.add(item.id)
                error = event.get("error")
                item.status = "done" if event["ok"] else "cancelled" if (error or {}).get("code") == "CANCELLED" else "error"
                item.error = error
                item.published = list(dict.fromkeys([*item.published, *event["published"]]))
        if finished:
            self._finish("error")
        elif events and progress_only:
            self.progress_changed.emit()
        elif events:
            self.changed.emit()

    def _finish(self, unfinished: str | None = None) -> None:
        self._poll.stop()
        if unfinished:
            for item_id in self._active_ids - self._result_ids:
                item = self.items[item_id]
                item.status = unfinished
                if unfinished == "error":
                    item.error = {"message": "任务未返回最终结果，请检查输出目录。"}
        self._flush_videos()
        recorded = False
        if self.session:
            if self.session.failed:
                self._warn_session()
            recorded = self.session.end() and not self.cancelling and self._active_ids == self._result_ids
        self._submitted.clear()
        for key in self._active_ids:
            self.interrupted.pop(key, None)
        self._active_ids.clear()
        self._result_ids.clear()
        self.job_id = None
        self.active, self.cancelling = False, False
        if self._drain_paths() or not recorded:
            self._save_session()
        self.changed.emit()
        self._pump_plans()

    def locate(self, path: str) -> None:
        def done(result, exc):
            if exc or not result or not result.get("ok"):
                self.message.emit("error", self.brief(exc, result, "无法定位输出文件。"))
        self.submit(lambda: self.service.open_path(OpenPathPayload(path=path)), done)

    def shutdown(self, *, clean=True) -> None:
        if self._closing:
            return
        self._closing = True
        self._save_selection.stop()
        self._poll.stop()
        self._plan_updates.stop()
        jobs = self.service.cancel_jobs()
        self._executor.shutdown(wait=True, cancel_futures=True)
        deadline = time.monotonic() + 34
        for job in jobs:
            job.finished.wait(max(0, deadline - time.monotonic()))
        if self.job_id and self._recorded:
            # The Qt event loop has stopped. Account for files published
            # since the last timer tick before leaving any recovery records.
            try:
                events, _ = self.service.snapshot_job(self.job_id, self._cursor)
            except Exception:
                events = ()
            self._forget_successes(events)
        self._flush_videos()
        if self.session:
            if clean:
                self.session.clear()
            else:
                self.session.end()
