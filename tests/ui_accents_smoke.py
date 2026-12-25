"""Exercise packaged accent changes with a live queue and disposable preferences."""
import argparse
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractButton, QApplication, QComboBox, QProgressBar

from desktop_ui.accents import ACCENTS
from desktop_ui.i18n import language
from desktop_ui.theme import colors_for
from desktop_ui.window import WorkbenchWindow
from format_core import discover_tools
from tests.ui_native_smoke import ROOT, ffmpeg, until


def smoke(screenshots=False):
    app = QApplication.instance() or QApplication([])
    tools = discover_tools()
    # A stationary progress indicator lets us check the painted fill of the
    # same widget across all colors without tying the test to encoder speed.
    progress = QProgressBar()
    progress.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    progress.setTextVisible(False)
    progress.setFixedSize(300, 8)
    progress.setValue(50)
    progress.show()
    with tempfile.TemporaryDirectory() as tmp, patch.object(sys, "frozen", True, create=True):
        root = Path(tmp)
        preferences = root / "settings.ini"

        def open_window():
            prefs = QSettings(str(preferences), QSettings.Format.IniFormat)
            view = WorkbenchWindow(settings=prefs, tools_dir=str(Path(tools.ffmpeg).parent))
            view.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
            view.resize(1280, 800)
            view.show()
            return view

        def close_window(view):
            view.hide()
            view.controller.shutdown()
            view.deleteLater()
            app.processEvents()

        def click(name):
            button, = w.findChildren(QAbstractButton, name)
            assert button.isEnabled() and button.isVisible(), name
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
            app.processEvents()

        def select(name, value):
            control = w.findChild(QComboBox, name)
            index = control.findData(value)
            assert index >= 0 and control.isEnabled(), (name, value)
            control.setCurrentIndex(index)
            app.processEvents()

        def capture(widget, name):
            if screenshots:
                QTest.qWait(140)
                assert widget.grab().save(str(ROOT / "previews" / f"{name}.png"))

        def check_applied(mode, key):
            assert (w.mode, w.accent) == (mode, key)
            expected = colors_for(mode, key)
            assert w.colors == expected
            assert app.palette().color(QPalette.ColorRole.Link) == QColor(expected["accent_ink"])
            assert app.palette().color(QPalette.ColorRole.Highlight) == QColor(expected["selected"])
            image = progress.grab().toImage()
            fill = image.pixelColor(image.width() // 4, image.height() // 2)
            assert fill == QColor(expected["primary"]), (mode, key, fill.name())
            assert w.settings.value("appearance/accent", "gold") == key
            if w._tools_dialog is not None and w._tools_dialog.isVisible():
                for name in ("light", "dark"):
                    control = w.findChild(QAbstractButton, "appearance-" + name)
                    assert control.isChecked() == (name == mode), (mode, name)
                for name in ACCENTS:
                    swatch = w.findChild(QAbstractButton, "accent-" + name)
                    assert swatch.isChecked() == (name == key), (name, key)
                    assert swatch.accessibleName() == swatch.text() and swatch.text()

        prefs = QSettings(str(preferences), QSettings.Format.IniFormat)
        prefs.setValue("appearance/language", "zh_CN")
        prefs.setValue("appearance/theme", "light")
        prefs.sync()
        w = open_window()
        try:
            check_applied("light", "gold")
            c = w.controller
            until(lambda: c.tools is not None, "tools not ready", 35)
            assert c.tools["ok"], c.tools
            inputs = []
            for title, rate in (("春日序曲", 96000), ("雨后森林", 48000), ("海边的风", 44100)):
                path = root / (title + ".wav")
                ffmpeg(tools.ffmpeg, "-f", "lavfi", "-i", f"sine=sample_rate={rate}:duration=4",
                       "-ac", 2, "-c:a", "pcm_s24le", path)
                inputs.append(str(path))
            c.offer_paths(inputs)
            until(lambda: len(c.ready) == len(inputs), "files did not import")
            click("mode-transcode")
            click("target-mp3")
            select("audioSampleRate", 44100)
            select("audioBitrate", 192)
            until(lambda: c.selected.ready, "MP3 preview not ready")
            c.toggle_priority(c.selected.id)
            w.toast.hide()

            def state():
                return (c.selected_id, c.destination, [
                    (i.id, i.revision, i.request.copy(), i.priority, i.status, id(i.plan))
                    for i in c.items.values()
                ])

            initial = state()
            for mode in ("light", "dark"):
                if mode == "dark":
                    click("darkTheme")
                    check_applied(mode, "blue")
                click("showSettings")
                dialog = w._tools_dialog
                click("appearanceTab")
                click("appearance-" + mode)  # Clicking the current mode must keep it selected.
                check_applied(mode, w.accent)
                for key in ACCENTS:
                    click("accent-" + key)
                    check_applied(mode, key)
                    assert w.controller is c and state() == initial
                    assert dialog.isVisible()
                click("accent-blue" if mode == "light" else "accent-violet")
                capture(dialog, "accents-" + mode)
                click("settingsDone")
                if mode == "light":
                    capture(w, "accent-workbench")

            click("showSettings")
            click("generalTab")
            select("interfaceLanguage", "en")
            assert language() == "en" and state() == initial
            check_applied("dark", "violet")
            click("appearanceTab")
            dialog.resize(520, 620)
            app.processEvents()
            for key in ACCENTS:
                swatch = dialog.findChild(QAbstractButton, "accent-" + key)
                assert swatch.isVisible() and swatch.fontMetrics().horizontalAdvance(swatch.text()) <= swatch.width()
            click("settingsDone")
            w.settings.sync()
        finally:
            close_window(w)

        w = open_window()
        try:
            assert language() == "en"
            check_applied("dark", "violet")
            click("showSettings")
            click("appearanceTab")
            click("resetAccent")
            check_applied("dark", "gold")
            click("appearance-light")
            check_applied("light", "gold")
            click("appearance-dark")
            check_applied("dark", "gold")
            click("settingsDone")
            click("lightTheme")
            check_applied("light", "gold")
        finally:
            close_window(w)
            progress.close()
    print("OK  16 accents in both modes, queue, language switch, restart and reset")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--screenshots", action="store_true")
    smoke(parser.parse_args().screenshots)
