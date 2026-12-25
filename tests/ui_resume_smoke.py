"""Resume with two fresh Qt workbenches, isolated preferences and actual FFmpeg."""
from __future__ import annotations

import argparse
import tempfile
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QScrollArea

from desktop_ui.controller import request_for
from desktop_ui.recovery import Recovery
from desktop_ui.window import WorkbenchWindow
from format_core import discover_tools
from format_core.execute import _run_ffmpeg
from tests.ui_native_smoke import ROOT, ffmpeg, ffprobe, until


def smoke(screenshot: bool) -> None:
    tools = discover_tools()
    app = QApplication([])
    with tempfile.TemporaryDirectory(prefix="easyformat-restart-") as temp:
        root = Path(temp)
        src, out = root / "视频样片 · 1080p.mp4", root / ("已转换" if screenshot else "成品")
        destination = None if screenshot else str(out)
        out.mkdir()
        ffmpeg(tools.ffmpeg, "-f", "lavfi", "-i", "testsrc2=size=1920x1080:r=30:d=16",
               "-f", "lavfi", "-i", "sine=sample_rate=48000:duration=16",
               "-c:v", "libx264", "-preset", "ultrafast", "-crf", "18", "-c:a", "aac", src)

        def window():
            prefs = QSettings(str(root / "prefs.ini"), QSettings.Format.IniFormat)
            prefs.setValue("appearance/language", "zh_CN")
            # Exercise the production INI path without touching a user's
            # registry preferences or pending video conversions.
            with patch("desktop_ui.window.QSettings", return_value=prefs), \
                    patch("desktop_ui.recovery.QStandardPaths.writableLocation", return_value=str(root)):
                w = WorkbenchWindow(tools_dir=str(Path(tools.ffmpeg).parent))
            w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
            w.resize(1024, 700)
            w.show()
            until(lambda: w.controller.tools and not w.controller.tools_busy, "tools not ready", 25)
            return w

        def close(w):
            w.controller.shutdown()
            w.hide()
            w.deleteLater()
            app.processEvents()

        def saved():
            return ((item.progress or {}).get("resume") or {}).get("saved", 0)

        def gate(args, cancel, progress, **options):
            # Control the completion order on fast machines. Part 0 is encoded
            # normally, while the others wait for the actual Cancel button.
            if "-frames:0" in args and Path(args[-1]).name != "part-0.mp4":
                cancel.wait(20)
            _run_ffmpeg(args, cancel, progress, **options)

        w = window()
        try:
            c = w.controller
            c.offer_paths([str(src)])
            until(lambda: c.selected and c.selected.media, "source not probed")
            item = c.selected
            req = {**request_for("transcode"), "video_codec": "hevc", "video_acceleration": "cpu",
                   "video_rate_mode": "quality", "video_width": 1280, "video_height": 720,
                   "video_threads": 12, "video_segments": 4}
            c.change(item, req)
            c.set_output(destination)
            until(lambda: item.ready, "CPU plan not ready")
            with patch("format_core.execute._run_ffmpeg", side_effect=gate):
                w.start.click()
                until(lambda: saved() == 1 or not c.active, "no completed segment", 30)
                assert saved() == 1 and c.active, (item.progress, item.error)
                w.cancel.click()
                until(lambda: not c.active, "cancel failed")
            assert item.status == "cancelled" and saved() == 1, item.error
            assert "已保存 1/4 段" in w.findChild(QLabel, "videoResume").text()
            assert w.start.isEnabled() and w.start.text() == "继续转换"
            assert w.recovery_panel.isVisible() and not list(out.glob("*.mp4"))
            assert (root / "EasyFormat" / "recovery.ini").is_file()
            assert w.findChild(QScrollArea, "queueScroll").horizontalScrollBar().maximum() == 0
        finally:
            close(w)
        w = window()
        try:
            c = w.controller
            assert not c.items and not c.active and w.restore.isEnabled() and w.restore.isVisible()
            w.restore.click()
            until(lambda: c.selected and c.selected.ready, "restored preview not ready")
            item = c.selected
            assert not c.active and not w.recovery_panel.isVisible()
            assert item.path == str(src) and c.out_dir == destination and item.request == req
            assert "核验" in w.findChild(QLabel, "videoResume").text()
            assert w.config_scroll.horizontalScrollBar().maximum() == 0
            if screenshot:
                w.resize(1310, 1080)
                w.apply_appearance("light", persist=False)
            w.toast.hide()
            w.start.click()
            until(lambda: ((item.progress or {}).get("resume") or {}).get("reused") == 1 or not c.active,
                  "no restored segments", 30)
            assert "已复用 1 段" in w.findChild(QLabel, "videoResume").text(), item.progress
            if screenshot:
                QTest.qWait(320)
                assert w.grab().save(str(ROOT / "previews" / "video-resume.png"))
            until(lambda: not c.active, "resume did not finish", 60)
            assert item.status == "done", item.error
            assert item.progress["resume"]["reused"] == 1
            assert not Recovery(c.recovery.settings).records and not list(out.glob(".easyformat-resume/*"))
            output, = out.glob("*.mp4")
            video, audio = ffprobe(tools.ffprobe, "-count_frames", "-show_streams", output)["streams"]
            assert (video["codec_name"], video["nb_read_frames"], audio["codec_name"]) == ("hevc", "480", "aac")
            def packets(path):
                return ffmpeg(tools.ffmpeg, "-i", path, "-map", "0:a:0", "-c", "copy", "-f", "hash", "-")
            assert packets(src) == packets(output)
            print("Qt restart passed: recovered 1/4 segments, 480 decoded HEVC frames and byte-identical AAC.")
        finally:
            close(w)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--screenshot", action="store_true")
    smoke(parser.parse_args().screenshot)
