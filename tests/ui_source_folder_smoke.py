"""Exercise source-folder output through Qt. Never call the system Recycle Bin."""
from __future__ import annotations

import argparse
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from PySide6.QtCore import QSettings, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox, QScrollArea

from desktop_ui.window import WorkbenchWindow
from format_core import discover_tools
from tests.ui_native_smoke import ROOT, until


def smoke(screenshot: bool) -> None:
    app = QApplication([])
    tools = discover_tools()
    with tempfile.TemporaryDirectory(prefix="easyformat-destinations-") as temp:
        root = Path(temp)
        first, second = root / "A" / "海岸线.jpg", root / "B" / "晨雾.jpg"
        for source in first, second:
            source.parent.mkdir()
            Image.new("RGB", (320, 240), (33, 72, 142)).save(source)
        old = first.with_suffix(".png")
        old.write_bytes(b"existing file")
        backup = root / "recycled.jpg"

        def recycle(path, expected):
            assert path in (first, second) and os.path.samestat(path.stat(), expected)
            if path == second:
                return False  # A volume without a Recycle Bin.
            path.rename(backup)
            return True

        prefs = QSettings(str(root / "prefs.ini"), QSettings.Format.IniFormat)
        prefs.setValue("appearance/language", "zh_CN")
        w = WorkbenchWindow(tools_dir=str(Path(tools.ffmpeg).parent), settings=prefs)
        w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        w.resize(1024, 700)
        w.show()
        c = w.controller
        confirmations = []

        def respond(approve):
            dialog = app.activeModalWidget()
            if not isinstance(dialog, QMessageBox):
                return
            confirmations.append((dialog.text(), dialog.informativeText(), dialog.detailedText(),
                                  dialog.defaultButton().text()))
            role = QMessageBox.ButtonRole.DestructiveRole if approve else QMessageBox.ButtonRole.RejectRole
            next(b for b in dialog.buttons() if dialog.buttonRole(b) == role).click()

        try:
            until(lambda: c.tools and not c.tools_busy, "tools not ready", 25)
            c.offer_paths([str(first), str(second)])
            until(lambda: len(c.ready) == 2, "image previews not ready")
            assert not w.overwrite.isVisible() and not c.source_folder
            w.out_source.click()
            assert c.destination == (None, True) and w.overwrite.isEnabled() and not w.overwrite.isChecked()
            w.overwrite.click()
            c.set_output(str(root))
            assert not w.overwrite.isChecked() and not w.overwrite.isVisible()
            w.out_reset.click()
            assert c.destination == (None, False)
            w.out_source.click()
            w.overwrite.click()
            QTest.qWait(100)
            assert w.width() == 1024 and w.config_scroll.horizontalScrollBar().maximum() == 0
            if screenshot:
                w.apply_appearance("light", persist=False)
                w.toast.hide()
                QTest.qWait(300)
                assert w.grab().save(str(ROOT / "previews" / "source-folder.png"))

            with patch("format_core.output.recycle_file", side_effect=recycle) as mock_recycle:
                QTimer.singleShot(0, lambda: respond(False))
                w.start.click()
                assert not c.active and not w.overwrite.isChecked() and len(confirmations) == 1
                mock_recycle.assert_not_called()
                w.overwrite.click()
                QTimer.singleShot(0, lambda: respond(True))
                w.start.click()
                assert c.active and len(confirmations) == 2
                until(lambda: not c.active, "image conversion did not finish")
                assert mock_recycle.call_count == 2
            for title, message, paths, default in confirmations:
                assert "2 个原文件" in title and "回收站" in message and "不会被覆盖" in message
                assert {str(first), str(second)} == set(paths.splitlines()) and default == "取消"
            assert not w.overwrite.isChecked() and old.read_bytes() == b"existing file"
            assert not first.exists() and second.exists() and backup.exists()
            for item, source in zip(c.items.values(), (first, second)):
                assert item.status == "done", item.error
                output, = map(Path, item.published)
                assert output.parent == source.parent and output != old
                with Image.open(output) as image:
                    assert image.format == "PNG" and image.size == (320, 240)
                assert ("可在回收站找回" if source == first else "已保留原文件") in item.source_notice
                card = w._cards[item.id]
                assert card.source_notice.isVisible() and card.source_notice.text() == item.source_notice
            assert w.findChild(QScrollArea, "queueScroll").horizontalScrollBar().maximum() == 0
            print("Qt output passed: 2 folders, explicit confirmation, cancel, safe collision, recycle and fallback.")
        finally:
            c.shutdown()
            w.hide()
            w.deleteLater()
            app.processEvents()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--screenshot", action="store_true")
    smoke(parser.parse_args().screenshot)
