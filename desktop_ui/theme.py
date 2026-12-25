"""Material 3 inspired color roles and styles for the native EasyFormat workbench.

Uses only PySide6 Essentials (QtCore, QtGui, QtWidgets). No web engine or HTML.
"""
from __future__ import annotations

from functools import lru_cache
from typing import Any, TypeVar

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPainter, QPalette, QPen
from PySide6.QtWidgets import QApplication, QProxyStyle, QStyle, QStyleFactory, QWidget

from .accents import ACCENTS, DEFAULT_ACCENT, mix, normalize_accent

_W = TypeVar("_W", bound=QWidget)

FONT_SANS = ("Segoe UI Variable", "Microsoft YaHei UI", "Segoe UI")
FONT_MONO = ("Cascadia Mono", "Consolas")

# Tonal surfaces, primary actions, selected containers and semantic plan states.
PALETTES: dict[str, dict[str, str]] = {
    "light": {
        "page": "#edf0f1",
        "surface": "#ffffff",
        "subtle": "#f5f6f7",
        "hover": "#ecedef",
        "line": "#dce0e3",
        "line_strong": "#c0c6ca",
        "ink": "#202426",
        "body": "#3c4448",
        "muted": "#5d676e",
        "primary": "#f5ca49",
        "primary_hover": "#edbb24",
        "on_primary": "#241b06",
        "accent_ink": "#714e00",
        "selected": "#fff6d9",
        "selection_line": "#c89814",
        "focus": "#946200",
        "copy": "#176346",
        "copy_bg": "#e4f3ec",
        "warn": "#815300",
        "warn_bg": "#fff1d4",
        "error": "#a12539",
        "error_bg": "#fbebed",
        "backdrop": "#14181875",
        "secondary": "#f9e7af",
    },
    "dark": {
        "page": "#1c1e20",
        "surface": "#25282b",
        "subtle": "#2c3033",
        "hover": "#33383c",
        "line": "#3b4146",
        "line_strong": "#59636a",
        "ink": "#f2f3f2",
        "body": "#d1d6d8",
        "muted": "#aeb7bd",
        "primary": "#f6cb55",
        "primary_hover": "#ffda76",
        "on_primary": "#231b06",
        "accent_ink": "#ffe29a",
        "selected": "#3e3726",
        "selection_line": "#bd9a45",
        "focus": "#f3cf72",
        "copy": "#a3e1c5",
        "copy_bg": "#233c34",
        "warn": "#ffd985",
        "warn_bg": "#423721",
        "error": "#ffb3bd",
        "error_bg": "#462e34",
        "backdrop": "#070808aa",
        "secondary": "#504328",
    },
}

_STYLED_CONTAINER_ROLES = frozenset({
    "panel",
    "topbar",
    "dock",
    "source",
    "panelHead",
    "panelFoot",
    "preview",
    "fileRow",
    "segments",
    "notice",
    "trackCard",
    "dialogHead",
    "dialogFoot",
})


def normalize_mode(mode: str | None) -> str:
    return "dark" if str(mode or "").strip().lower() == "dark" else "light"


@lru_cache(maxsize=4)
def _pick_font_family(candidates: tuple[str, ...], fallback: str) -> str:
    available = set(QFontDatabase.families())
    for name in candidates:
        if name in available:
            return name
    return fallback


def ui_font(point_size: float = 10.0) -> QFont:
    font = QFont(_pick_font_family(FONT_SANS, "Segoe UI"))
    font.setPointSizeF(point_size)
    return font


def mono_font(point_size: float = 9.5) -> QFont:
    font = QFont(_pick_font_family(FONT_MONO, "Consolas"))
    font.setPointSizeF(point_size)
    font.setStyleHint(QFont.StyleHint.Monospace)
    return font


class _WorkbenchStyle(QProxyStyle):
    """Fusion proxy style that draws crisp rounded EasyFormat checkboxes without external assets."""

    def __init__(self, palette: dict[str, str]) -> None:
        base = QStyleFactory.create("Fusion")
        super().__init__(base)
        self._colors = palette

    def pixelMetric(self, metric, option=None, widget=None) -> int:  # type: ignore[override]
        if metric in (QStyle.PixelMetric.PM_IndicatorWidth, QStyle.PixelMetric.PM_IndicatorHeight):
            return 18
        return super().pixelMetric(metric, option, widget)

    def drawPrimitive(self, element, option, painter, widget=None) -> None:  # type: ignore[override]
        if element in (
            QStyle.PrimitiveElement.PE_IndicatorCheckBox,
            QStyle.PrimitiveElement.PE_IndicatorItemViewItemCheck,
        ):
            self._draw_checkbox(option, painter)
            return
        super().drawPrimitive(element, option, painter, widget)

    def _draw_checkbox(self, option, painter: QPainter) -> None:
        state = option.state
        enabled = bool(state & QStyle.StateFlag.State_Enabled)
        checked = bool(state & QStyle.StateFlag.State_On)
        partial = bool(state & QStyle.StateFlag.State_NoChange)
        hovered = bool(state & QStyle.StateFlag.State_MouseOver)
        focused = bool(state & QStyle.StateFlag.State_HasFocus)

        size = min(option.rect.width(), option.rect.height(), 18)
        center = QRectF(option.rect).center()
        box = QRectF(0, 0, size - 2, size - 2)
        box.moveCenter(center)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if not enabled:
            painter.setOpacity(0.55)

        if checked:
            fill = QColor(self._colors["primary_hover"] if hovered and enabled else self._colors["primary"])
            border = QColor(self._colors["focus"] if focused else self._colors["selection_line"])
        elif partial:
            fill = QColor(self._colors["selected"])
            border = QColor(self._colors["focus"] if focused else self._colors["selection_line"])
        else:
            fill = QColor(self._colors["hover"] if hovered and enabled else self._colors["surface"])
            border = QColor(self._colors["focus"] if focused else self._colors["selection_line"] if hovered and enabled else self._colors["line_strong"])

        painter.setBrush(fill)
        painter.setPen(QPen(border, 1.6))
        painter.drawRoundedRect(box, 4.0, 4.0)

        if checked:
            pen = QPen(QColor(self._colors["on_primary"]), 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            p1 = QPointF(box.left() + box.width() * 0.24, box.top() + box.height() * 0.52)
            p2 = QPointF(box.left() + box.width() * 0.43, box.top() + box.height() * 0.72)
            p3 = QPointF(box.left() + box.width() * 0.77, box.top() + box.height() * 0.31)
            painter.drawPolyline([p1, p2, p3])
        elif partial:
            pen = QPen(QColor(self._colors["accent_ink"]), 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            y = box.center().y()
            painter.drawLine(QPointF(box.left() + box.width() * 0.25, y), QPointF(box.right() - box.width() * 0.25, y))

        painter.restore()


@lru_cache(maxsize=2 * len(ACCENTS))
def _colors(mode: str, accent: str) -> dict[str, str]:
    base = PALETTES[mode]
    if accent == DEFAULT_ACCENT:
        return base
    swatch = ACCENTS[accent]
    dark = mode == "dark"
    main = swatch.night if dark else swatch.day
    ink = swatch.ink
    # Keep neutrals quiet, and never tint success, caution or error indicators.
    return {
        **base,
        "page": mix(base["page"], main, .035 if dark else .055),
        "subtle": mix(base["subtle"], main, .028),
        "primary": main,
        "primary_hover": mix(main, "#ffffff", .18) if dark else mix(main, ink, .13),
        "on_primary": mix("#101216", ink, .15),
        "accent_ink": mix(main, "#ffffff", .35) if dark else ink,
        "selected": mix(base["surface"], main, .16 if dark else .17),
        "secondary": mix(base["surface"], main, .27 if dark else .31),
        "selection_line": mix(main, ink, .24 if dark else .55),
        "focus": main if dark else mix(ink, main, .24),
    }


def colors_for(mode: str, accent: str = DEFAULT_ACCENT) -> dict[str, str]:
    return _colors(normalize_mode(mode), normalize_accent(accent)).copy()


def build_palette(mode: str, accent: str = DEFAULT_ACCENT) -> QPalette:
    c = colors_for(mode, accent)
    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, QColor(c["page"]))
    pal.setColor(QPalette.ColorRole.WindowText, QColor(c["ink"]))
    pal.setColor(QPalette.ColorRole.Base, QColor(c["surface"]))
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor(c["subtle"]))
    pal.setColor(QPalette.ColorRole.ToolTipBase, QColor(c["surface"]))
    pal.setColor(QPalette.ColorRole.ToolTipText, QColor(c["ink"]))
    pal.setColor(QPalette.ColorRole.Text, QColor(c["ink"]))
    pal.setColor(QPalette.ColorRole.PlaceholderText, QColor(c["muted"]))
    pal.setColor(QPalette.ColorRole.Button, QColor(c["surface"]))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor(c["ink"]))
    pal.setColor(QPalette.ColorRole.BrightText, QColor(c["on_primary"]))
    pal.setColor(QPalette.ColorRole.Link, QColor(c["accent_ink"]))
    pal.setColor(QPalette.ColorRole.Highlight, QColor(c["selected"]))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor(c["ink"]))
    pal.setColor(QPalette.ColorRole.Mid, QColor(c["line"]))
    pal.setColor(QPalette.ColorRole.Dark, QColor(c["line_strong"]))

    muted = QColor(c["muted"])
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText, muted)
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, muted)
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, muted)
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Button, QColor(c["subtle"]))
    return pal


def build_stylesheet(mode: str, accent: str = DEFAULT_ACCENT) -> str:
    c = colors_for(mode, accent)
    sans = ", ".join(f'"{name}"' for name in FONT_SANS)
    mono = ", ".join(f'"{name}"' for name in FONT_MONO)
    return f"""
/* EasyFormat native Qt Widgets workbench theme ({normalize_mode(mode)}) */
QWidget {{
    font-family: {sans};
    font-size: 13px;
    color: {c["body"]};
}}
QMainWindow,
QWidget#workbench,
QMainWindow#workbench {{
    background-color: {c["page"]};
    color: {c["body"]};
}}
QDialog {{
    background-color: {c["surface"]};
    color: {c["body"]};
}}
QLabel {{
    background-color: transparent;
    color: {c["body"]};
}}

/* Containers & structural surfaces */
QFrame[role="panel"], QFrame[role="dock"] {{
    background-color: {c["surface"]};
    border: none;
    border-radius: 22px;
}}
QFrame[role="topbar"], QFrame[role="panelHead"] {{
    background-color: transparent;
    border: none;
}}
QFrame[role="source"] {{
    background-color: {c["subtle"]};
    border-radius: 14px;
}}
QFrame[role="panelFoot"] {{
    background-color: transparent;
    border: none;
    border-top: 1px solid {c["line"]};
}}
QFrame[role="preview"] {{
    background-color: transparent;
    border: none;
    border-top: 1px solid {c["line"]};
}}
QWidget[role="dialogHead"], QFrame[role="dialogHead"] {{
    background-color: {c["surface"]};
    border: none;
    border-bottom: 1px solid {c["line"]};
}}
QWidget[role="dialogFoot"], QFrame[role="dialogFoot"] {{
    background-color: {c["surface"]};
    border: none;
    border-top: 1px solid {c["line"]};
}}
QFrame[role="segments"] {{
    background-color: {c["hover"]};
    border-radius: 18px;
}}
QFrame[role="trackCard"] {{
    background-color: {c["subtle"]};
    border-radius: 14px;
}}
QFrame[role="fileRow"] {{
    background-color: {c["subtle"]};
    border: 2px solid transparent;
    border-radius: 16px;
}}
QFrame[role="fileRow"]:hover {{
    background-color: {c["hover"]};
}}
QFrame[role="fileRow"][selected="true"] {{
    background-color: {c["selected"]};
    border: 1px solid {c["selection_line"]};
}}
QFrame[role="fileRow"]:focus {{
    border-color: {c["focus"]};
}}
QLabel[role="fileIcon"][selected="true"] {{
    background-color: {c["primary"]};
    color: {c["on_primary"]};
}}
/* Notice / alert / fix bars */
QWidget[role="notice"], QFrame[role="notice"] {{
    background-color: {c["error_bg"]};
    border: 1px solid transparent;
    border-radius: 14px;
    color: {c["error"]};
}}
QWidget[role="notice"] QLabel, QFrame[role="notice"] QLabel {{
    color: {c["error"]};
}}
QWidget[role="notice"][tone="warn"], QFrame[role="notice"][tone="warn"] {{
    background-color: {c["warn_bg"]};
    color: {c["warn"]};
}}
QWidget[role="notice"][tone="warn"] QLabel, QFrame[role="notice"][tone="warn"] QLabel {{
    color: {c["warn"]};
}}
QWidget[role="notice"][tone="success"], QFrame[role="notice"][tone="success"] {{
    background-color: {c["copy_bg"]};
    color: {c["copy"]};
}}
QWidget[role="notice"][tone="success"] QLabel, QFrame[role="notice"][tone="success"] QLabel {{
    color: {c["copy"]};
}}
QWidget[role="notice"][tone="info"], QFrame[role="notice"][tone="info"] {{
    background-color: {c["selected"]};
    border: 1px solid {c["selection_line"]};
    color: {c["accent_ink"]};
}}
QWidget[role="notice"][tone="info"] QLabel, QFrame[role="notice"][tone="info"] QLabel {{
    color: {c["accent_ink"]};
}}

/* Typography & label roles */
QLabel[role="title"] {{
    color: {c["ink"]};
    font-size: 28px;
    font-weight: 600;
}}
QLabel[role="dialogTitle"] {{
    color: {c["ink"]};
    font-size: 18px;
    font-weight: 700;
}}
QLabel[role="brandTitle"] {{
    color: {c["ink"]};
    font-size: 17px;
    font-weight: 700;
}}
QLabel[role="brandSub"] {{
    color: {c["muted"]};
    font-size: 10px;
    font-weight: 600;
}}
QLabel[role="sectionTitle"] {{
    color: {c["ink"]};
    font-size: 17px;
    font-weight: 600;
}}
QLabel[role="trackTitle"] {{
    color: {c["ink"]};
    font-size: 14px;
    font-weight: 600;
}}
QLabel[role="fileName"] {{
    color: {c["ink"]};
    font-size: 14px;
    font-weight: 600;
}}
QLabel[role="factLabel"] {{
    color: {c["muted"]};
    font-size: 12px;
    font-weight: 500;
}}
QLabel[role="factValue"] {{
    color: {c["ink"]};
    font-size: 13px;
}}
QLabel[role="muted"] {{
    color: {c["muted"]};
    font-size: 12px;
}}
QLabel[role="mono"] {{
    font-family: {mono};
    font-size: 12px;
    color: {c["muted"]};
}}
QLabel[role="badge"] {{
    background-color: {c["subtle"]};
    color: {c["muted"]};
    border-radius: 10px;
    padding: 3px 9px;
    font-size: 12px;
    font-weight: 600;
}}
QLabel[role="badge"][tone="accent"],
QLabel[role="badge"][tone="demo"],
QLabel[role="badge"][tone="info"] {{
    background-color: {c["selected"]};
    color: {c["accent_ink"]};
}}
QLabel[role="badge"][tone="success"] {{
    background-color: {c["copy_bg"]};
    color: {c["copy"]};
}}
QLabel[role="badge"][tone="warn"] {{
    background-color: {c["warn_bg"]};
    color: {c["warn"]};
}}
QLabel[role="badge"][tone="error"] {{
    background-color: {c["error_bg"]};
    color: {c["error"]};
}}

/* Status labels */
QLabel[role="status"] {{
    color: {c["muted"]};
    font-size: 12px;
    font-weight: 600;
}}
QLabel[role="status"][tone="success"],
QLabel[role="status"][tone="ready"],
QLabel[role="status"][tone="done"],
QLabel[role="status"][tone="copy"] {{
    color: {c["copy"]};
}}
QLabel[role="status"][tone="warn"],
QLabel[role="status"][tone="encode"] {{
    color: {c["warn"]};
}}
QLabel[role="status"][tone="error"],
QLabel[role="status"][tone="blocked"] {{
    color: {c["error"]};
}}
QLabel[role="status"][tone="info"],
QLabel[role="status"][tone="running"],
QLabel[role="status"][tone="accent"] {{
    color: {c["accent_ink"]};
}}

/* Action / codec / output tag pills */
QLabel[role="tag"] {{
    background-color: {c["hover"]};
    color: {c["body"]};
    border-radius: 8px;
    padding: 3px 8px;
    font-family: {mono};
    font-size: 12px;
    font-weight: 600;
}}
QLabel[role="tag"][tone="copy"],
QLabel[role="tag"][tone="success"] {{
    background-color: {c["copy_bg"]};
    color: {c["copy"]};
}}
QLabel[role="tag"][tone="encode"],
QLabel[role="tag"][tone="warn"] {{
    background-color: {c["warn_bg"]};
    color: {c["warn"]};
}}
QLabel[role="tag"][tone="blocked"],
QLabel[role="tag"][tone="error"] {{
    background-color: {c["error_bg"]};
    color: {c["error"]};
}}
QLabel[role="tag"][tone="info"],
QLabel[role="tag"][tone="accent"],
QLabel[role="tag"][tone="demo"] {{
    background-color: {c["selected"]};
    color: {c["accent_ink"]};
}}
QLabel[role="tag"][tone="muted"],
QLabel[role="tag"][tone="neutral"] {{
    background-color: {c["hover"]};
    color: {c["muted"]};
}}
QLabel[role="tag"][tone="pill"],
QLabel[role="tag"][tone="output"] {{
    background-color: {c["subtle"]};
    color: {c["ink"]};
}}

/* Icon badges */
QLabel[role="fileIcon"] {{
    background-color: {c["hover"]};
    border-radius: 12px;
}}
QLabel[role="guideIcon"] {{
    background-color: {c["selected"]};
    border-radius: 18px;
}}
QLabel[role="guideIcon"][tone="copy"] {{ background-color: {c["copy_bg"]}; }}
QLabel[role="guideIcon"][tone="warn"] {{ background-color: {c["warn_bg"]}; }}
QLabel[role="emptyTitle"] {{
    color: {c["ink"]};
    font-size: 22px;
    font-weight: 600;
}}
QLabel[role="subtitle"] {{
    color: {c["muted"]};
    font-size: 14px;
}}

/* Filled, tonal, outlined and text actions */
QPushButton {{
    background-color: transparent;
    color: {c["accent_ink"]};
    border: 1px solid {c["line_strong"]};
    border-radius: 18px;
    padding: 6px 16px;
    min-height: 22px;
    font-size: 13px;
    font-weight: 600;
}}
QPushButton:hover {{ background-color: {c["subtle"]}; }}
QPushButton:pressed {{ background-color: {c["selected"]}; }}
QPushButton:focus {{ border: 1px solid {c["focus"]}; }}
QPushButton:disabled {{
    color: {c["muted"]};
    border-color: {c["line"]};
}}
QPushButton[role="primary"] {{
    background-color: {c["primary"]};
    color: {c["on_primary"]};
    border-color: transparent;
}}
QPushButton[role="primary"]:hover {{ background-color: {c["primary_hover"]}; }}
QPushButton[role="primary"]:pressed, QPushButton[role="primary"]:focus {{
    background-color: {c["primary_hover"]};
    border: 2px solid {c["on_primary"]};
}}
QPushButton[role="tonal"] {{
    background-color: {c["selected"]};
    color: {c["accent_ink"]};
    border-color: transparent;
}}
QPushButton[role="tonal"]:hover {{ background-color: {c["secondary"]}; }}
QPushButton[role="tonal"]:pressed, QPushButton[role="tonal"]:focus {{
    border-color: {c["focus"]};
}}
QPushButton[role="primary"]:disabled, QPushButton[role="tonal"]:disabled {{
    background-color: {c["hover"]};
    color: {c["muted"]};
    border-color: transparent;
}}
QPushButton[large="true"] {{
    min-height: 28px;
    padding: 7px 21px;
    border-radius: 22px;
    font-size: 14px;
}}
QPushButton[role="icon"], QPushButton[role="segment"], QPushButton[role="link"] {{
    background-color: transparent;
    color: {c["body"]};
    border: 1px solid transparent;
    padding: 0;
    min-height: 0px;
    border-radius: 16px;
}}
QPushButton[role="icon"]:hover, QPushButton[role="segment"]:hover, QPushButton[role="link"]:hover {{
    background-color: {c["hover"]};
}}
QPushButton[role="segment"] {{
    padding: 5px 12px;
    min-height: 20px;
}}
QPushButton[role="segment"][themeSwitch="true"] {{
    padding: 0px;
    min-height: 30px;
}}
QPushButton[role="segment"]:checked {{
    background-color: {c["surface"]};
    color: {c["accent_ink"]};
}}
QPushButton[role="link"] {{
    color: {c["accent_ink"]};
    padding: 5px 9px;
    min-height: 20px;
    font-size: 13px;
}}
QPushButton[role="link"][tone="success"] {{ color: {c["copy"]}; }}
QPushButton[role="link"][tone="warn"] {{ color: {c["warn"]}; }}
QPushButton[role="link"][tone="error"] {{ color: {c["error"]}; }}
QPushButton[role="link"][tone="muted"] {{ color: {c["muted"]}; }}
QPushButton[role="icon"]:focus, QPushButton[role="segment"]:focus, QPushButton[role="link"]:focus {{
    border-color: {c["focus"]};
}}
QPushButton[role="icon"]:disabled, QPushButton[role="segment"]:disabled, QPushButton[role="link"]:disabled {{
    color: {c["muted"]};
    background-color: transparent;
}}
QPushButton[role="drop"] {{
    background-color: {c["subtle"]};
    color: {c["accent_ink"]};
    border: 1px dashed {c["line_strong"]};
    border-radius: 16px;
    padding: 12px 6px;
    min-height: 50px;
    text-align: center;
    font-size: 13px;
    font-weight: 500;
}}
QPushButton[role="drop"]:hover, QPushButton[role="drop"][active="true"] {{
    background-color: {c["selected"]};
    border-color: {c["selection_line"]};
}}
QPushButton[role="drop"]:focus {{ border: 2px solid {c["focus"]}; }}
QPushButton[role="drop"]:disabled {{
    color: {c["muted"]};
    border-color: {c["line"]};
}}

/* Inputs */
QLineEdit, QPlainTextEdit, QTextEdit, QComboBox, QSpinBox, QDoubleSpinBox {{
    background-color: {c["subtle"]};
    color: {c["ink"]};
    border: 1px solid {c["line_strong"]};
    border-radius: 10px;
    padding: 5px 8px;
    selection-background-color: {c["selected"]};
    selection-color: {c["ink"]};
}}
QLineEdit[role="mono"], QPlainTextEdit[role="mono"] {{
    font-family: {mono};
    font-size: 12px;
}}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
    border-color: {c["focus"]};
    background-color: {c["surface"]};
}}
QLineEdit:disabled, QPlainTextEdit:disabled, QTextEdit:disabled, QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled {{
    color: {c["muted"]};
    border-color: {c["line"]};
}}
QComboBox {{
    padding: 7px 10px;
    min-height: 20px;
    border: 1px solid {c["line_strong"]};
    background-color: {c["surface"]};
}}
QComboBox:hover {{ border-color: {c["selection_line"]}; }}
QComboBox:focus {{ border-color: {c["focus"]}; }}
QComboBox::drop-down {{
    border: none;
    width: 24px;
}}
QComboBox#interfaceLanguage::down-arrow, QComboBox#videoAcceleration::down-arrow, QFrame#audioControls QComboBox::down-arrow,
QFrame#videoControls QComboBox::down-arrow, QWidget#resourceEditor QComboBox::down-arrow {{ image: none; }}
QFrame#videoControls QSpinBox, QFrame#videoControls QDoubleSpinBox, QWidget#resourceEditor QSpinBox {{
    background-color: {c["surface"]};
    min-height: 24px;
}}
QSlider#videoQuality::groove:horizontal, QWidget#resourceEditor QSlider::groove:horizontal {{
    height: 6px;
    background: {c["line_strong"]};
    border-radius: 3px;
}}
QSlider#videoQuality::sub-page:horizontal, QWidget#resourceEditor QSlider::sub-page:horizontal {{
    background: {c["primary"]};
    border-radius: 3px;
}}
QSlider#videoQuality::handle:horizontal, QWidget#resourceEditor QSlider::handle:horizontal {{
    width: 14px;
    margin: -5px 0;
    background: {c["primary"]};
    border: 1px solid {c["focus"]};
    border-radius: 8px;
}}
QComboBox QAbstractItemView {{
    background-color: {c["surface"]};
    color: {c["ink"]};
    border: 1px solid {c["line_strong"]};
    border-radius: 10px;
    selection-background-color: {c["selected"]};
    selection-color: {c["accent_ink"]};
    padding: 3px;
}}

/* Checkboxes (indicator drawn by _WorkbenchStyle) */
QCheckBox {{
    spacing: 8px;
    color: {c["ink"]};
    background-color: transparent;
}}
QCheckBox:disabled {{
    color: {c["muted"]};
}}

/* Tables & headers */
QTableWidget, QTableView {{
    background-color: {c["surface"]};
    alternate-background-color: {c["subtle"]};
    color: {c["body"]};
    border: 1px solid {c["line"]};
    border-radius: 10px;
    gridline-color: {c["line"]};
    selection-background-color: {c["selected"]};
    selection-color: {c["ink"]};
    outline: none;
}}
QTableWidget::item, QTableView::item {{
    padding: 5px 6px;
    border-bottom: 1px solid {c["line"]};
}}
QTableWidget::item:selected, QTableView::item:selected {{
    background-color: {c["selected"]};
    color: {c["ink"]};
}}
QHeaderView {{
    background-color: {c["subtle"]};
    border: none;
}}
QHeaderView::section {{
    background-color: {c["subtle"]};
    color: {c["muted"]};
    border: none;
    border-bottom: 1px solid {c["line"]};
    padding: 6px 8px;
    font-size: 12px;
    font-weight: 600;
    text-align: left;
}}
QTableCornerButton::section {{
    background-color: {c["subtle"]};
    border: none;
    border-bottom: 1px solid {c["line"]};
}}

/* Progress bars */
QProgressBar {{
    background-color: {c["hover"]};
    border: none;
    border-radius: 3px;
    min-height: 6px;
    max-height: 6px;
    text-align: center;
    color: transparent;
}}
QProgressBar::chunk {{
    background-color: {c["primary"]};
    border-radius: 3px;
}}
QProgressBar[tone="success"]::chunk {{
    background-color: {c["copy"]};
}}
QProgressBar[tone="error"]::chunk {{
    background-color: {c["error"]};
}}
QProgressBar[tone="warn"]::chunk {{
    background-color: {c["warn"]};
}}

/* Menus */
QMenu {{
    background-color: {c["surface"]};
    color: {c["ink"]};
    border: 1px solid {c["line_strong"]};
    border-radius: 9px;
    padding: 4px;
}}
QMenu::item {{
    background-color: transparent;
    color: {c["ink"]};
    border-radius: 10px;
    padding: 6px 14px;
}}
QMenu::item:selected {{
    background-color: {c["selected"]};
    color: {c["accent_ink"]};
}}
QMenu::item:disabled {{
    color: {c["muted"]};
}}
QMenu::separator {{
    height: 1px;
    background-color: {c["line"]};
    margin: 4px 6px;
}}

/* Scrolling */
QScrollArea {{
    background-color: transparent;
    border: none;
}}
QScrollArea > QWidget > QWidget {{
    background-color: transparent;
}}
QScrollBar:vertical {{
    background-color: transparent;
    width: 8px;
    margin: 2px 1px;
}}
QScrollBar::handle:vertical {{
    background-color: {c["secondary"]};
    border-radius: 3px;
    min-height: 28px;
}}
QScrollBar::handle:vertical:hover {{
    background-color: {c["muted"]};
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    background: none;
    height: 0px;
}}
QScrollBar:horizontal {{
    background-color: transparent;
    height: 8px;
    margin: 1px 2px;
}}
QScrollBar::handle:horizontal {{
    background-color: {c["secondary"]};
    border-radius: 3px;
    min-width: 28px;
}}
QScrollBar::handle:horizontal:hover {{
    background-color: {c["muted"]};
}}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
    background: none;
    width: 0px;
}}

/* Dividers, splitters & tooltips */
QFrame[frameShape="4"], QFrame[frameShape="5"] {{
    color: {c["line"]};
    background-color: {c["line"]};
}}
QSplitter::handle {{
    background-color: transparent;
}}
QToolTip {{
    background-color: {c["surface"]};
    color: {c["ink"]};
    border: 1px solid {c["line_strong"]};
    border-radius: 10px;
    padding: 4px 8px;
    font-size: 12px;
}}
"""


def repolish(widget: QWidget) -> None:
    """Re-evaluate QSS rules after dynamic property changes."""
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)
    widget.update()


def set_prop(widget: _W, name: str, value: Any, *, repolish_widget: bool = True) -> _W:
    """Update a dynamic Qt property for QSS matching and optionally repolish."""
    if isinstance(value, bool):
        stored: Any = "true" if value else "false"
    else:
        stored = value
    if widget.property(name) != stored:
        widget.setProperty(name, stored)
        if repolish_widget:
            repolish(widget)
    return widget


def set_role(widget: _W, role: str, *, repolish_widget: bool = True, **props: Any) -> _W:
    """Assign a semantic QSS role and optional dynamic properties (e.g. tone, selected, size)."""
    if role in _STYLED_CONTAINER_ROLES:
        widget.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
    widget.setProperty("role", role)
    for key, val in props.items():
        widget.setProperty(key, "true" if val is True else "false" if val is False else val)
    if repolish_widget:
        repolish(widget)
    return widget


def apply_theme(app: QApplication, mode: str, accent: str = DEFAULT_ACCENT) -> dict[str, str]:
    """Apply Fusion-based EasyFormat palette, custom checkbox style, and global QSS."""
    resolved = normalize_mode(mode)
    accent = normalize_accent(accent)
    colors = colors_for(resolved, accent)
    # Keep the proxy in place while users try colors in the open dialog.
    style = getattr(app, "_workbench_style", None)
    if style is None:
        app._workbench_style = _WorkbenchStyle(colors)
        app.setStyle(app._workbench_style)
        app.setFont(ui_font())
    else:
        style._colors = colors
    app.setPalette(build_palette(resolved, accent))
    app.setProperty("themeMode", resolved)
    app.setProperty("themeAccent", accent)
    app.setStyleSheet(build_stylesheet(resolved, accent))
    return colors
