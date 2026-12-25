"""Measure Qt preview updates without disk I/O, workers or FFmpeg.

Run from the project root with python -B -m tests.ui_preview_perf.
"""
from __future__ import annotations

import os
from statistics import median
from time import perf_counter
from unittest.mock import patch

from PySide6.QtCore import QEvent, QSettings
from PySide6.QtWidgets import QApplication, QTableWidget

from desktop_ui.controller import Item, WorkbenchController, request_for
from desktop_ui.window import WorkbenchWindow
from format_core.workbench import _demo_media, serialize_media


def measure(window: WorkbenchWindow, count: int) -> None:
    controller = window.controller
    controller.items.clear()
    item = Item("sample.mkv", is_demo=True)
    controller.items[item.id] = item
    item.request = request_for("remux", "mkv")
    item.media = serialize_media(_demo_media())
    audio = item.streams[1]
    item.media["streams"] = [dict(audio, index=i) for i in range(count)]
    tracks = [dict(index=i, action="copy", codec="aac") for i in range(count)]
    plan = dict(ready=True, plan_id="sample", issues=[],
                outputs=[dict(tracks=tracks, name_suffix="", format="mkv", muxer="matroska")])
    times = []
    reused = 0
    for iteration in range(13):
        item.revision += 1
        item.status, item.plan = "probing", None
        start = perf_counter()
        window.sync()
        QApplication.processEvents()
        pending = window.findChild(QTableWidget, "trackMatrix")
        item.status, item.plan = "ready", plan
        item.media = dict(item.media, streams=[dict(s) for s in item.streams])
        window.sync()
        QApplication.processEvents()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        elapsed = perf_counter() - start
        table = window.findChild(QTableWidget, "trackMatrix")
        assert table is not None and table.rowCount() == count
        if iteration:
            times.append(elapsed * 1000)
            reused += int(pending is table)
    print(f"{count} tracks, pending + ready median {median(times):.2f} ms, reused {reused}/{len(times)}")
    assert reused == len(times), "an unchanged source should keep its table"
    item.revision += 1
    item.media = dict(item.media, streams=[dict(s, title="New title") for s in item.streams])
    window.sync()
    updated = window.findChild(QTableWidget, "trackMatrix")
    assert "New title" in updated.item(0, 3).text(), "stale metadata after a source change"


if __name__ == "__main__":
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication([])
    with patch.object(WorkbenchController, "refresh_tools", lambda self: None):
        window = WorkbenchWindow(settings=QSettings("EasyFormatTests", "PreviewPerf"))
        try:
            window.show()
            for size in (5, 128):
                measure(window, size)
        finally:
            window.controller.shutdown()
            window.close()
