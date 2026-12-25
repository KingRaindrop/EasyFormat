"""Exercise the Windows workbench with Qt Widgets and real FFmpeg (no browser)."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QMimeData, QPoint, QPointF, QSettings, QTimer, QUrl, Qt
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QLabel, QMenu, QPlainTextEdit, QPushButton,
                               QScrollArea, QTableWidget)

from desktop_ui.details import SourceDetailsDialog
from desktop_ui.window import WorkbenchWindow
from format_core import discover_tools, run_plan
from format_core.explorer_menu import ExplorerMenu
from tests.test_explorer_menu import MemoryRegistry


ROOT = Path(__file__).resolve().parents[1]


def ffmpeg(executable: str, *args) -> bytes:
    output = subprocess.run([executable, '-hide_banner', '-loglevel', 'error', '-nostdin', '-n', *map(str, args)],
                            capture_output=True, check=True, timeout=20)
    return output.stdout


def until(condition, message: str, seconds: float = 15) -> None:
    expiry = time.monotonic() + seconds
    while not condition() and time.monotonic() < expiry:
        QApplication.processEvents()
        time.sleep(.015)  # Give the Python FFmpeg worker a scheduling point.
    assert condition(), message


def ffprobe(executable: str, *args) -> dict:
    output = subprocess.run([executable, '-v', 'error', '-of', 'json', *map(str, args)],
                            capture_output=True, check=True, timeout=15)
    return json.loads(output.stdout)


def check_video_codecs(window, root, tools, click, screenshots) -> None:
    c = window.controller
    source = root / '视频编码校验.mkv'
    ffmpeg(tools.ffmpeg, '-f', 'lavfi', '-i', 'testsrc2=size=128x96:rate=15:duration=0.6',
           '-f', 'lavfi', '-i', 'sine=frequency=420:sample_rate=48000:duration=0.6',
           '-map', '0:v:0', '-map', '1:a:0', '-c:v', 'libx264', '-c:a', 'aac',
           '-metadata:s:a:0', 'language=zho', source)
    c.offer_paths([str(source)])
    until(lambda: c.selected and c.selected.name == source.name and c.selected.ready, 'video source did not probe')
    item = c.selected
    assert window.findChild(QPushButton, 'videoCodec-h264') is None
    click('mode-transcode')
    until(lambda: item.ready, 'default H.264 plan did not finish')
    assert item.request['video_codec'] is None
    assert window.findChild(QPushButton, 'videoCodec-h264').isChecked()
    assert not window.findChild(QCheckBox, 'encodeAudio').isChecked()
    for codec in ('h264', 'hevc', 'av1', 'vp9'):
        assert window.findChild(QPushButton, 'videoCodec-' + codec).isEnabled(), f'MP4 codec unavailable: {codec}'
    acceleration = window.findChild(QComboBox, 'videoAcceleration')
    assert acceleration.currentData() == 'auto'
    # Exercise the software path even on machines with a working hardware AV1 encoder.
    acceleration.setCurrentIndex(acceleration.findData('cpu'))
    until(lambda: item.ready, 'software plan did not finish')
    assert item.plan['outputs'][0]['tracks'][0]['encoder'] == 'libx264'
    actual_tools = c.tools
    try:
        c.tools = {**actual_tools, 'encoders': [name for name in actual_tools['encoders'] if name != 'libaom-av1']}
        window._inspect_key = None
        window.sync()
        av1 = window.findChild(QPushButton, 'videoCodec-av1')
        assert not av1.isEnabled() and 'libaom-av1' in av1.toolTip()
        assert window.findChild(QPushButton, 'videoCodec-h264').isEnabled()
    finally:
        c.tools = actual_tools
        window._inspect_key = None
        window.sync()
    click('videoCodec-av1')
    click('target-webm')
    assert item.request['video_codec'] == 'av1' and window.findChild(QPushButton, 'videoCodec-av1').isChecked()
    click('target-mp4')
    assert item.request['video_codec'] == 'av1'
    click('videoCodec-h264')

    def audio_hashes(file):
        packets = ffprobe(tools.ffprobe, '-select_streams', 'a:0', '-show_packets',
                          '-show_entries', 'packet=data_hash', '-show_data_hash', 'SHA256', file)['packets']
        return [packet['data_hash'] for packet in packets]

    original_audio = audio_hashes(source)
    assert original_audio
    cases = [('mp4', 'h264'), ('mp4', 'hevc'), ('mp4', 'av1'), ('mp4', 'vp9'), ('mov', 'hevc'), ('webm', 'av1')]
    for target, codec in cases:
        output = root / (target + '-' + codec)
        output.mkdir()
        click('target-' + target)
        if target == 'mov':
            assert not window.findChild(QPushButton, 'videoCodec-vp9').isEnabled()
            assert item.request['video_codec'] is None  # VP9 choice from MP4 cannot silently persist in MOV.
        if target == 'webm':
            assert not window.findChild(QPushButton, 'videoCodec-h264').isEnabled()
            assert not window.findChild(QPushButton, 'videoCodec-hevc').isEnabled()
        click('videoCodec-' + codec)
        if target == 'webm':
            until(lambda: item.status == 'blocked', 'WebM may not silently change the AAC track')
            window.findChild(QCheckBox, 'encodeAudio').click()
        until(lambda: item.ready, f'{target}/{codec}: unavailable plan {item.error or item.plan}')
        planned = item.plan['outputs'][0]['tracks']
        assert (planned[0]['action'], planned[0]['codec']) == ('encode', codec), planned
        assert (planned[1]['action'], planned[1]['codec']) == (('encode', 'opus') if target == 'webm' else ('copy', 'aac')), planned
        if screenshots and target == 'mp4' and codec == 'hevc':
            c.set_output(None)
            window.apply_appearance('light', persist=False)
            QTest.qWait(120)
            assert window.grab().save(str(ROOT / 'previews' / 'native-video-codecs.png'))
        c.set_output(str(output))
        click('startBatch')
        until(lambda: not c.active, f'{target}/{codec}: batch timed out', 30)
        assert item.status == 'done', (target, codec, item.error)
        result, = output.iterdir()
        video, audio = ffprobe(tools.ffprobe, '-show_entries', 'stream=codec_name,codec_tag_string', result)['streams']
        assert video['codec_name'] == codec, video
        if codec == 'hevc':
            assert video['codec_tag_string'] == 'hvc1', video
        if target == 'webm':
            assert audio['codec_name'] == 'opus', audio
        else:
            assert audio['codec_name'] == 'aac' and audio_hashes(result) == original_audio, (target, codec)
    print('Native codec smoke passed: MP4 H.264/HEVC/AV1/VP9, MOV HEVC/hvc1 and WebM AV1/Opus; default AAC packets unchanged.')


def check_source_details(window, root, tools, screenshots) -> None:
    source = root / '源信息样片.mp4'
    ffmpeg(tools.ffmpeg, '-f', 'lavfi', '-i', 'testsrc2=size=720x480:rate=24:duration=1.15',
           '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000:duration=1.15',
           '-c:v', 'libx264', '-profile:v', 'high', '-level:v', '3.1', '-pix_fmt', 'yuv420p',
           '-color_range', 'tv', '-colorspace', 'bt709', '-color_primaries', 'bt709', '-color_trc', 'bt709',
           '-c:a', 'aac', '-ac', '2', '-b:a', '128k', source)
    controller = window.controller
    controller.offer_paths([str(source)])
    until(lambda: controller.selected and controller.selected.name == source.name and controller.selected.ready,
          'the MP4 metadata sample did not probe')
    item = controller.selected
    plan_id = item.plan['plan_id']
    dialog = SourceDetailsDialog(item.name, item.media, parent=window)
    dialog.open()
    try:
        report = dialog.findChild(QPlainTextEdit, 'sourcePlainReport')
        assert report.isReadOnly()
        text = report.toPlainText()
        expected = ('[视频信息]', '[音频信息]', '原始编码：H.264', 'AVC', '画面尺寸：720 × 480 px', '3:2',
                    '像素格式（探测值）：yuv420p', '编码级别（Level）：3.1', '平均帧率：24 fps',
                    '基准帧率（非实时）：24 fps', 'bt709', '逐行（progressive）', '原始编码：AAC',
                    '采样率：48,000 Hz', '声道数：2 声道', '声道布局：stereo', '样本格式（探测值）：fltp',
                    '原始采样位深：未报告', '标注采样位深：未报告')
        for marker in expected:
            assert marker.casefold() in text.casefold(), (marker, text)
        for fabricated in ('NV12', 'DirectSound', 'Enhanced Video Renderer', '滤镜使用列表', '16 -> 16'):
            assert fabricated not in text, text
        toggle = dialog.findChild(QPushButton, 'sourceReportView')
        QTest.mouseClick(toggle, Qt.MouseButton.LeftButton)
        assert toggle.isChecked() and report.isVisible()
        copy = dialog.findChild(QPushButton, 'copySourceReport')
        QTest.mouseClick(copy, Qt.MouseButton.LeftButton)
        assert QApplication.clipboard().text() == text
        QTest.mouseClick(dialog.findChild(QPushButton, 'jumpSourceSection-2'), Qt.MouseButton.LeftButton)
        scroll = dialog.findChild(QScrollArea, 'sourceDetailsScroll')
        assert scroll.isVisible() and not report.isVisible() and scroll.verticalScrollBar().value() > 0
        if screenshots:
            QTest.mouseClick(dialog.findChild(QPushButton, 'jumpSourceSection-1'), Qt.MouseButton.LeftButton)
            QTest.qWait(100)
            assert dialog.grab().save(str(ROOT / 'previews' / 'native-source-details.png'))
        assert item.plan['plan_id'] == plan_id and item.ready
    finally:
        dialog.close()

    wav = root / '真实 24 位样片.wav'
    ffmpeg(tools.ffmpeg, '-f', 'lavfi', '-i', 'sine=frequency=550:sample_rate=48000:duration=0.2',
           '-c:a', 'pcm_s24le', wav)
    controller.offer_paths([str(wav)])
    until(lambda: controller.selected and controller.selected.name == wav.name and controller.selected.media,
          '24-bit WAV probe did not finish')
    dialog = SourceDetailsDialog(controller.selected.name, controller.selected.media, parent=window)
    report = dialog.findChild(QPlainTextEdit, 'sourcePlainReport').toPlainText()
    assert '标注采样位深：24 bit' in report and '样本格式（探测值）：s32' in report, report
    assert '[视频信息]' not in report
    print('Native source details passed: H.264/AAC 720×480, 24 fps, 48 kHz stereo, color fields, unknown AAC bit depth, real 24-bit PCM, and clipboard report.')


def smoke(tools_dir: str | None, screenshots: bool, video_codecs: bool = False, source_details: bool = False,
          scratch: Path | None = None) -> None:
    tools = discover_tools(tools_dir)
    app = QApplication([])
    for engine in ('PySide6.QtWebEngineCore', 'PySide6.QtWebEngineWidgets'):
        assert engine not in sys.modules, engine
    if scratch is not None:
        scratch = scratch.resolve()
        scratch.mkdir()  # Never reuse or overwrite an existing directory.
    with (nullcontext(scratch) if scratch is not None else tempfile.TemporaryDirectory(prefix='easyformat-native-')) as temp:
        root = Path(temp)
        source = root / '原始 双语样片.mkv'
        second = root / '转换时加入.mkv'
        output = root / '测试输出'
        output.mkdir()
        ffmpeg(tools.ffmpeg, '-f', 'lavfi', '-i', 'sine=frequency=220:sample_rate=48000:duration=0.45',
               '-f', 'lavfi', '-i', 'sine=frequency=880:sample_rate=48000:duration=0.45',
               '-map', '0:a', '-map', '1:a', '-c:a', 'flac',
               '-metadata:s:a:0', 'language=zho', '-metadata:s:a:1', 'language=eng', source)
        shutil.copyfile(source, second)

        class TestMenu(ExplorerMenu):
            @staticmethod
            def _notify_shell() -> None:
                pass

        registry = TestMenu('"test-app.exe" --open="%1"', frozenset({'mkv'}), registry=MemoryRegistry())
        settings = QSettings(str(root / 'preferences.ini'), QSettings.Format.IniFormat)
        settings.setValue("appearance/language", "zh_CN")
        with patch('socket.socket.bind', side_effect=AssertionError('desktop must not bind a network socket')):
            window = WorkbenchWindow(tools_dir=tools_dir, explorer_menu=registry, settings=settings)
            window.resize(1380, 850)
            window.show()
            c = window.controller
            try:
                def click(name: str) -> None:
                    control = window.findChild(QPushButton, name)
                    assert control is not None and control.isEnabled(), name
                    QTest.mouseClick(control, Qt.MouseButton.LeftButton)

                until(lambda: c.tools is not None, 'initial tool probe timed out')
                assert c.tools['ok'], c.tools
                click('addDemo')
                until(lambda: c.selected and c.selected.status == 'ready', 'demo is not ready')
                assert not c.ready and not window.start.isEnabled()
                for mode in ('light', 'dark'):
                    click(mode + 'Theme')
                    until(lambda: window.mode == mode, 'theme did not change')
                    assert settings.value('appearance/theme') == mode
                    if screenshots:
                        QTest.qWait(120)
                        assert window.grab().save(str(ROOT / 'previews' / f'native-workbench-{mode}.png'))

                click('mode-remux')
                until(lambda: c.selected.status == 'blocked', 'remux did not block the incompatible track')
                assert window.findChild(QTableWidget, 'trackMatrix').rowCount() == 5
                click('excludeBlocked')
                until(lambda: c.selected.status == 'ready', 'explicit track exclusion did not build a ready plan')
                assert c.selected.plan['excluded'] and not c.ready
                click('mode-transcode')
                click('target-webm')
                until(lambda: c.selected.status == 'blocked', 'WebM did not require explicit audio conversion')
                checkbox = window.findChild(QCheckBox, 'encodeAudio')
                assert checkbox and not checkbox.isChecked()
                checkbox.click()
                until(lambda: c.selected.plan is not None, 'encoder opt-in did not replan')
                assert c.selected.request['encode_audio'] is True and not c.ready

                click('showSettings')
                menu = window.findChild(QCheckBox, 'explorerMenuToggle')
                until(menu.isEnabled, 'Explorer status unavailable')
                assert not menu.isChecked() and not registry.status()['enabled']
                menu.click()
                until(lambda: menu.isEnabled() and menu.isChecked(), 'Explorer toggle did not apply')
                assert registry.status()['enabled']
                menu.click()
                until(lambda: menu.isEnabled() and not menu.isChecked() and not registry.status()['enabled'], 'Explorer toggle did not clear')
                window.findChild(QDialog, 'settingsDialog').accept()

                mime = QMimeData()
                mime.setUrls([QUrl.fromLocalFile(str(source))])
                drag = QDragEnterEvent(QPoint(8, 8), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
                drop = QDropEvent(QPointF(8, 8), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
                QApplication.sendEvent(window, drag)
                QApplication.sendEvent(window, drop)
                assert drag.isAccepted() and drop.isAccepted()
                until(lambda: c.selected and not c.selected.is_demo and c.selected.ready, 'dragged source did not become ready')
                item = c.selected

                observed: dict = {}
                def inspect_details() -> None:
                    dialog = next((w for w in app.topLevelWidgets() if isinstance(w, QDialog) and w.isVisible()), None)
                    if dialog:
                        observed['details'] = [value.text() for value in dialog.findChildren(QLabel)]
                        dialog.accept()
                QTimer.singleShot(380, inspect_details)
                click('sourceDetails')
                until(lambda: 'details' in observed, 'native source details did not appear')
                assert str(source) in observed['details'] and observed['details'].count('FLAC') >= 2, observed

                def inspect_menu() -> None:
                    popup = app.activePopupWidget()
                    if isinstance(popup, QMenu):
                        observed['menu'] = [action.text() for action in popup.actions()]
                        popup.close()
                QTimer.singleShot(300, inspect_menu)
                QTest.keyClick(window._cards[item.id], Qt.Key.Key_F10, Qt.KeyboardModifier.ShiftModifier)
                assert observed.get('menu') == ['查看源文件详情', '优先转换', '从队列移除'], observed
                toggle = window.findChild(QCheckBox, 'track-0')
                assert toggle.isChecked()
                toggle.click()
                until(lambda: item.ready, 'explicit audio selection did not replan')
                assert item.request['indices'] == [1], item.request
                c.set_output(str(output))

                entered, release = threading.Event(), threading.Event()
                def paused_run(*args, **kwargs):
                    entered.set()
                    assert release.wait(15), 'conversion gate timed out'
                    return run_plan(*args, **kwargs)
                with patch('format_core.workbench.run_plan', paused_run):
                    try:
                        click('startBatch')
                        until(lambda: c.job_id and entered.is_set(), 'real conversion did not start')
                        c.offer_paths([str(second), str(second)])
                        assert all(entry.name != second.name for entry in c.items.values())
                        assert not list(output.iterdir())
                        assert not window.add.isEnabled() and window.cancel.isEnabled()
                    finally:
                        release.set()
                    until(lambda: not c.active and c.selected and c.selected.name == second.name and c.selected.ready,
                          'deferred file was not imported after job')
                files = list(output.iterdir())
                assert item.status == 'done' and len(files) == 1 and files[0].name.endswith('.a1.flac'), files
                original = ffmpeg(tools.ffmpeg, '-i', source, '-map', '0:1', '-c:a', 'pcm_s32le', '-f', 's32le', 'pipe:1')
                copied = ffmpeg(tools.ffmpeg, '-i', files[0], '-c:a', 'pcm_s32le', '-f', 's32le', 'pipe:1')
                assert original and original == copied

                entered.clear()
                release.clear()
                pending = c.selected
                with patch('format_core.workbench.run_plan', paused_run):
                    try:
                        click('startBatch')
                        until(lambda: c.job_id and entered.is_set(), 'second batch did not start')
                        click('cancelBatch')
                    finally:
                        release.set()
                    until(lambda: not c.active, 'cancelled batch did not finish')
                assert pending.status == 'cancelled', pending.status
                assert list(output.iterdir()) == files
                c.remove(pending.id)
                assert second.is_file() and pending.id not in c.items
                print(f'Native smoke passed: themes, tracks, source info, settings, deferred files, cancellation, and {len(copied)//4} identical decoded samples.')
                if video_codecs:
                    check_video_codecs(window, root, tools, click, screenshots)
                if source_details:
                    check_source_details(window, root, tools, screenshots)
            finally:
                c.shutdown()
                window.hide()
                app.processEvents()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tools-dir', default=os.environ.get('FORMAT_FACTORY_FFMPEG_DIR'))
    parser.add_argument('--screenshots', action='store_true')
    parser.add_argument('--video-codecs', action='store_true', help='Run transcodes that require all four bundled video encoders.')
    parser.add_argument('--source-details', action='store_true', help='Verify grouped source details and clipboard with real MP4 and WAV.')
    parser.add_argument('--scratch', type=Path, help='Create this new directory and retain its test fixtures.')
    args = parser.parse_args()
    smoke(args.tools_dir, args.screenshots, args.video_codecs, args.source_details, args.scratch)
