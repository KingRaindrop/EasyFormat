"""Interruptible, opaque-repainted native-widget slide rails; zero ghosting or request delay."""
from __future__ import annotations

import ctypes
import sys
from collections.abc import Callable

from PySide6.QtCore import QAbstractAnimation, QEasingCurve, QObject, QRectF, QSignalBlocker, QSize, QVariantAnimation, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QButtonGroup, QFrame, QHBoxLayout, QPushButton, QSizePolicy

from .theme import mono_font, ui_font

MOTION_SETTING = "appearance/switchMotion"


def system_animations_enabled() -> bool:
    if sys.platform != "win32":
        return True
    # SPI_GETCLIENTAREAANIMATION is the Windows Animation effects preference.
    try:
        enabled = ctypes.c_int(1)
        if ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0):
            return bool(enabled.value)
    except (AttributeError, OSError):
        pass
    return True


class InspectorMotion(QObject):
    """Shared switch-motion preference; notifies mounted rails to snap when disabled."""

    stopped = Signal()

    def __init__(self, settings, parent: QObject) -> None:
        super().__init__(parent)
        self._settings = settings

    @property
    def preference(self) -> bool:
        return self._settings.value(MOTION_SETTING, True, type=bool)

    def enabled(self) -> bool:
        return self.preference and system_animations_enabled()

    def set_preference(self, enabled: bool) -> None:
        self._settings.setValue(MOTION_SETTING, enabled)
        if not enabled:
            self.stop()

    def stop(self) -> None:
        self.stopped.emit()


class RailButton(QPushButton):
    """Native checkable button that renders only text; its parent rail paints one clean background layer."""

    def __init__(self, text: str, name: str, kind: str, colors: dict[str, str], activate: Callable) -> None:
        super().__init__(text)
        self._kind = kind
        self._colors = colors
        self.setObjectName(name)
        self.setCheckable(True)
        self.setAutoDefault(False)
        self.setDefault(False)
        self.setAutoFillBackground(False)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        if kind == "segment":
            self.setMinimumHeight(36)
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        else:
            self.setMinimumHeight(32)
            self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self._apply_font()
        self.clicked.connect(activate)

    def set_colors(self, colors: dict[str, str]) -> None:
        self._colors = colors
        self.update()

    def _apply_font(self) -> None:
        if self._kind == "segment":
            font = ui_font()
            font.setPixelSize(14)
            font.setWeight(QFont.Weight.DemiBold if self.isChecked() else QFont.Weight.Medium)
        else:
            font = mono_font()
            font.setPixelSize(12)
            font.setWeight(QFont.Weight.DemiBold)
        self.setFont(font)

    def sizeHint(self) -> QSize:
        metrics = QFontMetrics(self.font())
        width = metrics.horizontalAdvance(self.text())
        if self._kind == "segment":
            return QSize(max(64, width + 28), 36)
        return QSize(max(36, width + 20), 32)

    def minimumSizeHint(self) -> QSize:
        size = self.sizeHint()
        if self._kind == "chip":
            # Let a crowded row give up at most 3 px of padding on each side.
            size.setWidth(max(36, size.width() - 6))
        return size

    def _refresh_rail(self) -> None:
        parent = self.parentWidget()
        if parent is not None:
            parent.update()
        self.update()

    def enterEvent(self, event) -> None:
        super().enterEvent(event)
        self._refresh_rail()

    def leaveEvent(self, event) -> None:
        super().leaveEvent(event)
        self._refresh_rail()

    def focusInEvent(self, event) -> None:
        super().focusInEvent(event)
        self._refresh_rail()

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        self._refresh_rail()

    def paintEvent(self, event) -> None:
        c = self._colors
        if not self.isEnabled():
            ink = c["muted"]
        elif self.isChecked():
            ink = c["accent_ink"]
        elif self.underMouse():
            ink = c["ink"]
        else:
            ink = c["body"]
        painter = QPainter(self)
        font = self.font()
        if self._kind == "segment" and self.isChecked():
            font.setWeight(QFont.Weight.DemiBold)
        # Keep keyboard focus visible without painting a second selection outline.
        font.setUnderline(self.hasFocus() and self.testAttribute(Qt.WidgetAttribute.WA_KeyboardFocusChange))
        painter.setFont(font)
        painter.setPen(QColor(ink))
        rect = self.rect()
        if self.isChecked() and self._kind == "segment":
            # A second cue for the selected mode, also visible when motion is disabled.
            text_width = QFontMetrics(font).horizontalAdvance(self.text())
            x, y = (self.width() - text_width - 22) // 2, self.height() // 2
            painter.save()
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(QColor(ink), 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawLine(x, y, x + 4, y + 4)
            painter.drawLine(x + 4, y + 4, x + 12, y - 5)
            painter.restore()
            rect.adjust(22, 0, 0, 0)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self.text())


class SlidingRail(QFrame):
    """Opaque-repainted horizontal control rail with one continuously sliding selection indicator."""

    def __init__(
        self,
        motion: InspectorMotion,
        colors: dict[str, str],
        *,
        duration_ms: int,
        margins: tuple[int, int, int, int],
        spacing: int,
        stretch_tail: bool,
    ) -> None:
        super().__init__()
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.motion = motion
        self.colors = colors
        self.locked = False
        self._buttons: list[RailButton] = []
        self._keys: list[str] = []
        self._selected = 0
        # Store the start in button coordinates, not screen pixels. A scrollbar
        # appearing, or a live resize, may change the row width mid-transition.
        self._start_weights: dict[int, float] = {}
        self._progress = 1.0
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._row = QHBoxLayout(self)
        self._row.setContentsMargins(*margins)
        self._row.setSpacing(spacing)
        self._stretch_tail = stretch_tail
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(duration_ms)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._tick)
        self._anim.finished.connect(self._done)
        self.motion.stopped.connect(self.snap)

    @property
    def keys(self) -> tuple[str, ...]:
        return tuple(self._keys)

    @property
    def animating(self) -> bool:
        return self._anim.state() == QAbstractAnimation.State.Running

    def add_choice(self, key: str, text: str, name: str, kind: str, activate: Callable) -> RailButton:
        btn = RailButton(text, name, kind, self.colors, activate)
        self._group.addButton(btn)
        self._buttons.append(btn)
        self._keys.append(key)
        self._row.addWidget(btn, 0 if self._stretch_tail else 1)
        return btn

    def finish_setup(self, selected_key: str, locked: bool) -> None:
        if self._stretch_tail:
            self._row.addStretch(1)
        self.locked = locked
        self._selected = self._keys.index(selected_key) if selected_key in self._keys else 0
        self._apply_checked()
        self.snap()

    def button_for(self, key: str) -> RailButton | None:
        if key in self._keys:
            return self._buttons[self._keys.index(key)]
        return None

    def set_colors(self, colors: dict[str, str]) -> None:
        self.colors = colors
        for btn in self._buttons:
            btn.set_colors(colors)
        self.snap()

    def sync_selection(self, selected_key: str, *, locked: bool, animate: bool = True) -> None:
        index = self._keys.index(selected_key) if selected_key in self._keys else 0
        changed = index != self._selected
        if not changed and locked == self.locked:
            return  # A preview reply must not restart a selection or repaint every button.
        start = self._weights() if changed and not self.locked else {}
        self.locked = locked
        self._selected = index
        self._apply_checked()
        if locked or not animate or not start or not self.isVisible() or not self.motion.enabled():
            self.snap()
            return
        self._anim.stop()
        self._start_weights = start
        self._progress = 0.0
        self._anim.start()
        self.update()

    def _apply_checked(self) -> None:
        with QSignalBlocker(self._group):
            for idx, btn in enumerate(self._buttons):
                with QSignalBlocker(btn):
                    btn.setChecked(idx == self._selected)
                btn.update()

    def _tick(self, value: float) -> None:
        self._progress = float(value)
        self.update()

    def _done(self) -> None:
        self._start_weights.clear()
        self._progress = 1.0
        self.update()

    def snap(self) -> None:
        self._anim.stop()
        self._done()

    def _weights(self) -> dict[int, float]:
        if not self._start_weights or self._progress >= 1.0:
            return {self._selected: 1.0}
        t = self._progress
        weights = {i: w * (1.0 - t) for i, w in self._start_weights.items()}
        weights[self._selected] = weights.get(self._selected, 0.0) + t
        return weights

    def indicator_rect(self) -> QRectF:
        if self.locked or not self._buttons:
            return QRectF()
        if not self._start_weights:
            return QRectF(self._buttons[self._selected].geometry())
        x = y = width = height = 0.0
        for i, weight in self._weights().items():
            r = self._buttons[i].geometry()
            x += weight * r.x()
            y += weight * r.y()
            width += weight * r.width()
            height += weight * r.height()
        return QRectF(x, y, width, height)


class ModeRail(SlidingRail):
    """Segmented operation-mode bar with a single crisp sliding highlight."""

    def __init__(self, motion: InspectorMotion, colors: dict[str, str]) -> None:
        super().__init__(motion, colors, duration_ms=175, margins=(3, 3, 3, 3), spacing=2, stretch_tail=False)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(self.colors["surface"]))
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(self.colors["subtle"]))
        painter.drawRoundedRect(QRectF(self.rect()), 21, 21)
        rect = self.indicator_rect()
        if not rect.isEmpty():
            painter.setPen(QPen(QColor(self.colors["selection_line"]), 1.0))
            painter.setBrush(QColor(self.colors["selected"]))
            painter.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), 18, 18)


class ChipRail(SlidingRail):
    """Format or video-codec chip row where one opaque highlight capsule slides smoothly across chips."""

    def __init__(self, motion: InspectorMotion, colors: dict[str, str]) -> None:
        super().__init__(motion, colors, duration_ms=160, margins=(0, 0, 0, 0), spacing=5, stretch_tail=True)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(self.colors["surface"]))
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = self.colors
        for btn in self._buttons:
            box = QRectF(btn.geometry()).adjusted(0.5, 0.5, -0.5, -0.5)
            if not btn.isEnabled():
                bg, border = c["subtle"], c["line"]
            elif btn.underMouse() and not btn.isChecked():
                bg, border = c["hover"], c["line_strong"]
            else:
                bg, border = c["surface"], c["line_strong"]
            painter.setPen(QPen(QColor(border), 1.0))
            painter.setBrush(QColor(bg))
            painter.drawRoundedRect(box, 9, 9)
        rect = self.indicator_rect()
        if not rect.isEmpty():
            selected_btn = self._buttons[self._selected]
            if selected_btn.isEnabled():
                painter.setPen(QPen(QColor(c["selection_line"]), 1.0))
                painter.setBrush(QColor(c["selected"]))
                painter.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), 9, 9)
