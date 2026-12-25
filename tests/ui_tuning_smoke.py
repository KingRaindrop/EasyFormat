"""Exercise the actual audio and hardware controls with disposable FFmpeg inputs."""
from __future__ import annotations

import argparse
import tempfile
from pathlib import Path

from PySide6.QtCore import QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QCheckBox, QComboBox, QPushButton, QTableWidget

from desktop_ui.window import WorkbenchWindow
from format_core import discover_tools
from format_core.hardware import HARDWARE_ENCODERS
from tests.ui_native_smoke import ROOT, ffmpeg, ffprobe, until


def smoke(screenshots: bool) -> None:
    tools = discover_tools()
    app = QApplication([])
    with tempfile.TemporaryDirectory(prefix="easyformat-audio-") as temp:
        root = Path(temp)
        music, video = root / "音乐采样 · 192 kHz.wav", root / "视频转码演示.mp4"
        ffmpeg(tools.ffmpeg, "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=192000:duration=2",
               "-ac", 2, "-c:a", "pcm_s24le", music)
        ffmpeg(tools.ffmpeg, "-f", "lavfi", "-i", "testsrc2=size=960x540:rate=24:duration=1",
               "-f", "lavfi", "-i", "sine=frequency=500:sample_rate=48000:duration=1",
               "-c:v", "libx264", "-c:a", "aac", video)
        prefs = QSettings(str(root / "prefs.ini"), QSettings.Format.IniFormat)
        w = WorkbenchWindow(tools_dir=str(Path(tools.ffmpeg).parent), settings=prefs)
        w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        w.resize(1380, 900)
        w.show()
        c = w.controller

        def click(name):
            button = w.findChild(QPushButton, name)
            assert button is not None and button.isEnabled(), name
            button.click()

        def choose(name, value):
            choice = w.findChild(QComboBox, name)
            assert choice and choice.isEnabled(), name
            index = choice.findData(value)
            assert index >= 0 and choice.model().item(index).isEnabled(), (name, value)
            choice.setCurrentIndex(index)

        def ready():
            until(lambda: c.selected and c.selected.status != "probing", "preview did not finish")
            assert c.selected.ready, (c.selected.plan, c.selected.error)
            return c.selected.plan["outputs"][0]["tracks"]

        def render(name):
            if screenshots:
                QTest.qWait(220)
                assert w.grab().save(str(ROOT / "previews" / f"gold-{name}.png"))

        def convert():
            click("startBatch")
            until(lambda: not c.active, "batch timed out", 40)
            assert c.selected.status == "done", c.selected.error
            return ffprobe(tools.ffprobe, "-show_streams", c.selected.published[-1])["streams"]

        try:
            until(lambda: c.tools is not None, "tool detection timed out")
            assert c.tools["ok"], c.tools
            w.apply_appearance("light", persist=False)
            render("empty")
            c.offer_paths([str(music)])
            assert ready()[0]["action"] == "copy"
            assert w.findChild(QComboBox, "audioSampleRate") is None
            click("mode-transcode")
            assert c.selected.request["target"] == "flac"
            choose("audioSampleRate", 44000)
            assert ready()[0]["audio_sample_rate"] == 44000
            assert not w.findChild(QComboBox, "audioBitrate").isEnabled()
            click("target-mp3")
            assert c.selected.request["audio_sample_rate"] is None
            w.toast.hide()
            choose("audioSampleRate", 44100)
            choose("audioBitrate", 192)
            choose("audioChannels", 1)
            track, = ready()
            assert (track["audio_sample_rate"], track["audio_bitrate_kbps"], track["audio_channels"]) == (44100, 192, 1)
            table = w.findChild(QTableWidget, "trackMatrix")
            assert "192 kHz" in table.item(0, 3).text() and "44.1 kHz" in table.item(0, 4).text()
            render("audio")
            audio, = convert()
            assert (audio["sample_rate"], audio["channels"], audio["bit_rate"]) == ("44100", 1, "192000")

            c.offer_paths([str(video)])
            ready()
            click("mode-transcode")
            click("videoCodec-hevc")
            hw = w.findChild(QComboBox, "videoAcceleration")
            assert hw.currentData() == "auto"
            hardware = set(c.tools["hardware_encoders"])
            for backend, mapping in HARDWARE_ENCODERS.items():
                assert hw.model().item(hw.findData(backend)).isEnabled() == (mapping["hevc"] in hardware)
            expected = next((m["hevc"] for m in HARDWARE_ENCODERS.values() if m["hevc"] in hardware), "libx265")
            assert ready()[0]["encoder"] == expected
            choose("videoAcceleration", "cpu")
            assert ready()[0]["encoder"] == "libx265"
            choose("videoAcceleration", "auto")
            assert ready()[1]["action"] == "copy"
            toggle = w.findChild(QCheckBox, "encodeAudio")
            toggle.click()
            choose("audioSampleRate", 44100)
            toggle.click()
            assert ready()[1]["action"] == "copy" and c.selected.request["audio_sample_rate"] is None
            w.apply_appearance("dark", persist=False)
            w.toast.hide()
            render("video")
            toggle = w.findChild(QCheckBox, "encodeAudio")
            toggle.click()
            choose("audioSampleRate", 44100)
            assert ready()[1]["audio_sample_rate"] == 44100
            picture, audio = convert()
            assert picture["codec_tag_string"] == "hvc1" and audio["sample_rate"] == "44100"
            print(f"Qt tuning passed: 192 kHz stereo to 44.1 kHz mono 192 kbps MP3, auto {expected} + AAC 44.1 kHz.")
        finally:
            c.shutdown()
            w.hide()
            app.processEvents()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--screenshots", action="store_true")
    smoke(parser.parse_args().screenshots)
