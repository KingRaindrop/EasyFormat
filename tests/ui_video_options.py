"""Validate the native video inspector with actual FFmpeg input, plans and output."""
from __future__ import annotations

import argparse
import tempfile
from pathlib import Path

from PySide6.QtCore import QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QLabel,
                               QPushButton, QSlider, QSpinBox)

from desktop_ui.window import WorkbenchWindow
from format_core import discover_tools
from tests.ui_native_smoke import ROOT, ffmpeg, ffprobe, until


def smoke(screenshots: bool) -> None:
    tools = discover_tools()
    app = QApplication([])
    with tempfile.TemporaryDirectory(prefix="easyformat-video-") as temp:
        root = Path(temp)
        src = root / "视频样片 · 1080p.mp4"
        ffmpeg(tools.ffmpeg, "-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=30:duration=6",
               "-f", "lavfi", "-i", "sine=frequency=500:sample_rate=48000:duration=6",
               "-c:v", "libx264", "-preset", "ultrafast", "-crf", "18", "-c:a", "aac", src)
        prefs = QSettings(str(root / "prefs.ini"), QSettings.Format.IniFormat)
        prefs.setValue("appearance/language", "zh_CN")
        w = WorkbenchWindow(tools_dir=str(Path(tools.ffmpeg).parent), settings=prefs)
        w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        w.resize(1340, 940)
        w.show()
        c = w.controller

        def click(name):
            button = w.findChild(QPushButton, name)
            assert button is not None and button.isEnabled(), name
            button.click()

        def choose(name, value):
            field = w.findChild(QComboBox, name)
            index = field.findData(value)
            assert index >= 0 and field.isVisible() and field.isEnabled(), (name, value)
            field.setCurrentIndex(index)

        def ready():
            until(lambda: c.selected and c.selected.status != "probing", "preview did not finish")
            assert c.selected.ready, (c.selected.plan, c.selected.error)
            return c.selected.plan

        def text(suffix):
            return w.findChild(QLabel, "videoEstimate" + suffix).text()

        def auto_toggle():
            return w.findChild(QCheckBox, "videoCpuAuto")

        def render(name):
            if screenshots:
                QTest.qWait(300)
                assert w.grab().save(str(ROOT / "previews" / f"video-{name}.png"))

        try:
            until(lambda: c.tools is not None, "tools not ready")
            assert c.tools["ok"], c.tools
            w.apply_appearance("light", persist=False)
            c.offer_paths([str(src)])
            ready()
            click("mode-transcode")
            plan = ready()
            item = c.selected
            estimate = plan["estimate"]
            assert plan["request"]["video_rate_mode"] == "smart"
            assert plan["outputs"][0]["video_target_bytes"] == src.stat().st_size
            assert 0 < estimate["output_bytes"] <= src.stat().st_size
            assert all(text(k) != "—" for k in ("Size", "Savings", "Time", "Bitrate"))
            gpu = w.findChild(QLabel, "videoGpuPipeline")
            gpu_detail = w.findChild(QLabel, "videoGpuDetail")
            hardware = plan["outputs"][0]["tracks"][0]["encoder"] in c.tools["hardware_encoders"]
            assert not gpu.isVisible() and gpu_detail.isVisible() == hardware
            if hardware:
                assert "尝试 GPU 全流程加速" in gpu_detail.text()
            render("smart")
            click("videoToggle")
            threads = w.findChild(QSpinBox, "videoThreads")
            segments = w.findChild(QComboBox, "videoSegments")
            hint = w.findChild(QLabel, "videoCpuNote")
            assert not auto_toggle().isVisible() and not threads.isVisible() and not segments.isVisible()
            assert "CPU 软件编码" in hint.text()
            choose("videoAcceleration", "cpu")
            assert ready()["request"]["video_cpu_auto"] is True
            assert not gpu.isVisible() and not gpu_detail.isVisible()
            assert auto_toggle().isChecked() and auto_toggle().isVisible()
            assert not threads.isVisible() and not segments.isVisible()
            assert all(key in hint.text() for key in ("时长", "分辨率", "实时监测 CPU 负载", "新分段"))
            render("cpu-auto-preview")
            auto_toggle().click()
            assert "video_cpu_auto" not in ready()["request"] and "video_cpu_auto" not in item.request
            assert threads.isVisible() and segments.isVisible()
            assert threads.value() == 0 and segments.currentData() is None
            threads.setFocus()
            threads.selectAll()
            QTest.keyClicks(threads, "14", delay=20)
            assert ready()["outputs"][0]["tracks"][0]["video_threads"] == 14
            choose("videoSegments", 3)
            assert ready()["request"]["video_segments"] == 3
            threads.setValue(2)
            until(lambda: item.status != "probing", "thread limit validation timed out")
            assert not item.ready and not w.start.isEnabled() and "至少需要 3" in hint.text()
            threads.selectAll()
            QTest.keyClicks(threads, "0")
            assert "video_threads" not in ready()["request"]
            segments.setCurrentIndex(0)
            assert "video_segments" not in ready()["request"]
            choose("videoSegments", 3)
            choose("videoFrameRate", "24")
            until(lambda: item.status != "probing", "frame rate validation timed out")
            assert not item.ready and "原始帧率" in hint.text()
            auto_toggle().click()
            req = ready()["request"]
            assert req["video_cpu_auto"] and req["video_fps"] == 24 and "整片转换" in hint.text()
            assert not {"video_threads", "video_segments"}.intersection(item.request)
            auto_toggle().click()
            click("videoReset")
            req = ready()["request"]
            assert not {"video_threads", "video_segments", "video_fps"}.intersection(req)
            assert auto_toggle().isChecked() and req["video_cpu_auto"]
            choose("videoAcceleration", "auto")
            assert "video_cpu_auto" not in ready()["request"] and not auto_toggle().isVisible()
            choose("videoAcceleration", "cpu")
            auto_toggle().click()
            assert threads.value() == 0 and segments.currentData() is None
            threads.setValue(6)
            choose("videoSegments", 3)
            choose("videoAcceleration", "auto")
            assert not {"video_threads", "video_segments", "video_cpu_auto"}.intersection(ready()["request"])
            assert not threads.isVisible() and not segments.isVisible()
            choose("videoRateMode", "source")
            assert ready()["estimate"]["video_kbps"] > 10
            choose("videoRateMode", "cbr")
            ready()
            spin = w.findChild(QSpinBox, "videoBitrate")
            spin.setFocus()
            spin.selectAll()
            QTest.keyClicks(spin, "3500", delay=20)
            assert ready()["estimate"]["video_kbps"] == 3500
            before = text("Size")
            choose("videoRateMode", "vbr")
            spin.setValue(2600)
            assert ready()["estimate"]["video_kbps"] == 2600 and text("Size") != before
            choose("videoPreset", "quality")
            choose("videoResolution", "720p")
            choose("videoFrameRate", "24")
            req = ready()["request"]
            assert (req["video_width"], req["video_height"], req["video_fps"]) == (1280, 720, 24)
            render("bitrate")
            choose("videoRateMode", "quality")
            slider = w.findChild(QSlider, "videoQuality")
            slider.setValue(19)
            high = ready()["estimate"]["output_bytes"]
            slider.setValue(29)
            assert ready()["estimate"]["output_bytes"] < high
            choose("videoResolution", "custom")
            choose("videoFrameRate", "custom")
            w.findChild(QSpinBox, "videoWidth").setValue(960)
            w.findChild(QSpinBox, "videoHeight").setValue(540)
            w.findChild(QDoubleSpinBox, "videoFPS").setValue(23.976)
            req = ready()["request"]
            assert req["video_quality"] == 29 and req["video_fps"] == 23.976
            w.apply_appearance("dark", persist=False)
            w.resize(1000, 780)
            QTest.qWait(180)
            scroll = w.config_scroll
            scroll.ensureWidgetVisible(w.findChild(QLabel, "videoEstimateNote"), 10, 20)
            QTest.qWait(100)
            assert scroll.horizontalScrollBar().maximum() == 0
            render("custom")
            click("videoReset")
            req = ready()["request"]
            assert req["video_rate_mode"] == "smart" and "video_width" not in req
            choose("videoAcceleration", "cpu")
            auto_toggle().click()
            w.findChild(QSpinBox, "videoThreads").setValue(4)
            choose("videoSegments", 2)
            ready()
            click("target-mp3")
            assert not {"video_rate_mode", "video_threads", "video_segments"}.intersection(ready()["request"])
            w.resize(1340, 940)
            click("target-mp4")
            assert ready()["request"]["video_rate_mode"] == "smart"
            choose("videoRateMode", "size")
            target = w.findChild(QDoubleSpinBox, "videoTargetMB")
            target.setValue(0.001)
            until(lambda: item.status != "probing", "tiny plan did not finish")
            assert not item.ready and not w.start.isEnabled()
            assert text("Size") == "—"
            target.setValue(1.5)
            choose("videoResolution", "720p")
            choose("videoFrameRate", "24")
            assert ready()["outputs"][0]["video_target_bytes"] == 1_500_000
            scroll.verticalScrollBar().setValue(0)
            render("size")
            click("startBatch")
            until(lambda: not c.active, "batch timeout", 45)
            assert item.status == "done", item.error
            dest = Path(item.published[-1])
            assert 0 < dest.stat().st_size <= 1_500_000
            assert item.progress["output_bytes"] == dest.stat().st_size
            v, audio = ffprobe(tools.ffprobe, "-show_streams", dest)["streams"]
            assert (v["width"], v["height"], v["avg_frame_rate"]) == (1280, 720, "24/1")
            assert audio["codec_name"] == "aac" and float(v["duration"]) >= 5.95
            if hardware:
                pipeline = item.progress["gpu_pipeline"]
                assert w.findChild(QLabel, "videoGpuPipeline").text().endswith(pipeline["summary"])
                assert w.findChild(QLabel, "videoGpuDetail").text() == (pipeline.get("reason") or "")
            print("Advanced Qt video smoke passed", src.stat().st_size, dest.stat().st_size,
                  v["codec_name"], text("Size"), text("Savings"), text("Time"))

            click("videoReset")
            choose("videoAcceleration", "cpu")
            choose("videoRateMode", "quality")
            choose("videoResolution", "720p")
            auto_toggle().click()
            w.findChild(QSpinBox, "videoThreads").setValue(6)
            choose("videoSegments", 3)
            action = ready()["outputs"][0]["tracks"][0]
            assert (action["encoder"], action["video_threads"], action["video_segments"]) == ("libx264", 6, 3)
            w.resize(1024, 780)
            QTest.qWait(180)
            scroll.ensureWidgetVisible(w.findChild(QLabel, "videoEstimateNote"), 10, 20)
            QTest.qWait(100)
            assert scroll.horizontalScrollBar().maximum() == 0
            w.toast.hide()
            render("cpu")
            stages = []

            def capture_stage():
                stage = (item.progress or {}).get("message")
                if item.status == "running" and stage:
                    stages.append((stage, w.batch_note.text(), w.findChild(QLabel, "videoEstimateNote").text()))

            c.changed.connect(capture_stage)
            c.progress_changed.connect(capture_stage)
            click("startBatch")
            until(lambda: not c.active, "CPU batch timeout", 45)
            assert item.status == "done", item.error
            assert stages and all(stage in footer and stage == note for stage, footer, note in stages), stages
            v, audio = ffprobe(tools.ffprobe, "-count_frames", "-show_streams", item.published[-1])["streams"]
            assert (v["codec_name"], v["nb_read_frames"], v["height"]) == ("h264", "180", 720)
            assert audio["codec_name"] == "aac" and abs(float(v["duration"]) - float(audio["duration"])) < 0.04
            print("CPU Qt video smoke passed, 6 threads shared by 3 segments, 180 frames with AAC.")

            auto_toggle().click()
            ready()
            # Exercise a budget change independently of this machine's background load.
            decision = w.findChild(QLabel, "videoCpuDecision")
            detail = w.findChild(QLabel, "videoCpuDetail")
            hint = w.findChild(QLabel, "videoCpuNote")
            estimate_note = w.findChild(QLabel, "videoEstimateNote")
            status, previous = item.status, item.progress
            live = dict(threads=6, segments=1, load=94, other_load=82, active_segments=3, parts=24,
                        adjustments=2, core_limit=4, reason="其他任务占用升高，减少新分段。")
            try:
                c.active, item.status = True, "running"
                item.progress = dict(kind="progress", fraction=.25, seconds=1.5, cpu_choice=live)
                c.changed.emit()
                QTest.qWait(80)
                assert all(s in decision.text() for s in ("实时 CPU 负载 94%", "线程预算 6", "并行目标 1 段", "已调整 2 次"))
                assert all(s in detail.text() for s in ("其他任务占用 82%", "4 个逻辑核心", "正在编码 3 段", "预计共 24 段"))
                assert "分段编码" in w.batch_note.text() and "整片转换" not in w.batch_note.text()
                assert hint.text() == live["reason"] and scroll.horizontalScrollBar().maximum() == 0
                assert text("Size") != "—" and text("Time") != "—"
                live.update(threads=12, segments=3, load=35, other_load=0, adjustments=3, core_limit=None,
                            reason="其他任务已释放资源，增加并行段数。")
                item.progress.update(message="成品超过目标体积，正在降低视频码率重新编码（1/2）。")
                c.progress_changed.emit()
                assert "线程预算 12" in decision.text() and "并行目标 3 段" in decision.text()
                assert "其他任务占用 0%" in detail.text() and "限用" not in detail.text()
                assert estimate_note.text() == item.progress["message"] and "重新编码" in w.batch_note.text()
                item.status = "done"
                c.changed.emit()
                assert "末次 CPU 负载 35%" in decision.text() and "共 24 段" in detail.text()
                assert "正在编码" not in detail.text()
                # Older events only contain the initial allocation.
                item.progress["cpu_choice"] = dict(threads=None, segments=1, load=None, reason="")
                c.changed.emit()
                assert "CPU 负载未知" in decision.text() and "整片转换" in decision.text()
                assert not detail.isVisible() and "实时监测" in hint.text()
            finally:
                c.active, item.status, item.progress = False, status, previous
                c.changed.emit()
            assert not decision.isVisible() and not detail.isVisible()
            choose("videoFrameRate", "24")
            req = ready()["request"]
            assert req["video_cpu_auto"] and req["video_fps"] == 24 and req["video_height"] == 720
            assert not {"video_threads", "video_segments"}.intersection(req)
            click("videoToggle")  # The actual decision remains readable when collapsed.
            assert not decision.isVisible()
            click("startBatch")
            until(lambda: not c.active, "adaptive CPU timeout", 45)
            assert item.status == "done", item.error
            choice = item.progress["cpu_choice"]
            assert decision.isVisible() and choice["segments"] == 1 and "整片转换" in decision.text()
            assert choice["parts"] == 1 and f"已调整 {choice['adjustments']} 次" in decision.text()
            if choice["load"] is not None:
                assert f"末次 CPU 负载 {choice['load']:.0f}%" in decision.text()
            assert "CPU 负载" in decision.text() and choice["reason"] == decision.toolTip()
            label = f"线程预算 {choice['threads']}" if choice["threads"] else "编码器自动分配线程"
            assert label in decision.text() and scroll.horizontalScrollBar().maximum() == 0
            v, audio = ffprobe(tools.ffprobe, "-count_frames", "-show_streams", item.published[-1])["streams"]
            assert (v["nb_read_frames"], v["height"], audio["codec_name"]) == ("144", 720, "aac")
            print("Adaptive CPU Qt smoke passed,", decision.text(), choice["reason"])
            render("cpu-choice")
            choose("videoAcceleration", "auto")
            assert "video_cpu_auto" not in ready()["request"] and not decision.isVisible()

            # Exercise progress-only updates and fallback on hosts with or without a GPU.
            gpu = w.findChild(QLabel, "videoGpuPipeline")
            gpu_detail = w.findChild(QLabel, "videoGpuDetail")
            accelerated = dict(mode="gpu", summary="NVDEC 解码 → CUDA 缩放 → NVENC 编码")
            hybrid = dict(mode="hybrid", summary="CPU 解码 → CPU 滤镜 → NVENC 编码",
                          reason="硬件解码失败，已回退到 CPU 解码和滤镜，继续使用硬件编码。")
            status, previous = item.status, item.progress
            try:
                c.active, item.status = True, "running"
                item.progress = dict(kind="started", gpu_pipeline=accelerated)
                c.changed.emit()
                assert gpu.isVisible() and gpu.text() == "GPU 全流程  ·  " + accelerated["summary"]
                assert not gpu_detail.isVisible() and "GPU 全流程" in w.batch_note.text()
                item.progress = dict(kind="progress", fraction=.25, seconds=1.5, speed="2.5x",
                                     gpu_pipeline=hybrid, message=hybrid["reason"])
                c.progress_changed.emit()
                QTest.qWait(80)
                assert gpu.text() == "CPU + GPU 协同  ·  " + hybrid["summary"]
                assert gpu_detail.isVisible() and gpu_detail.text() == hybrid["reason"]
                assert "回退" not in estimate_note.text()
                assert "CPU + GPU 协同" in w.batch_note.text() and "2.5×" in w.batch_note.text()
                assert not decision.isVisible() and scroll.horizontalScrollBar().maximum() == 0
                item.status = "done"
                c.changed.emit()
                assert gpu.isVisible() and "回退" in gpu_detail.text()
            finally:
                c.active, item.status, item.progress = False, status, previous
                c.changed.emit()
            assert not gpu.isVisible() and "回退" not in gpu_detail.text()
            if hardware:
                click("videoToggle")
                choose("videoFrameRate", "source")
                action = ready()["outputs"][0]["tracks"][0]
                click("videoToggle")
                click("startBatch")
                until(lambda: not c.active, "GPU batch timeout", 45)
                assert item.status == "done", item.error
                pipeline = item.progress["gpu_pipeline"]
                assert gpu.isVisible() and gpu.text().endswith(pipeline["summary"])
                assert pipeline["encoder"].lower() == action["encoder"].rsplit("_", 1)[-1]
                assert gpu_detail.text() == (pipeline.get("reason") or "")
                assert scroll.horizontalScrollBar().maximum() == 0
                v, audio = ffprobe(tools.ffprobe, "-count_frames", "-show_streams", item.published[-1])["streams"]
                assert (v["nb_read_frames"], v["height"], audio["codec_name"]) == ("180", 720, "aac")
                print("GPU Qt video smoke passed,", gpu.text(), gpu_detail.text())
                render("gpu-result")
        finally:
            c.shutdown()
            w.hide()
            app.processEvents()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--screenshots", action="store_true")
    smoke(parser.parse_args().screenshots)
