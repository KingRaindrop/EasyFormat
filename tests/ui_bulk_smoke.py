"""Real Qt pagination, batch settings and 1,000 local image conversions."""
from __future__ import annotations

import argparse
import os
import tempfile
import time
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QEventLoop, QSettings, QTimer
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton

from desktop_ui.controller import MAX_FILES
from desktop_ui.window import WorkbenchWindow


def wait_until(predicate, seconds: int = 120) -> None:
    loop = QEventLoop()
    check = QTimer(loop, interval=10)
    check.timeout.connect(lambda: loop.quit() if predicate() else None)
    deadline = QTimer(loop, interval=seconds * 1000, singleShot=True)
    deadline.timeout.connect(loop.quit)
    check.start()
    deadline.start()
    loop.exec()
    assert predicate(), "Qt operation timed out"


def smoke(tools_dir: str | None, screenshot: Path | None) -> None:
    app = QApplication([])
    if app.platformName() == "offscreen" and os.name == "nt":
        fonts = Path(os.environ["SystemRoot"]) / "Fonts"
        for name in ("msyh.ttc", "msyhbd.ttc", "segoeui.ttf", "consola.ttf"):
            QFontDatabase.addApplicationFont(str(fonts / name))
    with tempfile.TemporaryDirectory(prefix="easyformat-bulk-") as temp:
        root = Path(temp)
        paths = [root / f"照片-{i:04}.png" for i in range(1, MAX_FILES + 1)]
        Image.new("RGB", (16, 12), (1, 123, 45)).save(paths[0])
        original = paths[0].read_bytes()
        for path in paths[1:]:
            path.write_bytes(original)
        prefs = QSettings(str(root / "prefs.ini"), QSettings.Format.IniFormat)
        prefs.setValue("appearance/language", "zh_CN")
        window = WorkbenchWindow(tools_dir=tools_dir, settings=prefs)
        c = window.controller
        window.resize(1024, 680)
        window.show()
        try:
            wait_until(lambda: c.tools is not None)
            assert c.tools["ok"], c.tools
            start = time.monotonic()
            ticks = []
            timer = QTimer(window, interval=20)
            timer.timeout.connect(lambda: ticks.append(time.monotonic()))
            timer.start()
            c.offer_paths(list(map(str, paths)))
            imported = time.monotonic()
            assert len(window._cards) == 20 and window.page.count() == 50
            wait_until(lambda: not c.analyzing)
            previewed = time.monotonic()
            assert len(c.ready) == MAX_FILES and len(ticks) > 1
            window.next_page.click()
            assert c.selected.name == paths[20].name
            window.prev_page.click()
            assert c.selected.name == paths[0].name
            window.page.setCurrentIndex(49)
            assert c.selected.name == paths[980].name and len(window._cards) == 20
            c.toggle_priority(c.selected.id)
            assert "优先" in window._cards[c.selected.id].status.text()
            window.findChild(QPushButton, "target-bmp").click()
            wait_until(lambda: c.selected.ready)
            assert window.apply_similar.isEnabled()
            assert window.width() == 1024 and window.height() == 680, window.size()
            if screenshot:
                window.resize(1200, 780)
                app.processEvents()
                assert window.grab().save(str(screenshot))
                window.resize(1024, 680)

            def accept():
                dialog = app.activeModalWidget()
                assert isinstance(dialog, QMessageBox) and "999" in dialog.text()
                next(b for b in dialog.buttons() if b.text() == "应用并预览").click()

            QTimer.singleShot(0, accept)
            window.apply_similar.click()
            wait_until(lambda: not c.analyzing)
            assert len(c.ready) == MAX_FILES and all(i.request["target"] == "bmp" for i in c.ready)
            assert c.start_items[0] is c.selected
            converting = time.monotonic()
            window.start.click()
            assert c.active and not window.apply_similar.isEnabled()
            wait_until(lambda: not c.active)
            end = time.monotonic()
            timer.stop()
            assert all(i.status == "done" for i in c.items.values()), c.selected.error
            results = list((root / "已转换").glob("*.bmp"))
            assert len(results) == MAX_FILES
            assert all(p.read_bytes() == original for p in paths)
            with Image.open(results[0]) as image:
                assert image.getpixel((0, 0)) == (1, 123, 45)
            assert window.width() == 1024 and window.height() == 680, window.size()
            window.clear.click()
            assert not c.items and not window._cards and not window.pages.isVisible()
            print(f"{MAX_FILES} images. Import {(imported - start) * 1000:.0f} ms. "
                  f"Preview {previewed - imported:.2f} s. Batch conversion {end - converting:.2f} s. "
                  f"Qt heartbeats {len(ticks)}. Max gap {max(b - a for a, b in zip(ticks, ticks[1:])) * 1000:.0f} ms.")
        finally:
            c.shutdown()
            window.hide()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--tools-dir", default=os.environ.get("FORMAT_FACTORY_FFMPEG_DIR"))
    parser.add_argument("--screenshot", type=Path)
    args = parser.parse_args()
    smoke(args.tools_dir, args.screenshot)
