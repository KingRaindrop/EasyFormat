"""Small native widget helpers and offline vector icons for the workbench."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QByteArray, QEvent, QRectF, QSize, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap, QPixmapCache
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget

from .accents import ACCENTS, DEFAULT_ACCENT, mix
from .i18n import tr

_PATHS = {
    "arrows": "M4 8h16l-5-5 M20 16H4l5 5",
    "audio": "M3 10v4 M7.5 6v12 M12 3v18 M16.5 8v8 M21 10v4",
    "convert": "M4 8a9 9 0 0 1 15-2l1 2 M20 4v4h-4 M20 16a9 9 0 0 1-15 2l-1-2 M4 20v-4h4",
    "play": "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0Z M10 8.5l5 3.5-5 3.5Z",
    "upload": "M12 16V3 M7 8l5-5 5 5 M4 15v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4",
    "picture": "M5 4h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2Z M3 16l5-5 5 5 3-3 5 5 M16 9h.1",
    "document": "M6 3h8l4 4v14H6Z M14 3v5h4 M9 12h6 M9 16h5",
    "plus": "M12 5v14 M5 12h14", "x": "m6 6 12 12 M18 6 6 18", "arrow": "M4 12h15 m-6-6 6 6-6 6",
    "sun": "M12 1v3 m0 16v3 M1 12h3 m16 0h3 M4 4l2 2 m12 12 2 2 M4 20l2-2 M18 6l2-2 M17 12a5 5 0 1 1-10 0 5 5 0 0 1 10 0Z",
    "moon": "M20.9 13.3A9 9 0 1 1 10.7 3.1a7 7 0 0 0 10.2 10.2Z",
    "settings": "M3 7h5 m4 0h9 M3 17h9 m4 0h5 M12 7a2 2 0 1 1-4 0 2 2 0 0 1 4 0Z M16 17a2 2 0 1 1-4 0 2 2 0 0 1 4 0Z",
    "files": "M4 5h15 M4 10h11 M4 15h7 M4 20h7 M16 14l5 3-5 3Z",
    "file": "M6 3h8l4 4v14H6Z M14 3v5h4 M10 11l5 3-5 3Z",
    "film": "M3 4h18v16H3Z M7 4v16 M17 4v16 M3 9h4 m10 0h4 M3 15h4 m10 0h4",
    "folder": "M3 5h6l2 3h10v12H3Z", "info": "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z M12 11v5 m0-8v.1",
    "check": "m5 12 4 4L19 6", "shield": "M12 2 4 6v5c0 5 3 8 8 11 5-3 8-6 8-11V6Z m-4 10 3 3 5-5",
    "stop": "M6 6h12v12H6Z", "circle": "M20 12a8 8 0 1 1-16 0 8 8 0 0 1 16 0Z M12 12h.1",
}


def application_icon() -> QIcon:
    """Use the same multi-resolution artwork as the Windows executable."""
    return QIcon(str(Path(__file__).with_name("assets") / "easyformat.ico"))


def glyph(name: str, color: str, size: int = 18) -> QPixmap:
    key = f"easyformat:{name}:{color}:{size}"
    cached = QPixmapCache.find(key)
    if cached is not None:
        return cached
    xml = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><path d="{_PATHS[name]}" fill="none" stroke="{color}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>'
    img = _render_svg(xml, size, size)
    QPixmapCache.insert(key, img)
    return img


def _render_svg(xml: str, width: int, height: int) -> QPixmap:
    img = QPixmap(width * 2, height * 2)
    img.fill(Qt.GlobalColor.transparent)
    painter = QPainter(img)
    QSvgRenderer(QByteArray(xml.encode("ascii"))).render(painter, QRectF(0, 0, width * 2, height * 2))
    painter.end()
    img.setDevicePixelRatio(2)
    return img


def brand_symbol(c: dict[str, str], accent: str) -> QPixmap:
    if accent == DEFAULT_ACCENT:
        return application_icon().pixmap(QSize(40, 40), 2.0)
    xml = (Path(__file__).with_name("assets") / "easyformat.svg").read_text(encoding="utf-8")
    return _render_svg(xml.replace("#F5CA49", c["primary"]).replace("#202426", c["on_primary"]), 40, 40)


def media_illustration(c: dict[str, str], accent: str = DEFAULT_ACCENT) -> QPixmap:
    """Small offline illustration for an empty inspector."""
    xml = f"""
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 270 144">
      <path fill="{c['subtle']}" d="M38 82C9 13 126 40 165 12S262 55 233 91S176 145 111 129S48 109 38 82Z"/>
      <g transform="rotate(-13 83 77)">
        <rect x="46" y="38" width="83" height="78" rx="17" fill="#ffdc79"/>
        <circle cx="70" cy="59" r="9" fill="#fff5df"/>
        <path d="M52 100L74 78Q78 74 82 78L90 86L105 68L122 89V99Q122 109 112 109H63Q54 109 52 100Z" fill="#ac6813"/>
      </g>
      <g transform="rotate(7 153 63)">
        <rect x="93" y="19" width="121" height="86" rx="24" fill="#f2c647"/>
        <rect x="101" y="27" width="105" height="70" rx="17" fill="#3c4448"/>
        <path fill="#ffe298" d="M141 46Q141 40 147 43L174 59Q179 62 174 65L147 81Q141 84 141 78Z"/>
      </g>
      <rect x="151" y="83" width="86" height="46" rx="23" fill="#97e6c5"/>
      <path d="M169 103v6 M177 99v14 M185 93v26 M193 98v16 M201 100v12 M209 96v20 M217 103v6" stroke="#135242" stroke-width="4" stroke-linecap="round"/>
      <path fill="{c['primary']}" d="M56 12Q57 24 69 25Q57 26 56 38Q55 26 43 25Q55 24 56 12Z M232 30Q233 39 242 40Q233 41 232 50Q231 41 222 40Q231 39 232 30Z"/>
      <circle cx="31" cy="98" r="4" fill="#83cfb0"/>
      <circle cx="249" cy="75" r="4" fill="#f5af71"/>
    </svg>"""
    if accent != DEFAULT_ACCENT:
        swatch = ACCENTS[accent]
        main, companion = c["primary"], swatch.companion
        for original, color in {
            "#ffdc79": mix(main, "#ffffff", .29), "#fff5df": mix(main, "#ffffff", .78),
            "#ac6813": swatch.ink, "#f2c647": main, "#ffe298": mix(main, "#ffffff", .46),
            "#3c4448": mix("#202426", swatch.ink, .28),
            "#97e6c5": companion, "#135242": mix(companion, "#0e1720", .75),
            "#83cfb0": companion, "#f5af71": mix(main, swatch.ink, .25),
        }.items():
            xml = xml.replace(original, color)
    return _render_svg(xml, 270, 144)


def icon(name: str, color: str, size: int = 18) -> QIcon:
    return QIcon(glyph(name, color, size))


def role(widget, value: str):
    widget.setProperty("role", value)
    return widget


def repolish(widget: QWidget) -> None:
    widget.style().unpolish(widget)
    widget.style().polish(widget)
    widget.update()


def frame(value: str) -> QFrame:
    return role(QFrame(), value)


def label(text: str = "", value: str | None = None, wrap: bool = False) -> QLabel:
    out = QLabel(text)
    out.setTextFormat(Qt.TextFormat.PlainText)
    out.setWordWrap(wrap)
    if value:
        role(out, value)
    return out


class ElidedLabel(QLabel):
    def __init__(self, text: str = "", value: str | None = None) -> None:
        super().__init__()
        self._full = ""
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        if value:
            role(self, value)
        self.set_full(text)

    def set_full(self, text: str, *, tooltip: str | None = None) -> None:
        tip = text.replace("<", "&lt;") if tooltip is None else tooltip
        if self.toolTip() != tip:
            self.setToolTip(tip)
        if self._full != text:
            self._full = text
            self.setAccessibleName(text)
            self._redraw()

    def _redraw(self) -> None:
        self.setText(self.fontMetrics().elidedText(self._full, Qt.TextElideMode.ElideMiddle, self.contentsRect().width()))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._redraw()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._redraw()


def button(text: str, value: str = "secondary", name: str | None = None, callback=None) -> QPushButton:
    out = role(QPushButton(text), value)
    if name:
        out.setObjectName(name)
    out.setCursor(Qt.CursorShape.PointingHandCursor)
    out.setAutoDefault(False)
    if callback is not None:
        out.clicked.connect(callback)
    return out


def hbox(parent: QWidget | None = None, margins: tuple[int, ...] = (0, 0, 0, 0), spacing: int = 8) -> QHBoxLayout:
    layout = QHBoxLayout(parent)
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)
    return layout


def vbox(parent: QWidget | None = None, margins: tuple[int, ...] = (0, 0, 0, 0), spacing: int = 6) -> QVBoxLayout:
    layout = QVBoxLayout(parent)
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)
    return layout


def scroll(child: QWidget) -> QScrollArea:
    area = QScrollArea()
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setWidgetResizable(True)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.setWidget(child)
    return area


def timecode(seconds: float | None) -> str:
    if seconds is None:
        return "—"
    whole = max(0, int(seconds))
    return f"{whole // 3600:02}:{whole // 60 % 60:02}:{whole % 60:02}"


def size_label(size: int | None) -> str:
    if size is None:
        return ""
    # Use the same decimal units as the target-size control and kbps budgets.
    if size < 1000:
        return f"{size} B"
    if size < 1000**2:
        return f"{size / 1000:.1f} KB"
    if size < 1000**3:
        return f"{size / 1000**2:.2f} MB"
    return f"{size / 1000**3:.2f} GB"


VIDEO_CODEC_LABELS = {"h264": "H.264", "hevc": "HEVC (H.265)", "av1": "AV1", "vp9": "VP9"}


def codec_label(codec: str) -> str:
    return VIDEO_CODEC_LABELS.get(codec, codec.upper())


_KIND_NAMES = {
    "video": "视频", "audio": "音频", "subtitle": "字幕", "image": "图片",
    "document": "文档／表格", "attachment": "附件", "data": "数据",
}


def kind_label(track: dict) -> str:
    if track.get("attached_pic"):
        return tr("封面图")
    if track["kind"] == "image" and "animated" in track.get("dispositions", []):
        return tr("动图")
    return tr(_KIND_NAMES.get(track["kind"], "未知轨道"))
