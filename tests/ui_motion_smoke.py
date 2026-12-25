"""Check the actual Qt transitions against rapid input and delayed plans."""
from __future__ import annotations

import argparse
from contextlib import nullcontext
import os
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QRect, QSettings, Qt
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QCheckBox, QFrame, QLabel, QPushButton, QTableWidget

from desktop_ui.motion import MOTION_SETTING, SlidingRail
from desktop_ui.window import WorkbenchWindow
from format_core import discover_tools
from tests.ui_native_smoke import ROOT, ffmpeg, until


def check(tools_dir: str | None, preview: bool = False, scratch: Path | None = None) -> None:
    app = QApplication([])
    tools = discover_tools(tools_dir)
    if scratch is not None:
        scratch.mkdir(exist_ok=False)
    with (nullcontext(scratch) if scratch is not None else tempfile.TemporaryDirectory(prefix="easyformat-motion-")) as temp:
        root = Path(temp).resolve()
        source = root / "切换动画.mp4"
        ffmpeg(tools.ffmpeg, "-f", "lavfi", "-i", "testsrc2=size=128x96:rate=15:duration=0.8",
               "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=0.8",
               "-c:v", "libx264", "-c:a", "aac", source)
        prefs = QSettings(str(root / "workbench.ini"), QSettings.Format.IniFormat)
        prefs.setValue("appearance/language", "zh_CN")
        with patch("desktop_ui.motion.system_animations_enabled", return_value=True) as system_motion:
            window = WorkbenchWindow(tools_dir=tools_dir, settings=prefs)
            window.resize(1380, 850)
            window.show()
            c, motion = window.controller, window.motion
            release = threading.Event()
            try:
                c.offer_paths([str(source)])
                until(lambda: c.selected is not None and c.selected.ready, "sample was not ready")
                item = c.selected
                def button(name):
                    result = window.findChild(QPushButton, name)
                    assert result and result.isEnabled(), name
                    return result
                def click(name):
                    QTest.mouseClick(button(name), Qt.MouseButton.LeftButton)
                def rail(name="operationModeRail"):
                    result = window.findChild(SlidingRail, name)
                    assert result is not None, name
                    result.layout().activate()
                    return result
                mode_rail = rail()
                until(mode_rail.isVisible, "initial mode rail never appeared")
                QTest.qWait(35)
                before = rail().indicator_rect().center().x()
                original_preview_height = window.findChild(QFrame, "planPreview").sizeHint().height()
                table = window.findChild(QTableWidget, "trackMatrix")
                assert "COPY" in table.item(1, 4).text()
                finished = threading.Event()
                actual_plan = c.service.build_plan
                def paused_plan(payload):
                    assert release.wait(15), "the preview gate was not released"
                    result = actual_plan(payload)
                    finished.set()
                    return result
                with patch.object(c.service, "build_plan", paused_plan):
                    click("mode-transcode")
                    assert item.request["mode"] == "transcode" and not window.start.isEnabled()
                    assert item.plan is None and rail() is mode_rail and mode_rail.animating
                    pending = window.findChild(QFrame, "planPreview")
                    assert pending.minimumHeight() >= original_preview_height
                    assert not any("预览指纹" in lbl.text() for lbl in pending.findChildren(QLabel))
                    assert pending.findChild(QTableWidget, "trackMatrix") is table
                    assert all(table.item(row, 4).text() == "等待预览" for row in range(table.rowCount()))
                    assert not any(lbl.property("tone") == "output" for lbl in pending.findChildren(QLabel))
                    initial = rail().indicator_rect().center().x()
                    assert abs(initial - before) < 4, (initial, before)
                    mode_rail._anim.setCurrentTime(35)
                    mid = rail().indicator_rect().center().x()
                    assert mid > initial + 5
                    for elapsed in (35, 80, 174):
                        mode_rail._anim.setCurrentTime(elapsed)
                        bar = rail()
                        scene = bar.grab().toImage()
                        scale = bar.devicePixelRatioF()
                        selected = QColor(window.colors["selected"])
                        background = QColor(window.colors["subtle"])
                        rect = bar.indicator_rect()
                        y = round((rect.y() + 5) * scale)
                        xs = [x for x in range(scene.width()) if scene.pixelColor(x, y) == selected]
                        assert xs and xs == list(range(xs[0], xs[-1] + 1)), "multiple highlight fills"
                        for x in (initial, mid):
                            if x < rect.left() - 2 or x > rect.right() + 2:
                                assert scene.pixelColor(round(x * scale), y) == background, "old highlight was not cleared"
                    # Freeze a halfway frame and resize the actual workbench. The
                    # indicator must keep its fractional position in the new layout.
                    mode_rail._anim.setCurrentTime(35)
                    mode_rail._anim.pause()
                    start_btn, end_btn = button("mode-extract"), button("mode-transcode")
                    center = lambda btn: btn.geometry().x() + btn.width() / 2
                    def fraction():
                        return (rail().indicator_rect().center().x() - center(start_btn)) / (center(end_btn) - center(start_btn))
                    ratio = fraction()
                    old_width = rail().width()
                    old_size = window.size()
                    window.resize(window.width() + 180, window.height())
                    app.processEvents()
                    assert rail().width() != old_width and 0 < ratio < 1
                    assert abs(fraction() - ratio) < .005, "resize displaced the indicator"
                    window.resize(old_size)
                    app.processEvents()
                    mid = rail().indicator_rect().center().x()
                    mode_rail._anim.resume()
                    click("mode-remux")  # Reverse from the current highlight, not its previous destination.
                    assert abs(rail().indicator_rect().center().x() - mid) < 5
                    click("mode-transcode")
                    target_rail = rail("targetFormatRail")
                    codec_rail = rail("videoCodecRail")
                    target_btn = button("target-mkv")
                    until(lambda: target_btn.isVisible() and codec_rail.isVisible(), "new transcode rows never appeared")
                    click("target-mkv")
                    assert target_rail.animating and target_btn is button("target-mkv")
                    click("target-mp4")
                    click("videoCodec-hevc")
                    assert codec_rail.animating and codec_rail is rail("videoCodecRail")
                    for row in (target_rail, codec_rail):
                        for millis in (40, 90, 140):
                            row._anim.setCurrentTime(millis)
                            rect = row.indicator_rect()
                            image = row.grab().toImage()
                            scale = row.devicePixelRatioF()
                            y = round((rect.top() + 5) * scale)
                            xs = [x for x in range(image.width()) if image.pixelColor(x,y) == QColor(window.colors["selected"])]
                            assert xs and xs == list(range(xs[0],xs[-1]+1)), "duplicate or missing chip highlight"
                    final_revision = item.revision
                    assert (item.request["mode"], item.request["target"], item.request["video_codec"]) == ("transcode", "mp4", "hevc")
                    assert item.plan is None and not window.start.isEnabled()
                    release.set()
                    until(lambda: finished.is_set() and item.ready, "latest HEVC preview did not arrive")
                assert rail() is mode_rail and rail("targetFormatRail") is target_rail and rail("videoCodecRail") is codec_rail
                area = window.findChild(QFrame, "planPreview")
                assert area.minimumHeight() == 0, "temporary reserved space survived the new plan"
                assert area.graphicsEffect() is None, "preview must never use an opacity layer"
                assert item.revision == final_revision and window.start.isEnabled()
                assert item.plan["outputs"][0]["tracks"][0]["codec"] == "hevc"
                assert area.findChild(QTableWidget, "trackMatrix") is table
                assert "HEVC" in table.item(0, 4).text() and "COPY" in table.item(1, 4).text()

                key_button = button("mode-extract")
                key_button.setFocus(Qt.FocusReason.TabFocusReason)
                QTest.keyClick(key_button, Qt.Key.Key_Space)
                assert item.request["mode"] == "extract" and button("mode-extract").isChecked()
                until(lambda: item.ready, "keyboard mode switch did not replan")
                until(lambda: QApplication.focusWidget() is button("mode-extract"), "keyboard focus was lost after replan")

                click("showSettings")
                toggle = window.findChild(QCheckBox, "switchMotionToggle")
                assert toggle.isChecked()
                toggle.click()
                assert not prefs.value(MOTION_SETTING, True, type=bool) and not mode_rail.animating
                window._tools_dialog.accept()
                click("mode-transcode")
                assert not rail().animating and rail().indicator_rect().toRect() == button("mode-transcode").geometry()
                until(lambda: item.ready, "disabled transition changed planning behavior")
                assert window.findChild(QFrame, "planPreview").graphicsEffect() is None

                motion.set_preference(True)
                system_motion.return_value = False
                click("target-mkv")
                assert item.request["target"] == "mkv" and not rail("targetFormatRail").animating
                until(lambda: item.ready, "Windows reduced motion changed planning behavior")
                assert window.findChild(QFrame, "planPreview").graphicsEffect() is None
                system_motion.return_value = True

                if preview:
                    save_preview(window, click)
                print("Native motion: single highlight with clean background, slide reversal, rapid clicks, opaque live preview, keyboard and reduced-motion preferences passed.")
            finally:
                release.set()
                c.shutdown()
                window.hide()
                app.processEvents()


def save_preview(window, click) -> None:
    from PIL import Image
    from PySide6.QtGui import QImage

    window.apply_appearance("dark", persist=False)
    click("target-mp4")
    until(lambda: window.controller.selected.ready, "preview sample never became ready")
    QTest.qWait(170)
    viewport = window.config_scroll.viewport()
    size = viewport.size()
    crop = QRect(7, 53, min(size.width() - 14, 980), min(size.height() - 53, 430))
    crop.moveTopLeft(viewport.mapTo(window, crop.topLeft()))
    frames = []
    delays = []

    def capture(delay):
        frames.append(window.grab(crop).toImage().convertToFormat(QImage.Format.Format_RGBA8888))
        delays.append(delay)

    capture(420)
    for name in ("mode-extract", "mode-transcode", "target-mkv"):
        click(name)
        for _ in range(10):
            QTest.qWait(18)
            capture(20)
        until(lambda: window.controller.selected.ready, f"{name} did not finish for capture")
        QTest.qWait(150)
        capture(480)
    images = [Image.frombytes("RGBA", (frame.width(), frame.height()), frame.constBits()).convert("RGB") for frame in frames]
    images[0].save(ROOT / "previews" / "native-switch-clean.gif", save_all=True, append_images=images[1:],
                   duration=delays, loop=0, optimize=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tools-dir", default=os.environ.get("FORMAT_FACTORY_FFMPEG_DIR"))
    parser.add_argument("--preview", action="store_true")
    parser.add_argument("--scratch", type=Path, help="Create and retain a new scratch directory (must not exist).")
    args = parser.parse_args()
    check(args.tools_dir, args.preview, args.scratch)
