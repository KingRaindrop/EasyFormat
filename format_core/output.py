"""Publication notifications and optional replacement of a reviewed source."""
from __future__ import annotations

import os
import stat
import threading
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from .model import CoreError, Plan, SourceStamp
from .recycle import recycle_file

_KEPT = "无法安全移至回收站，已保留原文件，成品另存。"
_RECYCLED = "原文件已移至回收站，可在回收站找回原文件。"

# All three engines publish on the item's worker thread. Scope the observer
# to this item, including when the pool reuses its thread for another file.
_publication: ContextVar[Callable[[Path], None] | None] = ContextVar("publication", default=None)


@contextmanager
def observe_publications(callback: Callable[[Path], None]) -> Iterator[None]:
    token = _publication.set(callback)
    try:
        yield
    finally:
        _publication.reset(token)


def note_publication(path: Path) -> None:
    """Report an atomic publish before replacement, cleanup or the next PDF page."""
    callback = _publication.get()
    if callback is not None:
        callback(path)


def _regular(path: Path) -> os.stat_result:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise OSError("不是普通文件")
    return info


def _matches(path: Path, expected: os.stat_result) -> bool:
    try:
        info = _regular(path)
        return (os.path.samestat(info, expected) and info.st_size == expected.st_size
                and info.st_mtime_ns == expected.st_mtime_ns)
    except OSError:
        return False


def _readable(path: Path, kind: str) -> bool:
    """Additional checks for the document/image paths that do not run ffprobe."""
    ext = path.suffix.lower()
    try:
        if ext == ".pdf":
            import fitz

            with fitz.open(path) as doc:
                return doc.is_pdf and not doc.needs_pass and len(doc) > 0
        if kind == "image":
            from PIL import Image

            with Image.open(path) as img:
                img.verify()
            return True
        if ext in (".docx", ".xlsx", ".odt"):
            from zipfile import ZipFile

            member = {".docx": "word/document.xml", ".xlsx": "xl/workbook.xml", ".odt": "content.xml"}[ext]
            with ZipFile(path) as archive:
                return member in archive.namelist() and archive.testzip() is None
        if ext == ".rtf":
            with path.open("rb") as stream:
                return stream.read(5) == b"{\\rtf"
        if ext in (".txt", ".md", ".csv"):
            with path.open(encoding="utf-8-sig") as stream:
                return any(line.strip() for line in stream)
    except Exception:
        # A failed secondary check must never lead to recycling the original.
        return False
    return False


class SourceReplacement:
    def __init__(self, plan: Plan, directory: Path):
        media = plan.media
        first = media.streams[0] if media.streams else None
        if (not plan.ready or plan.excluded or len(plan.outputs) != 1 or not first
                or (first.kind not in ("image", "document") and plan.request.mode == "extract")
                or (first.kind == "document" and first.codec == "pdf")
                or (first.kind == "image" and "animated" in first.dispositions)):
            raise CoreError("OVERWRITE_UNSAFE", "覆盖原文件仅支持单一成品，请保留全部轨道并关闭提取或拆分。")
        self.source = media.source
        self.kind = first.kind
        self.suffix = "." + plan.outputs[0].format
        if not self.source.is_absolute() or self.source.parent != directory:
            raise CoreError("OVERWRITE_UNSAFE", "覆盖原文件时请选择「原文件夹」。")
        try:
            self.original = _regular(self.source)
        except OSError as exc:
            raise CoreError("SOURCE_CHANGED", "原文件不可用，请重新预览。") from exc
        if media.stamp != SourceStamp(self.original.st_size, self.original.st_mtime_ns):
            raise CoreError("SOURCE_CHANGED", "原文件已发生变化，请重新预览。")

    def commit(self, path: Path, cancel: threading.Event | None, *,
               verified: os.stat_result | None = None) -> tuple[Path, str]:
        """Never replace an unrelated file. Keep the numbered output if anything fails."""
        source = self.source
        if cancel is not None and cancel.is_set():
            return path, "已取消覆盖，原文件保留，成品另存。"
        try:
            result = verified if verified is not None else _regular(path)
            if (path.parent != source.parent or path == source or path.suffix.lower() != self.suffix
                    or not result.st_size or os.path.samestat(result, self.original) or not _matches(path, result)
                    or (verified is None and not _readable(path, self.kind))):
                return path, "无法确认成品完整，已保留原文件，请检查另存的文件。"
            if not _matches(source, self.original):
                return path, "原文件已变化或不可用，未执行覆盖，成品另存。"
            if not self.original.st_mode & stat.S_IWRITE:
                return path, _KEPT
            # No data copy. Even when the Shell reports an ambiguous outcome,
            # the original bytes remain accessible under a name owned by this job.
            held = source.with_name(f".easyformat-original-{uuid.uuid4().hex}{source.suffix}")
            os.link(source, held)
        except OSError:
            return path, _KEPT

        recycled = False
        try:
            if (_matches(held, self.original) and _matches(source, self.original) and _matches(path, result)
                    and not (cancel is not None and cancel.is_set())):
                recycled = recycle_file(source, self.original)
        except Exception:
            # A Shell failure may occur after the move. Check the original location below.
            pass
        try:
            if not recycled:
                if not _matches(source, self.original) and _matches(held, self.original):
                    os.link(held, source)  # fails if another file has taken this name
                if not _matches(source, self.original):
                    return path, f"未能确认回收结果，请检查原文件和安全副本 {held}"
                return path, _KEPT
            if self.suffix == source.suffix.lower():
                if not _matches(path, result):
                    return path, _RECYCLED + " 成品发生变化，请检查另存的文件。"
                if os.name == "nt":
                    os.rename(path, source)  # atomic, refuses to replace an existing file
                else:
                    os.link(path, source)
                    path.unlink()
                path = source
            return path, _RECYCLED
        except OSError:
            if recycled:
                return path, _RECYCLED + " 原路径不可用，成品另存。"
            return path, f"原路径不可用，已保留安全副本 {held}"
        finally:
            if (recycled or _matches(source, self.original)) and _matches(held, self.original):
                try:
                    held.unlink()
                except OSError:
                    pass  # Leaving a safety link is preferable to deleting a different file.
