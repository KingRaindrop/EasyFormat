"""Offscreen queue and progress regressions. No probes or user settings."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from collections import OrderedDict
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch


class _Queue(OrderedDict):
    scans = 0

    def values(self):
        self.scans += 1
        return super().values()

    def __iter__(self):
        self.scans += 1
        return super().__iter__()


@unittest.skipUnless(find_spec("PySide6"), "requires desktop dependencies")
class WindowUpdateTests(unittest.TestCase):
    def test_updates(self):
        # Other tests create QCoreApplication, which cannot host Qt widgets.
        result = subprocess.run([sys.executable, "-B", "-m", "tests.test_window_updates"],
                                cwd=Path(__file__).resolve().parents[1], capture_output=True,
                                env=dict(os.environ, QT_QPA_PLATFORM="offscreen"), timeout=25)
        self.assertEqual(result.returncode, 0, result.stderr)


def _exercise():
    from PySide6.QtCore import QSettings, Qt
    from PySide6.QtWidgets import QApplication
    from desktop_ui import window
    from desktop_ui.controller import Item, WorkbenchController, request_for
    from desktop_ui.i18n import set_language
    from format_core.workbench import _demo_media, serialize_media

    app = QApplication([])
    with tempfile.TemporaryDirectory() as tmp, patch.object(WorkbenchController, "refresh_tools", lambda _: None):
        prefs = QSettings(str(Path(tmp) / "test.ini"), QSettings.Format.IniFormat)
        prefs.setValue("appearance/language", "zh_CN")
        w = window.WorkbenchWindow(settings=prefs)
        w.show()
        app.processEvents()
        c = w.controller
        try:
            items = [Item(str(Path(tmp) / f"source-{i}.mkv")) for i in range(43)]
            c.items = _Queue((i.id, i) for i in items)
            c.selected_id = items[0].id
            c._needs_plan[items[-1].id] = None
            c.tools = {"ok": True}
            w.sync()
            assert len(w._cards) == 20 and w.page.count() == 3
            assert "0/43" in w.batch_note.accessibleName()
            first = w._cards[items[0].id]
            with (patch.object(first.title, "_redraw") as redraw,
                  patch.object(window, "hardware_report", wraps=window.hardware_report) as report):
                items[-1].status = "done"
                items[-1].published = ["published.mp4"]
                items[0].priority = True
                w.sync()
                assert "优先" in first.status.text()
                assert "已写出 1" in w.queue_tail.text() and "1/43" in w.batch_note.accessibleName()
                assert not w.clear.isHidden()
                redraw.assert_not_called()
                report.assert_not_called()
                c.tools = {"ok": True, "hardware_encoders": ["h264_nvenc"]}
                w.sync()
                report.assert_called_once()
            c._needs_plan.clear()
            w.page.setCurrentIndex(2)
            item = items[40]
            assert c.selected is item and len(w._cards) == 3
            assert w._cards[item.id].number.text() == "41"

            item.media = serialize_media(_demo_media())
            item.status = "ready"
            item.request = request_for("remux", "mkv")
            tracks = [dict(index=s["index"], action="copy", codec=s["codec"]) for s in item.streams]
            item.plan = dict(ready=True, plan_id="sample", issues=[],
                             outputs=[dict(tracks=tracks, name_suffix="", format="mkv", muxer="matroska")])
            c.source_folder = True
            w.sync()
            cell = w._table.item(0, 4)
            assert "COPY" in cell.text() and cell.toolTip() == cell.text()
            assert cell.data(Qt.ItemDataRole.UserRole) == "copy"
            assert w.overwrite.isEnabled()
            w.overwrite.setChecked(True)
            w.sync()
            assert w.overwrite.isChecked()
            item.revision += 1
            w.sync()
            assert not w.overwrite.isChecked()

            c.active = True
            c._active_ids = {item.id, items[1].id}
            item.status = "running"
            w.sync()
            assert w._progress.maximum() == 0
            c.items.scans = 0
            with patch.object(w.batch_note, "_redraw") as redraw:
                for speed in ("1.1x", "1.2x"):
                    item.progress = dict(fraction=.37, seconds=5, speed=speed)
                    c.progress_changed.emit()
                    assert speed[:-1] in w.batch_note.toolTip()
                redraw.assert_not_called()
            assert c.items.scans == 0
            assert w._progress.maximum() == 100 and w._progress.value() == 37
            items[1].status = "running"
            w.sync()
            assert "并发 2" in w.batch_note.accessibleName()
            item.status = "done"
            w.sync()
            assert w._progress.value() == 100 and "并发 1" in w.batch_note.accessibleName()
            set_language("en")
            w.retranslate()
            assert "并发" not in w.batch_note.accessibleName() and w._progress.value() == 100
            assert w.page.currentIndex() == 2 and len(w._cards) == 3

            c.active = False
            c.items.clear()
            w.sync()
            assert not w._cards and w.pages.isHidden() and not w.start.isEnabled()
        finally:
            c.active = False
            c.shutdown()
            w.close()


if __name__ == "__main__":
    _exercise()
