"""Per-output checkpoint lifecycle. Disk errors never discard a valid conversion."""
from __future__ import annotations

import threading
from collections.abc import Callable
from contextlib import ExitStack, suppress
from fractions import Fraction
from pathlib import Path

from .model import MediaInfo, OutputSpec, Tools
from .resume import ResumeStore


class Checkpoints:
    def __init__(self) -> None:
        self.store: ResumeStore | None = None
        self.enabled = False
        self.saved = self.reused = self.total = 0
        self.message = ""
        # Filled only on a size-limited pass. Unlike progress totals, these
        # counts cover verified media samples, excluding fragment headers.
        self.measure_part: Callable[[int, int, tuple], None] | None = None

    def open(self, stack: ExitStack, directory: Path, media: MediaInfo, spec: OutputSpec,
             tools: Tools, cancel: threading.Event | None) -> Path | None:
        try:
            self.store = stack.enter_context(ResumeStore(directory, media, spec, tools, cancel))
            stage = stack.enter_context(self.store.stage())
            self.enabled = True
            return stage
        except OSError:
            self.disable("无法使用断点目录，本次转换不保存进度。")
            return None

    def disable(self, reason: str) -> None:
        self.enabled = False
        self.message = reason

    def select(self, spec: OutputSpec, frames: int, fps: Fraction, variant: str, total: int) -> None:
        self.saved = self.reused = 0
        self.total = total
        if self.enabled:
            try:
                self.store.select(spec, frames, fps, variant)
            except OSError:
                self.disable("无法读取断点，将重新转换。")

    def ranges(self) -> list[tuple[int, int]]:
        return self.store.ranges() if self.enabled else []

    def restore(self, first: int, end: int, path: Path) -> bool:
        if self.enabled:
            try:
                if self.store.restore(first, end, path):
                    self.reused += 1
                    self.saved += 1
                    return True
            except OSError:
                self.disable("无法继续读取断点，其余分段将重新转换。")
        return False

    def save(self, first: int, end: int, path: Path) -> None:
        if self.enabled:
            try:
                self.store.save(first, end, path)
                self.saved += 1
            except OSError:
                self.disable("断点写入失败，后续分段不再保存。")

    def discard(self) -> None:
        if self.store is not None:
            with suppress(OSError):
                self.store.discard_attempt()
        self.saved = self.reused = 0

    def finish(self) -> None:
        if self.store is not None:
            self.store.finish()

    def snapshot(self, *, published: bool = False) -> dict:
        text = []
        if self.reused:
            text.append(f"已复用 {self.reused} 段")
        if not published and self.total:
            text.append(f"已保存 {self.saved}/{self.total} 段")
        if self.message and not published:
            text.append(self.message)
        return {"enabled": self.enabled, "saved": 0 if published else self.saved,
                "reused": self.reused, "total": self.total,
                "summary": " · ".join(["断点续转", *text]) if text else ""}
