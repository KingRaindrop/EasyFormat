"""Crash-only queue snapshot. Compact idle edits and file-backed batch state survive process loss."""
from __future__ import annotations

import json
import os
import re
from contextlib import suppress
from mmap import ACCESS_WRITE, mmap
from pathlib import Path
from threading import Lock
from typing import Annotated, Literal
from uuid import uuid4
from zlib import crc32

from pydantic import BaseModel, ConfigDict, Field
from PySide6.QtCore import QIODevice, QSaveFile

from format_core.model import CoreError
from format_core.workbench import MAX_BATCH, RequestPayload, _local_path
from .recovery import _local, path_key

Id = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
_PLAN = re.compile(r"[0-9a-f]{64}")
_LIMIT = MAX_BATCH * 16384
_ERRORS = (CoreError, OSError, ValueError, RecursionError, OverflowError)


class Row(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: Id
    path: str
    request: RequestPayload
    priority: bool = False
    state: Literal["draft", "active", "done", "partial", "held", "checking"] = "draft"
    plan: str | None = None


class Snapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: Literal[1]
    batch: Id | None
    edits: Id | None = None
    selected: Id | None
    out_dir: str | None
    source_folder: bool
    rows: list[Row] = Field(min_length=1, max_length=MAX_BATCH)


def _check(path: Path) -> None:
    _local_path(path, kind="file", missing_leaf=True)
    if path.exists() and path.lstat().st_nlink != 1:
        raise ValueError("Unexpected queue file")


def _read(path: Path, limit: int) -> bytes:
    _check(path)
    with path.open("rb") as stream:
        if not os.path.samestat(path.lstat(), os.fstat(stream.fileno())):
            raise ValueError("Queue file changed")
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Oversized queue file")
    return data


def _replace(path: Path, data: bytes) -> None:
    _check(path)
    file = QSaveFile(str(path))
    file.setDirectWriteFallback(False)
    if not file.open(QIODevice.OpenModeFlag.WriteOnly) or file.write(data) != len(data) or not file.commit():
        raise OSError(file.errorString())


class Edit(BaseModel):
    """Only editable, non-executing fields. Never allow a journal entry to authorize a job."""

    model_config = ConfigDict(extra="forbid", strict=True)
    selected: Id | None
    out_dir: str | None
    source_folder: bool
    change: Row | None = None
    remove: Id | None = None


def _encoded(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def _snapshot(rows: list[dict], selected, destination, batch, edits) -> bytes:
    # A thousand adjacent items often have identical requests. Keep the exact
    # fields (including explicit None), sharing consecutive copies on disk.
    payload = {"version": 1, "batch": batch, "out_dir": destination[0],
               "source_folder": destination[1], "selected": selected, "edits": edits}
    if len(rows) < 16:
        return _encoded(dict(payload, rows=rows))
    requests, compact = [], []
    for row in rows:
        req = row["request"]
        if not requests or requests[-1] != req:
            requests.append(req)
        packed = dict(id=row["id"], path=row["path"], request=len(requests) - 1)
        if row.get("priority"):
            packed["priority"] = True
        if row.get("state", "draft") != "draft":
            packed["state"] = row["state"]
        if row.get("plan"):
            packed["plan"] = row["plan"]
        compact.append(packed)
    return _encoded(dict(payload, rows=compact, requests=requests))


def _decode(raw: bytes) -> Snapshot:
    payload = json.loads(raw)
    if isinstance(payload, dict) and "requests" in payload:
        requests = payload.pop("requests")
        rows = payload.get("rows")
        if (not isinstance(requests, list) or not isinstance(rows, list)
                or not 1 <= len(requests) <= len(rows) <= MAX_BATCH):
            raise ValueError("Invalid queue templates")
        requests = [RequestPayload.model_validate(req) for req in requests]
        for row in rows:
            idx = row.get("request") if isinstance(row, dict) else None
            if type(idx) is not int or not 0 <= idx < len(requests):
                raise ValueError("Invalid queue template")
            row["request"] = requests[idx]
    return Snapshot.model_validate(payload)


_MAX_EDITS = 256 * 1024
_STATES = {ord("."): "active", ord("p"): "partial", ord("d"): "done", ord("h"): "held"}
_CODES = {v: k for k, v in _STATES.items()}


def _header(batch, keys) -> bytes:
    # Bind slot order to this specific snapshot, even if two rows are swapped.
    checksum = crc32("".join(keys).encode("ascii"))
    return f"slots {batch} {checksum:08x}\n".encode("ascii")


def _apply_results(raw: bytes, batch, active: dict[str, Row]) -> None:
    if raw.startswith(b"slots "):
        header = _header(batch, active)
        if not raw.startswith(header) or len(raw) != len(header) + len(active):
            raise ValueError("Incomplete result table")
        for row, code in zip(active.values(), raw[len(header):]):
            if code not in _STATES:
                raise ValueError("Invalid task state")
            row.state = _STATES[code]
        return
    # Imported 1.3.0 queues have a line per publication instead of slots.
    header, *lines = raw.decode("ascii").splitlines()
    if not raw.endswith(b"\n") or header != batch:
        raise ValueError("Incomplete queue log")
    for line in lines:
        key, state = line.split(" ")
        if key not in active or state not in ("done", "partial", "held"):
            raise ValueError("Unexpected task result")
        active[key].state = state


def _apply_edits(snapshot: Snapshot, raw: bytes) -> None:
    if not raw.startswith(f"edits {snapshot.edits}\n".encode("ascii")):
        return  # A newer atomic snapshot superseded the previous journal.
    rows = {row.id: row for row in snapshot.rows}
    if len(rows) != len(snapshot.rows):
        raise ValueError("Duplicate queue item")
    for line in raw.split(b"\n")[1:-1]:  # Ignore a torn last write only.
        edit = Edit.model_validate_json(line)
        if edit.change:
            if edit.change.state in ("active", "checking") or edit.change.id not in rows:
                raise ValueError("Invalid queue edit")
            rows[edit.change.id] = edit.change
        if edit.remove:
            if edit.remove not in rows or len(rows) == 1:
                raise ValueError("Invalid queue removal")
            del rows[edit.remove]
        snapshot.selected = edit.selected
        snapshot.out_dir, snapshot.source_folder = edit.out_dir, edit.source_folder
    snapshot.rows = list(rows.values())


class QueueSession:
    def __init__(self, directory: Path):
        self.directory = directory
        self.path = directory / "queue-v1.json"
        self.results = directory / "queue-v1.results"
        self._lock = Lock()
        self._table = self.batch = self._edits = None
        self._slots = {}
        self._known = set()
        self._length = 0
        self.failed = False

    def load(self) -> Snapshot | None:
        if not self.path.exists():
            return None
        snapshot = _decode(_read(self.path, _LIMIT))
        if snapshot.edits and not snapshot.batch and self.results.exists():
            _apply_edits(snapshot, _read(self.results, _MAX_EDITS))
        if snapshot.out_dir is not None and (snapshot.source_folder or not _local(snapshot.out_dir)):
            raise ValueError("Invalid destination")
        ids, paths = set(), set()
        for row in snapshot.rows:
            key = path_key(row.path)
            if (not _local(row.path) or key in paths or row.id in ids
                    or (row.plan is not None and not _PLAN.fullmatch(row.plan))):
                raise ValueError("Invalid queue entry")
            paths.add(key)
            ids.add(row.id)
        active = {row.id: row for row in snapshot.rows if row.state == "active"}
        if active:
            try:
                _apply_results(_read(self.results, MAX_BATCH * 128), snapshot.batch, active)
            except _ERRORS:
                for row in active.values():
                    row.state = "partial"
        # A restart during revalidation has no live worker or checkpoint
        # table yet. Only an atomic, non-editable snapshot may carry it.
        for row in snapshot.rows:
            if row.state == "checking":
                if snapshot.batch or snapshot.edits or not row.plan:
                    raise ValueError("Invalid pending verification")
                row.state = "active"
        return snapshot

    def edit(self, selected, destination, *, change=None, remove=None) -> bool:
        """Journal one idle edit. False asks the caller for an atomic snapshot instead."""
        if (not self._edits or (change and change["id"] not in self._known)
                or (remove and (remove not in self._known or len(self._known) == 1))):
            return False
        try:
            data = _encoded(dict(selected=selected, out_dir=destination[0], source_folder=destination[1],
                                 change=change, remove=remove)) + b"\n"
            if self._length + len(data) > _MAX_EDITS:
                return False
            if not self._length:
                data = f"edits {self._edits}\n".encode("ascii") + data
                _replace(self.results, data)
            else:
                _check(self.results)
                info = self.results.lstat()
                if info.st_size != self._length:
                    return False
                with self.results.open("ab", buffering=0) as stream:
                    if not os.path.samestat(info, os.fstat(stream.fileno())) or stream.write(data) != len(data):
                        return False
            self._length += len(data)
            if remove:
                self._known.remove(remove)
            return True
        except _ERRORS:
            return False

    def save(self, rows: list[dict], selected: str | None, destination, *, begin=False) -> bool:
        if not rows:
            return self.clear()
        self._edits = None
        try:
            _local_path(self.directory, kind="directory", missing_leaf=True).mkdir(exist_ok=True, mode=0o700)
            batch = uuid4().hex if begin else self.batch
            edits = None if batch or any(row.get("state") == "checking" for row in rows) else uuid4().hex
            data = _snapshot(rows, selected, destination, batch, edits)
            if len(data) > _LIMIT:
                raise ValueError("Oversized queue")
            _replace(self.path, data)
            if begin:
                # Until the matching table exists, a restart requires manual review.
                keys = [row["id"] for row in rows if row.get("state") == "active"]
                header = _header(batch, keys)
                self.batch = batch
                self._slots = {key: len(header) + i for i, key in enumerate(keys)}
                _replace(self.results, header + b"?" * len(keys))
                with self.results.open("r+b", buffering=0) as stream:
                    self._table = mmap(stream.fileno(), 0, access=ACCESS_WRITE)
                self._table[len(header):] = b"." * len(keys)
            if edits:
                self._known = {row["id"] for row in rows}
                self._length = 0
                self._edits = edits
            return True
        except _ERRORS:
            self.failed = True
            return False

    def checkpoint(self, key: str, state: str) -> None:
        """Publish immediately in a shared file-backed page, including before Qt polls."""
        with self._lock:
            if self._table is None:
                return
            try:
                self._table[self._slots[key]] = _CODES[state]
            except (OSError, KeyError, ValueError, IndexError):
                self.failed = True
                with suppress(OSError, ValueError):
                    self._table[0] = 0  # Invalid header forces manual review.

    def end(self) -> bool:
        """Close the mapped page. A fully recorded success needs no final rewrite."""
        complete = False
        with self._lock:
            if self._table is not None:
                try:
                    complete = (not self.failed and bool(self._slots)
                                and self._table[-len(self._slots):] == b"d" * len(self._slots))
                finally:
                    self._table.close()
                    self._table = None
            self._slots.clear()
            self.batch = None
            self.failed = False
        return complete

    def clear(self) -> bool:
        self.end()
        self._edits = None
        self._known.clear()
        try:
            for path in (self.path, self.results):
                if path.exists():
                    _check(path)
                    path.unlink()
            return True
        except _ERRORS:
            return False
