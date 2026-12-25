"""Switch the native UI during a real conversion, using only temporary preferences."""
import argparse
import tempfile
from pathlib import Path

from PySide6.QtCore import QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QCheckBox, QComboBox, QPushButton, QSpinBox

from desktop_ui.i18n import SYSTEM, language, preference, resolve_language
from desktop_ui.window import WorkbenchWindow
from format_core import discover_tools
from format_core.explorer_menu import ExplorerMenu
from tests.test_explorer_menu import MemoryRegistry
from tests.ui_native_smoke import ROOT, ffmpeg, ffprobe, until


def run(screenshots=False):
    app = QApplication.instance() or QApplication([])
    tools = discover_tools()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        source = root / "双语样片.mkv"  # A real file with the same name as the localized demo.
        output = root / "输出"
        output.mkdir()
        ffmpeg(tools.ffmpeg, "-f", "lavfi", "-i", "testsrc2=size=960x540:rate=24:duration=8",
               "-c:v", "libx264", "-preset", "ultrafast", source)

        def window():
            settings = QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat)
            menu = ExplorerMenu('"test-app.exe" --open="%1"', frozenset({"mkv"}), registry=MemoryRegistry())
            view = WorkbenchWindow(settings=settings, explorer_menu=menu)
            view.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
            view.resize(1280, 800)
            view.show()
            return view

        def click(view, name):
            btn = view.findChild(QPushButton, name)
            assert btn and btn.isEnabled(), name
            btn.click()

        def switch(view, code):
            dialog = view._tools_dialog
            combo = dialog.findChild(QComboBox, "interfaceLanguage")
            assert combo.isEnabled() and dialog.isVisible()
            index = combo.findData(code)
            assert index >= 0
            combo.setCurrentIndex(index)
            QTest.qWait(45)
            assert dialog.isVisible() and dialog.language_choice.currentData() == code
            assert len(dialog.findChildren(QComboBox, "interfaceLanguage")) == 1
            assert len(view.findChildren(QPushButton, "showSettings")) == 1
            assert preference(view.settings) == code and language() == resolve_language(code)
            english = language() == "en"
            assert view.windowTitle().startswith("EasyFormat" if english else "格式工厂")
            assert dialog.tabs.button(0).text() == ("General and engines" if english else "常规与引擎")
            assert dialog.editor.priority.currentData() == view.controller.resources.priority

        w = window()
        c = w.controller
        try:
            assert preference(w.settings) == SYSTEM
            assert language() == resolve_language(SYSTEM)
            until(lambda: c.tools is not None, "tools not ready", 35)
            assert c.tools["ok"], c.tools
            w.apply_appearance("light", persist=False)
            click(w, "addDemo")
            until(lambda: c.selected and c.selected.status == "ready", "demo not ready")
            demo = c.selected
            click(w, "showSettings")
            d = w._tools_dialog
            d.directory.setText(str(root / "待确认"))
            switch(w, "en")
            assert d.directory.text() == str(root / "待确认")
            assert demo.name == "Bilingual sample.mkv" and c.selected is demo
            assert "Hardware video encoding" in d.report.toPlainText()
            click(w, "resourcesTab")
            d.editor.cpu.setValue(79)
            click(w, "generalTab")
            switch(w, "zh_CN")
            assert d.editor.cpu.value() == 79 and demo.name == source.name
            switch(w, SYSTEM)
            switch(w, "en")
            d.directory.clear()
            until(lambda: not d.menu_busy, "menu check did not finish")
            if screenshots:
                QTest.qWait(120)
                assert d.grab().save(str(ROOT / "previews/language-settings.png"))
            click(w, "settingsDone")
            QTest.qWait(100)
            if screenshots:
                assert w.grab().save(str(ROOT / "previews/workbench-en.png"))
            c.remove(demo.id)
            c.offer_paths([str(source)])
            until(lambda: c.selected and c.selected.media, "source did not probe")
            item = c.selected
            assert item.name == source.name and not item.is_demo
            click(w, "mode-transcode")
            until(lambda: item.ready, "transcode not ready")
            click(w, "videoToggle")
            accel = w.findChild(QComboBox, "videoAcceleration")
            accel.setCurrentIndex(accel.findData("cpu"))
            w.findChild(QCheckBox, "videoCpuAuto").click()
            w.findChild(QSpinBox, "videoThreads").setValue(1)
            until(lambda: item.ready, "CPU transcode not ready")
            c.set_output(None, source_folder=True)
            assert w.overwrite.isEnabled()
            w.overwrite.setChecked(True)
            click(w, "showSettings")
            switch(w, "zh_CN")
            assert w.overwrite.isChecked() and c.source_folder
            click(w, "settingsDone")
            c.set_output(str(output))
            assert not w.overwrite.isChecked()
            request = item.request.copy()
            assert request.get("video_threads") == 1
            click(w, "startBatch")
            until(lambda: c.job_id and item.status == "running", "conversion did not start")
            job_id = c.job_id
            click(w, "showSettings")
            assert not d.directory.isEnabled()
            switch(w, "en")
            assert w.controller is c and c.job_id == job_id and c.active
            assert c.selected is item and item.request == request and item.video_expanded
            assert c.out_dir == str(output) and item.name == source.name
            click(w, "settingsDone")
            until(lambda: not c.active, "conversion stalled after language switch", 60)
            assert item.status == "done", item.error
            result, = output.iterdir()
            assert result.suffix == ".mp4" and source.is_file()
            assert ffprobe(tools.ffprobe, "-show_streams", result)["streams"][0]["codec_name"] == "h264"
        finally:
            w.hide()
            c.shutdown()
            w.deleteLater()
            app.processEvents()

        w = window()
        try:
            assert language() == "en" and w.windowTitle().startswith("EasyFormat")
            assert w.controller.resources.cpu_limit == 79
            click(w, "showSettings")
            switch(w, SYSTEM)
            assert w._tools_dialog.language_choice.currentData() == SYSTEM
            click(w, "settingsDone")
        finally:
            w.hide()
            w.controller.shutdown()
        print("OK  system, English, Chinese, live CPU conversion, state preservation and restart")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--screenshots", action="store_true")
    run(parser.parse_args().screenshots)
