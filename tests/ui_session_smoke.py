"""Close a disposable process immediately after its first output, then recover through Qt."""
from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch
import subprocess
import sys
import tempfile

from PIL import Image
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QDialog, QPushButton

from desktop_ui.controller import request_for
from desktop_ui.session import QueueSession
from desktop_ui.window import WorkbenchWindow
from format_core.workbench import ResourceSettings
from tests.ui_native_smoke import ROOT, ffmpeg, ffprobe, until


def window(root, language="zh_CN"):
    prefs = QSettings(str(root / "prefs.ini"), QSettings.Format.IniFormat)
    prefs.setValue("appearance/language", language)
    prefs.setValue("appearance/theme", "light")
    view = WorkbenchWindow(settings=prefs)
    view.show()
    return view


def interrupt(root: Path):
    app = QApplication([])
    view = window(root)
    c = view.controller
    until(lambda: c.tools, "tools", 30)
    c.offer_paths([str(root / f"输入 {i}.png") for i in range(5)])
    until(lambda: len(c.ready) == 5, "initial preview")
    rows = list(c.items.values())
    c.toggle_priority(rows[1].id)
    c.toggle_priority(rows[2].id)
    for item in rows:
        c.change(item, request_for("transcode", "bmp"))
    if (root / "source-mode").is_file():
        c.set_output(None, source_folder=True)
    else:
        c.set_output(str(root / "输出"))
    c.resources = ResourceSettings(max_parallel=1)
    until(lambda: len(c.ready) == 5, "BMP preview")
    original = c.session.checkpoint

    def stop_after_first(key, state):
        original(key, state)
        if state == "done":
            # Simulate a lost process before the UI consumes its next job event.
            os._exit(47)

    c.session.checkpoint = stop_after_first
    view.start.click()
    assert c.active
    c.offer_paths([str(root / "输入 5.png")])
    until(lambda: not c.active, "the interrupt did not run")
    raise AssertionError("test batch did not checkpoint")


def smoke(screenshot=False):
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with tempfile.TemporaryDirectory(prefix="easyformat-queue-") as temp:
        root = Path(temp)
        output = root if screenshot else root / "输出"
        if screenshot:
            (root / "source-mode").touch()
        else:
            output.mkdir()
        for i in range(6):
            Image.new("RGB", (34, 24), (i, 4, 99)).save(root / f"输入 {i}.png")
        child = subprocess.run([sys.executable, "-B", "-m", "tests.ui_session_smoke", "--child", str(root)],
                               cwd=ROOT, env=dict(os.environ, QT_QPA_PLATFORM="offscreen"), timeout=60)
        assert child.returncode == 47, child
        journal = QueueSession(root)
        snapshot = journal.load()
        assert [row.state for row in snapshot.rows] == ["active", "done", "active", "active", "active", "draft"]
        assert len(list(output.glob("*.bmp"))) == 1
        first = next(output.glob("*.bmp"))
        before = first.read_bytes(), first.stat().st_mtime_ns
        # A later edit, a missing file and a deferred import must not be part of the resumed batch.
        Image.new("RGB", (100, 100), (2, 6, 110)).save(root / "输入 3.png")
        (root / "输入 4.png").unlink()

        for language, action in [("en", "reviewQueue"), ("zh_CN", "continueQueue")]:
            view = window(root, language)
            c = view.controller
            try:
                until(lambda: app.activeModalWidget() is not None, "missing prompt")
                dialog = app.activeModalWidget()
                assert isinstance(dialog, QDialog) and dialog.objectName() == "recoverQueue"
                assert not c.active and c.tools is None and not view.overwrite.isChecked()
                items = list(c.items.values())
                assert len(items) == 6 and items[1].status == "done" and items[2].priority
                assert all(i.request["target"] == "bmp" for i in items[:5])
                assert c.destination == ((None, True) if screenshot else (str(output), False))
                assert dialog.findChild(QPushButton, "reviewQueue").isDefault()
                if language == "en":
                    assert "Recover queue" in dialog.windowTitle()
                if screenshot:
                    app.processEvents()
                    assert dialog.grab().save(str(ROOT / "previews" / f"recover-queue-{language}.png"))
                dialog.findChild(QPushButton, action).click()
                until(lambda: c.tools and not c.analyzing and not c.resuming and not c.active, "recovery", 45)
                assert items[3].review == "changed" and items[4].status == "error" and items[5].ready
                assert not view.overwrite.isChecked()
                if action == "reviewQueue":
                    assert items[0].ready and items[2].ready and len(list(output.glob('*.bmp'))) == 1
                else:
                    assert all(i.status == "done" for i in items[:3]), [i.status for i in items]
                    assert len(list(output.glob('*.bmp'))) == 3
                    assert before == (first.read_bytes(), first.stat().st_mtime_ns)
                    c.select(items[3].id)
                    view.findChild(QPushButton, "reviewTask").click()
                    until(lambda: items[3].ready, "manual recheck")
            finally:
                c.shutdown(clean=action == "continueQueue")
                view.close()
                view.deleteLater()
                app.processEvents()
        assert not journal.path.exists() and not journal.results.exists()
        view = window(root)
        until(lambda: view.controller.tools, "normal startup")
        assert not view.controller.items and app.activeModalWidget() is None
        view.controller.shutdown()
        view.close()
        print("OK  lost process, EN review, ZH continue, first output preserved, changed/missing/deferred excluded, clean exit")


def interrupt_video(root: Path):
    from format_core.execute import _run_ffmpeg

    app = QApplication([])
    view = window(root)
    c = view.controller
    until(lambda: c.tools, "tools", 30)
    c.offer_paths([str(root / "片段.mp4")])
    until(lambda: c.selected and c.selected.media, "video not probed")
    item = c.selected
    req = dict(request_for("transcode"), video_codec="hevc", video_acceleration="cpu",
               video_rate_mode="quality", video_width=640, video_height=360,
               video_threads=12, video_segments=4)
    c.change(item, req)
    until(lambda: item.ready, "video plan")

    def gate(args, cancel, progress, **options):
        if "-frames:0" in args and Path(args[-1]).name != "part-0.mp4":
            cancel.wait(40)
        _run_ffmpeg(args, cancel, progress, **options)

    with patch("format_core.execute._run_ffmpeg", side_effect=gate):
        view.start.click()
        until(lambda: ((item.progress or {}).get("resume") or {}).get("saved") == 1,
              "no completed video segment", 30)
        os._exit(48)


def video_smoke():
    from format_core import discover_tools

    app = QApplication([])
    tools = discover_tools()
    with tempfile.TemporaryDirectory(prefix="easyformat-session-video-") as temp:
        root = Path(temp)
        src, out = root / "片段.mp4", root / "已转换"
        ffmpeg(tools.ffmpeg, "-f", "lavfi", "-i", "testsrc2=size=1280x720:r=30:d=16",
               "-f", "lavfi", "-i", "sine=sample_rate=48000:duration=16", "-c:v", "libx264",
               "-preset", "ultrafast", "-crf", "18", "-c:a", "aac", src)
        child = subprocess.run([sys.executable, "-B", "-m", "tests.ui_session_smoke", "--child-video", str(root)],
                               cwd=ROOT, env=dict(os.environ, QT_QPA_PLATFORM="offscreen"), timeout=70)
        assert child.returncode == 48, child
        view = window(root)
        c = view.controller
        try:
            until(lambda: app.activeModalWidget() is not None, "no recovery prompt")
            item = c.selected
            assert not c.active and item.request["video_threads"] == 12 and item.request["video_segments"] == 4
            assert not c.pending_videos and not list(out.glob("*.mp4"))
            app.activeModalWidget().findChild(QPushButton, "continueQueue").click()
            until(lambda: item.status in ("done", "error") and not c.active, "resume", 90)
            assert item.status == "done", item.error
            assert item.progress["resume"]["reused"] == 1 and not c.recovery.records
            output, = out.glob("*.mp4")
            video, audio = ffprobe(tools.ffprobe, "-count_frames", "-show_streams", output)["streams"]
            assert (video["codec_name"], video["nb_read_frames"], audio["codec_name"]) == ("hevc", "480", "aac")

            def packets(path):
                return ffmpeg(tools.ffmpeg, "-i", path, "-map", "0:a:0", "-c", "copy", "-f", "hash", "-")

            assert packets(src) == packets(output)
            print("OK  crashed video worker, 1/4 segments reused after consent, 480 HEVC frames, identical AAC")
        finally:
            c.shutdown()
            view.close()


if __name__ == "__main__":
    if "--video" in sys.argv:
        video_smoke()
    elif len(sys.argv) == 3 and sys.argv[1] == "--child-video":
        interrupt_video(Path(sys.argv[2]))
    elif len(sys.argv) == 3 and sys.argv[1] == "--child":
        interrupt(Path(sys.argv[2]))
    else:
        smoke("--screenshot" in sys.argv)
