"""Settings, persistence, live counters and two real audio jobs through the Qt workbench."""
import argparse
from pathlib import Path
import tempfile
from unittest.mock import patch

from PySide6.QtCore import QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton, QSlider

from desktop_ui.resources import load_resources
from desktop_ui.window import WorkbenchWindow
from format_core import discover_tools, workbench
from format_core.workbench import ResourceSettings
from tests.ui_native_smoke import ROOT, ffmpeg, until


def smoke(screenshots=False):
    app = QApplication([])
    tools = discover_tools()
    with tempfile.TemporaryDirectory(prefix="easyformat-resources-") as tmp:
        root = Path(tmp)
        prefs = QSettings(str(root / "prefs.ini"), QSettings.Format.IniFormat)
        prefs.setValue("conversion/resourcesV1", '{"max_parallel": -1}')
        window = WorkbenchWindow(settings=prefs, tools_dir=str(Path(tools.ffmpeg).parent))
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        window.resize(1024, 680)
        window.show()
        c = window.controller

        def click(name):
            button = window.findChild(QPushButton, name)
            assert button.isVisible() and button.isEnabled(), name
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
            app.processEvents()

        try:
            assert c.resources == ResourceSettings()
            until(lambda: c.tools and c.tools["ok"], "tools", 20)
            click("showSettings")
            dialog = window._tools_dialog
            editor = dialog.editor
            assert dialog.pages.currentIndex() == 0 and dialog.height() <= 680
            click("resourcesTab")
            assert editor.isVisible() and editor.cpu.value() == 100 and editor.gpu.value() == 80
            editor.priority.setCurrentIndex(editor.priority.findData("below_normal"))
            editor.parallel.setCurrentIndex(editor.parallel.findData(6))
            editor.gpuParallel.setCurrentIndex(editor.gpuParallel.findData(1))
            editor.findChild(QSlider, "cpuLimitSlider").setValue(45)
            editor.gpu.setValue(65)
            assert editor.findChild(QSlider, "gpuThresholdSlider").value() == 65
            policy = ResourceSettings(cpu_limit=45, priority="below_normal", max_parallel=6,
                                      gpu_threshold=65, gpu_parallel=1)
            assert c.resources == policy
            until(lambda: "GPU" in editor.load.text(), "missing live counters")
            if screenshots:
                for mode in ("dark", "light"):
                    window.apply_appearance(mode, persist=False)
                    QTest.qWait(100)
                    assert dialog.grab().save(str(ROOT / "previews" / f"resource-settings-{mode}.png"))
            click("settingsDone")
            assert not editor._timer.isActive()
            assert load_resources(QSettings(prefs.fileName(), QSettings.Format.IniFormat)) == policy
            sources = [root / f"音频{i}.mkv" for i in range(2)]
            for src in sources:
                ffmpeg(tools.ffmpeg, "-f", "lavfi", "-i", "sine=d=0.2", "-c:a", "flac", src)
            c.offer_paths([str(src) for src in sources])
            until(lambda: len(c.ready) == 2, "audio previews")
            with patch.object(workbench, "run_plan", wraps=workbench.run_plan) as run:
                c.start()
                assert c.active
                c.resources = ResourceSettings()
                until(lambda: not c.active, "audio did not finish", 30)
                assert all(i.status == "done" and Path(i.published[0]).is_file() for i in c.items.values()), [
                    i.error for i in c.items.values()]
                guards = [call.kwargs["resource_job"] for call in run.call_args_list]
                assert len(guards) == 2 and guards[0] is guards[1] and guards[0].cpu_limit == 45
            click("showSettings")
            click("resourcesTab")
            click("resetResources")
            click("settingsDone")
            assert c.resources == load_resources(prefs) == ResourceSettings()
            print("Qt resources passed: load sampling, persistence, reset, shared cap and two real FFmpeg outputs.")
        finally:
            window.close()
            c.shutdown()
            app.processEvents()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--screenshots", action="store_true")
    smoke(parser.parse_args().screenshots)
