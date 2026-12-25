"""Pending video requests only. Encoded parts belong to the conversion core."""
from __future__ import annotations

import json
import os
import re
from contextlib import suppress
from functools import cached_property
from pathlib import Path

from pydantic import BaseModel, Field, ValidationError
from PySide6.QtCore import QSettings, QStandardPaths

from format_core.model import CoreError, Request
from format_core.resume import cleanup_resume_cache, set_resume_tracker
from format_core.planner import VIDEO_CODEC_OPTIONS
from format_core.workbench import MAX_BATCH, RequestPayload, _local_path
from format_core.video import video_issues
from .i18n import tr

_KEY = "recovery/pendingVideosV1"
_MAX_RECORDS = MAX_BATCH


def recovery_settings() -> QSettings:
    # Keep paths local to this user's machine, separate from UI preferences.
    data = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.GenericDataLocation)
    if not data:
        raise OSError(tr("无法定位用户数据目录。"))
    return QSettings(str(Path(data) / "EasyFormat" / "recovery.ini"), QSettings.Format.IniFormat)


def path_key(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))


def _local(path: str) -> bool:
    # No filesystem access at startup. The workbench performs the full local
    # path, file type and source checks after an explicit restore action.
    p = Path(path)
    return (len(path) <= 1024 and p.is_absolute() and not path.startswith(("//", "\\\\"))
            and ".." not in p.parts and all(ord(c) >= 32 and not 0xd800 <= ord(c) <= 0xdfff for c in path))


class PendingVideo(BaseModel):
    path: str
    out_dir: str | None
    source_folder: bool = False
    request: RequestPayload
    plan_id: str = Field(pattern=r"^[0-9a-f]{64}$")

    # Recovery records are snapshots. Serialize each one only once, even if
    # hundreds of other files complete and force the list to be saved again.
    @cached_property
    def serialized(self) -> str:
        return self.model_dump_json(exclude_unset=True)

    @cached_property
    def request_data(self) -> dict:
        return self.request.model_dump(exclude_unset=True)

    def valid(self) -> bool:
        r = self.request
        return (_local(self.path) and (self.out_dir is None or (not self.source_folder and _local(self.out_dir)))
                and r.mode == "transcode" and r.target in VIDEO_CODEC_OPTIONS
                and (r.video_codec is None or r.video_codec in VIDEO_CODEC_OPTIONS[r.target])
                and not video_issues(Request(**r.model_dump()), r.target))

    @property
    def destination(self) -> tuple[str | None, bool]:
        return self.out_dir, self.source_folder

    @cached_property
    def key(self) -> tuple[str, str | None, bool]:
        return path_key(self.path), path_key(self.out_dir) if self.out_dir else None, self.source_folder


class Recovery:
    """Store only unfinished requests. Never persist permission to replace a source."""

    def __init__(self, settings: QSettings | None):
        self.settings = settings
        self.records: list[PendingVideo] = []
        if settings is None:
            return
        raw = settings.value(_KEY)
        if not isinstance(raw, str) or len(raw) > 8192 * _MAX_RECORDS:
            return
        try:
            rows = json.loads(raw)
        except (RecursionError, ValueError):
            return
        if isinstance(rows, list):
            for row in rows[:_MAX_RECORDS]:
                try:
                    record = PendingVideo.model_validate(row, strict=True)
                    if record.valid():
                        self.records.append(record)
                except (ValidationError, ValueError, OverflowError):
                    continue

    def _save(self) -> bool:
        if self.settings is None:
            return True
        if self.records:
            self.settings.setValue(_KEY, "[" + ",".join(r.serialized for r in self.records) + "]")
        else:
            self.settings.remove(_KEY)
        self.settings.sync()
        return self.settings.status() == QSettings.Status.NoError

    def remember(self, records: list[PendingVideo]) -> bool:
        if not records:
            return True
        incoming = {record.key for record in records}
        self.records = (records + [r for r in self.records if r.key not in incoming])[:_MAX_RECORDS]
        return self._save()

    def forget(self, records: list[PendingVideo]) -> bool:
        if not records:
            return True
        completed = {r.key: r for r in records}
        remaining = [r for r in self.records if completed.get(r.key) != r]
        if len(remaining) == len(self.records):
            return True
        self.records = remaining
        return self._save()


# One record per real lock, not per requested video. Dismissing a pending
# request must not orphan its previously saved parts during uninstallation.
_INDEX_ENTRY = re.compile(r"([a-f0-9]{24})\.json")
_INDEX_LIMIT = 16384


def _entry_data(directory: Path, name: str) -> bytes:
    return json.dumps(["EasyFormat resume v1", str(directory), name]).encode("ascii")


def _read_entry(path: Path) -> bytes:
    info = _local_path(path, kind="file").lstat()
    if info.st_nlink != 1 or info.st_size > _INDEX_LIMIT:
        raise ValueError("Invalid resume index entry")
    with path.open("rb") as f:
        if not os.path.samestat(info, os.fstat(f.fileno())):
            raise ValueError("Resume index entry changed")
        return f.read(_INDEX_LIMIT + 1)


def track_resume_data(data_dir: Path) -> None:
    """Enable desktop-only tracking. Failure to index never stops conversion."""
    index = data_dir / "resume-index"

    def track(marker: Path, token: str, opened: bool) -> None:
        with suppress(CoreError, OSError, ValueError):
            record = _entry_data(marker.parent.parent.absolute(), marker.name)
            path = index / (token + ".json")
            if opened:
                for folder in (data_dir, index):
                    _local_path(folder, kind="directory", missing_leaf=True).mkdir(mode=0o700, exist_ok=True)
                # Each marker has a random nonce. Never overwrite an existing file.
                with path.open("xb") as stream:
                    stream.write(record)
            elif _read_entry(path) == record:
                path.unlink()
                index.rmdir()  # Only if no other records remain.

    set_resume_tracker(track)


def _output_path(record: PendingVideo) -> Path:
    if record.out_dir:
        return Path(record.out_dir)
    parent = Path(record.path).parent
    return parent if record.source_folder else parent / "已转换"


def cleanup_resume_data(data_dir: Path) -> bool:
    """Retire verified local caches only. The caller owns recovery.ini and preferences."""
    index = data_dir / "resume-index"
    legacy = data_dir / "recovery.ini"
    try:
        _local_path(data_dir, kind="directory", missing_leaf=True)
        if not data_dir.exists():
            return True
        _local_path(index, kind="directory", missing_leaf=True)
        entries = list(index.iterdir()) if index.exists() else []
    except (CoreError, OSError, ValueError):
        return False

    ok = True
    indexed = set()
    for entry in entries:
        match = _INDEX_ENTRY.fullmatch(entry.name)
        if not match:
            continue
        try:
            raw = _read_entry(entry)
            value = json.loads(raw)
            if not isinstance(value, list) or len(value) != 3 or not all(isinstance(v, str) for v in value):
                raise ValueError("Invalid resume index")
            _, folder, name = value
            directory = Path(folder)
            if not _local(folder) or raw != _entry_data(directory, name):
                raise ValueError("Invalid resume location")
            indexed.add(path_key(folder))
            _local_path(directory, kind="directory", missing_leaf=True)
            if cleanup_resume_cache(directory, name, match[1]) and _read_entry(entry) == raw:
                entry.unlink()
            else:
                ok = False
        except (CoreError, OSError, ValueError, RecursionError):
            ok = False
    with suppress(OSError):
        index.rmdir()

    try:
        _local_path(legacy, kind="file", missing_leaf=True)
        if not legacy.exists():
            return ok
        info = legacy.lstat()
        if info.st_nlink != 1 or info.st_size > 16384 * _MAX_RECORDS:
            return False
        settings = QSettings(str(legacy), QSettings.Format.IniFormat)
        settings.setFallbacksEnabled(False)
        previous = Recovery(settings)
        if settings.status() != QSettings.Status.NoError:
            return False
    except (CoreError, OSError, ValueError):
        return False

    # Older installations recorded only the reviewed destination. Never
    # search drives, parent directories or paths supplied by cached media.
    for directory in {_output_path(record) for record in previous.records}:
        if path_key(str(directory)) in indexed:
            continue
        try:
            _local_path(directory, kind="directory", missing_leaf=True)
            if not cleanup_resume_cache(directory):
                ok = False
        except (CoreError, OSError, ValueError):
            ok = False
    return ok
