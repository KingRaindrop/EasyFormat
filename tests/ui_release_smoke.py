"""Exercise the PyInstaller workbench header without touching user preferences."""
import argparse
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

from PIL import Image
from PySide6.QtCore import QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QPushButton

from desktop_ui.i18n import set_language
from desktop_ui.window import WorkbenchWindow
from tests.ui_native_smoke import ROOT, until


def run(screenshots=False):
    app = QApplication.instance() or QApplication([])
    with tempfile.TemporaryDirectory() as tmp, patch.object(sys, "frozen", True, create=True):
        prefs = QSettings(str(Path(tmp) / "settings.ini"), QSettings.Format.IniFormat)
        prefs.setValue("appearance/language", "zh_CN")
        view = WorkbenchWindow(settings=prefs)
        view.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        view.resize(1280, 800)
        view.show()
        c = view.controller
        try:
            until(lambda: c.tools is not None, "tool detection did not finish", 35)
            view.apply_appearance("light", persist=False)
            for language, caption in (("zh_CN", "添加文件"), ("en", "Add files")):
                if language == "en":
                    set_language(language)
                    view.retranslate()
                QTest.qWait(80)
                assert not view.findChildren(QPushButton, "addDemo")
                add, = view.findChildren(QPushButton, "addFiles")
                assert add.isVisible() and add.isEnabled() and add.text() == caption
                assert not c.items
                if screenshots:
                    assert view.grab().save(str(ROOT / "previews" / f"release-{language}.png"))

            # The remaining action must still open the picker and add a real file.
            source = Path(tmp) / "双语样片.png"
            Image.new("RGB", (16, 16)).save(source)
            with patch.object(QFileDialog, "getOpenFileNames", return_value=([str(source)], "")):
                add.click()
            until(lambda: c.selected and c.selected.status != "probing", "image did not import")
            assert not c.selected.is_demo and c.selected.name == source.name
            if c.tools.get("ok"):
                assert c.selected.ready, c.selected.error
        finally:
            view.hide()
            c.shutdown()
            view.deleteLater()
            app.processEvents()
    print("OK  packaged UI has no demo action after launch or language change, file import works")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--screenshots", action="store_true")
    run(parser.parse_args().screenshots)
