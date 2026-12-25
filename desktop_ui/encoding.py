"""Native, per-file encoding controls shared by audio exports and video transcodes."""
from __future__ import annotations

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtGui import QPainter, QPalette, QPen
from PySide6.QtWidgets import QComboBox, QFrame, QSizePolicy, QWidget

from format_core.audio import AUDIO_CHANNELS, audio_options
from format_core.hardware import HARDWARE_ENCODERS, resolve_video_encoder
from format_core.model import Capabilities
from .controller import AUDIO_TARGETS
from .i18n import tr
from .widgets import button, codec_label, hbox, label, vbox


BACKENDS = {"nvenc": "NVIDIA NVENC", "qsv": "Intel QSV", "amf": "AMD AMF"}
AUDIO_KEYS = ("audio_sample_rate", "audio_bitrate_kbps", "audio_channels")


def hardware_report(status: dict) -> str:
    verified = set(status.get("hardware_encoders", ()))
    compiled = set(status.get("encoders", ()))
    lines = []
    for key, name in BACKENDS.items():
        mapping = HARDWARE_ENCODERS[key]
        codecs = [codec_label(codec) for codec, encoder in mapping.items() if encoder in verified]
        unavailable = tr("试编码未通过") if compiled.intersection(mapping.values()) else tr("FFmpeg 未提供")
        lines.append(f"{name}  ·  {' / '.join(codecs) or unavailable}")
    return "\n".join(lines)


def video_capabilities(status: dict) -> Capabilities:
    return Capabilities(frozenset(status.get("muxers", ())), frozenset(status.get("encoders", ())),
                        frozenset(status.get("hardware_encoders", ())))


def audio_enabled(request: dict) -> bool:
    return request["mode"] == "transcode" and (request["target"] in AUDIO_TARGETS or request["encode_audio"])


def compatible_audio(request: dict) -> dict:
    """Clear overrides that no longer apply after an explicit format/parameter change."""
    clean = request.copy()
    if not audio_enabled(request):
        return {**clean, **dict.fromkeys(AUDIO_KEYS)}
    target = request["target"]
    if clean.get("audio_sample_rate") not in audio_options(target)[0]:
        clean["audio_sample_rate"] = None
    _, bitrates = audio_options(target, clean.get("audio_sample_rate"), clean.get("audio_channels"))
    if clean.get("audio_bitrate_kbps") not in bitrates:
        clean["audio_bitrate_kbps"] = None
    return clean


class Choice(QComboBox):
    """Scrolling the inspector should never change an encoder."""

    def __init__(self, name, caption, change):
        super().__init__()
        self.setObjectName(name)
        self.setAccessibleName(caption)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMaxVisibleItems(16)
        self.currentIndexChanged.connect(lambda _: change(self.currentData()))
        self._choices = None

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        # The styled drop-down has no native arrow on some Windows themes.
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            pen = QPen(self.palette().color(QPalette.ColorRole.Text), 1.6)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            x, y = self.width() - 16, self.height() // 2
            painter.drawLine(x - 4, y - 2, x, y + 2)
            painter.drawLine(x, y + 2, x + 4, y - 2)

    def wheelEvent(self, event) -> None:
        event.ignore()

    def sync(self, choices, value) -> None:
        with QSignalBlocker(self):
            if choices != self._choices:
                self._choices = choices
                self.clear()
                for text, data in choices:
                    self.addItem(text, data)
            self.setCurrentIndex(self.findData(value) if value is not None else 0)


class VideoAcceleration(QWidget):
    def __init__(self, change):
        super().__init__()
        row = hbox(self, spacing=12)
        row.addWidget(label(tr("视频加速"), "fileName"))
        self.choice = Choice("videoAcceleration", tr("视频加速"), change)
        self.choice.setFixedWidth(192)
        row.addWidget(self.choice)
        self.note = label("", "muted", True)
        row.addWidget(self.note, 1)

    def sync(self, item, codec: str, caps: Capabilities, locked: bool) -> None:
        selected = item.request.get("video_acceleration") or "cpu"
        choices = [(tr("自动选择"), "auto"), (tr("CPU 软件编码"), "cpu"), *((v, k) for k, v in BACKENDS.items())]
        self.choice.sync(choices, selected)
        for i, (name, key) in enumerate(choices):
            encoder = resolve_video_encoder(codec, key, caps)
            option = self.choice.model().item(i)
            option.setEnabled(bool(encoder) or key == "auto")
            option.setToolTip(tr("自动为每条视频轨道选择可用编码器") if key == "auto" else
                              encoder or tr("{name} 无法编码 {codec}", name=name, codec=codec_label(codec)))
        self.setEnabled(not locked)
        indices = set(item.indices)
        encoders = {resolve_video_encoder(codec, selected, caps,
                                          width=item.request.get("video_width") or s.get("width"),
                                          height=item.request.get("video_height") or s.get("height"))
                    for s in item.streams if s["index"] in indices and s["kind"] == "video" and not s.get("attached_pic")}
        if None in encoders:
            self.note.setText(tr("所选编码器不可用，请改用自动选择或其他编码器。"))
        elif encoders:
            names = [f"{BACKENDS.get(e.rsplit('_', 1)[-1], 'CPU')} · {e}" for e in sorted(encoders)]
            self.note.setText(" / ".join(names))
        else:
            self.note.setText(tr("选择视频轨道后显示实际编码器"))


class AudioControls(QFrame):
    def __init__(self, change):
        super().__init__()
        self.setObjectName("audioControls")
        self.setProperty("role", "source")
        row = hbox(self, (12, 10, 12, 12), 12)
        self.fields = {}
        for key, name, caption in zip(AUDIO_KEYS, ("audioSampleRate", "audioBitrate", "audioChannels"),
                                      (tr("采样率"), tr("目标码率"), tr("声道"))):
            box = vbox(spacing=4)
            box.addWidget(label(caption, "fileName"))
            choice = Choice(name, caption, lambda value, k=key: change({k: value}))
            self.fields[key] = choice
            box.addWidget(choice)
            row.addLayout(box, 1)
        reset = button(tr("重置"), "link", "resetAudio", lambda: change(dict.fromkeys(AUDIO_KEYS)))
        reset.setAccessibleName(tr("重置音频参数"))
        row.addWidget(reset, alignment=Qt.AlignmentFlag.AlignBottom)

    def sync(self, request: dict, locked: bool) -> None:
        self.setEnabled(not locked)
        rate, bitrate, channels = (request.get(k) for k in AUDIO_KEYS)
        rates, bitrates = audio_options(request["target"], rate, channels)
        self.fields["audio_sample_rate"].sync(
            [(tr("自动"), None)] + [(f"{n / 1000:g} kHz", n) for n in rates], rate)
        self.fields["audio_channels"].sync(
            [(tr("自动"), None)] + [(tr("单声道") if n == 1 else tr("立体声"), n) for n in AUDIO_CHANNELS], channels)
        field = self.fields["audio_bitrate_kbps"]
        field.sync([(tr("编码器默认") if bitrates else tr("无需设置"), None)] +
                   [(f"{n} kbps", n) for n in bitrates], bitrate)
        field.setEnabled(bool(bitrates))
        field.setToolTip(tr("指定有损编码的目标码率") if bitrates else tr("FLAC 和 WAV 无需指定有损编码码率"))
