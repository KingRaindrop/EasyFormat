"""Keyboard-accessible theme picker for the settings dialog."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QAbstractButton, QButtonGroup, QGridLayout, QSizePolicy, QWidget

from .accents import ACCENTS
from .i18n import tr
from .theme import colors_for
from .widgets import button, frame, hbox, icon, label, vbox


class ColorButton(QAbstractButton):
    """A swatch shows the actual primary color and a non-color selection cue."""

    def __init__(self, key: str, window):
        super().__init__()
        self.key = key
        self.host = window
        self.setObjectName("accent-" + key)
        self.setText(tr(ACCENTS[key].name))
        self.setAccessibleName(self.text())
        self.setCheckable(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumSize(80, 66)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.clicked.connect(lambda: window.set_accent(key))

    def paintEvent(self, event):
        colors = colors_for(self.host.mode, self.key)
        selected = self.isChecked()
        focused = self.hasFocus()
        hover = self.underMouse()
        surface = "selected" if selected or hover else "subtle"
        outline = "focus" if focused else "selection_line" if selected or hover else surface
        rect = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(QColor(colors[outline]), 2 if selected or focused else 1))
            painter.setBrush(QColor(colors[surface]))
            painter.drawRoundedRect(rect, 16, 16)
            size = min(44, self.height() - 38)
            center = QPointF(rect.center().x(), rect.center().y() - 11)
            radius = size / 2 - (2 if self.isDown() else 0)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(colors["primary"]))
            painter.drawEllipse(center, radius, radius)
            if selected:
                painter.setPen(QPen(QColor(colors["on_primary"]), 2.5, Qt.PenStyle.SolidLine,
                                    Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                painter.drawPolyline([center + QPointF(-7, 0), center + QPointF(-2, 5),
                                      center + QPointF(8, -5)])
            painter.setPen(QColor(colors["accent_ink"] if selected else colors["body"]))
            font = painter.font()
            font.setBold(selected)
            painter.setFont(font)
            caption = QRectF(0, center.y() + size / 2 + 3, self.width(), 21)
            painter.drawText(caption, Qt.AlignmentFlag.AlignCenter, self.text())


class AppearanceEditor(QWidget):
    def __init__(self, window):
        super().__init__()
        self.host = window
        self.setObjectName("appearanceEditor")
        layout = vbox(self, (2, 4, 2, 2), 13)
        mode_row = hbox()
        mode_row.addWidget(label(tr("外观模式"), "sectionTitle"))
        mode_row.addStretch(1)
        controls = frame("segments")
        row = hbox(controls, (4, 4, 4, 4), 3)
        self.modes = {}
        self.mode_group = QButtonGroup(self)
        for key, text in (("light", tr("亮色模式")), ("dark", tr("暗色模式"))):
            action = button(text, "segment", "appearance-" + key)
            action.setCheckable(True)
            self.mode_group.addButton(action)
            action.clicked.connect(lambda _, name=key: window.apply_appearance(name))
            self.modes[key] = action
            row.addWidget(action)
        mode_row.addWidget(controls)
        layout.addLayout(mode_row)
        heading = vbox(spacing=3)
        heading.addWidget(label(tr("主题色"), "sectionTitle"))
        heading.addWidget(label(tr("选择颜色后，按钮、选中项和进度条会立即更新。"), "muted", True))
        layout.addLayout(heading)
        self.group = QButtonGroup(self)
        grid = QGridLayout()
        grid.setSpacing(9)
        for index, key in enumerate(ACCENTS):
            swatch = ColorButton(key, window)
            self.group.addButton(swatch, index)
            grid.addWidget(swatch, index // 4, index % 4)
        layout.addLayout(grid, 1)
        self.sync()

    def sync(self):
        for key, action in self.modes.items():
            active = self.host.mode == key
            action.setChecked(active)
            action.setIcon(icon("sun" if key == "light" else "moon",
                                self.host.colors["accent_ink" if active else "muted"], 16))
        for swatch in self.group.buttons():
            swatch.setChecked(swatch.key == self.host.accent)
            swatch.update()
