"""Native track preview. Keep the source cells alive across plan revisions."""
from __future__ import annotations

from PySide6.QtCore import QRectF, QSignalBlocker, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QHeaderView, QStyle, QStyledItemDelegate,
                               QTableWidget, QTableWidgetItem, QWidget)

from .controller import Item, audio_only
from .i18n import message, tr
from .widgets import codec_label, hbox, kind_label


def _track_meta(track: dict, *, generated_title: bool) -> str:
    parts = []
    if track["width"] and track["height"]:
        parts.append(f"{track['width']}×{track['height']}")
    if track["sample_rate"]:
        parts.append(f"{track['sample_rate'] / 1000:g} kHz")
    if track["channels"]:
        parts.append(f"{track['channels']}ch")
    parts.extend(track[key] for key in ("channel_layout", "language") if track.get(key))
    if title := track.get("title"):
        parts.append(message(title) if generated_title else title)
    return " · ".join(parts) or "—"


class _ActionDelegate(QStyledItemDelegate):
    """Paint only visible action labels. The text is also exposed to accessibility APIs."""

    def __init__(self, colors: dict, parent: QWidget):
        super().__init__(parent)
        self.colors = colors

    def paint(self, painter, option, index) -> None:
        self.initStyleOption(option, index)
        text, option.text = option.text, ""
        option.widget.style().drawControl(QStyle.ControlElement.CE_ItemViewItem, option, painter, option.widget)
        tone = index.data(Qt.ItemDataRole.UserRole)
        color, fill = ("muted", "hover") if tone == "muted" else (tone, tone + "_bg")
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        font = option.font
        font.setPixelSize(12)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        metrics = QFontMetrics(font)
        text = metrics.elidedText(text, Qt.TextElideMode.ElideRight, max(0, option.rect.width() - 24))
        rect = QRectF(option.rect)
        rect.setLeft(rect.left() + 5)
        rect.setWidth(metrics.horizontalAdvance(text) + 16)
        rect.adjust(0, 6, 0, -6)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(self.colors[fill]))
        painter.drawRoundedRect(rect, 8, 8)
        painter.setPen(QColor(self.colors[color]))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
        painter.restore()


class TrackTable(QTableWidget):
    def __init__(self, item: Item, colors: dict, toggle) -> None:
        media = item.kind not in ("image", "document")
        labels = ((tr("选用"), tr("索引"), tr("类型 / 输入编码"), tr("轨道参数"), tr("计划动作")) if media else
                  (tr("类型 / 输入编码"), tr("源文件参数"), tr("计划动作")))
        super().__init__(len(item.streams), len(labels))
        self.streams = item.streams
        self.setObjectName("trackMatrix")
        self.setAccessibleName(tr("媒体轨道列表") if media else tr("转换计划"))
        self.setHorizontalHeaderLabels(labels)
        self.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setWordWrap(False)
        self.setShowGrid(False)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(38)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        header = self.horizontalHeader()
        header.setFixedHeight(32)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        if len(item.streams) <= 10:
            self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        if media:
            for col, width in ((0, 48), (1, 54), (2, 148)):
                header.setSectionResizeMode(col, QHeaderView.ResizeMode.Fixed)
                header.resizeSection(col, width)
        self.setFixedHeight(34 + min(10, len(item.streams)) * 38)
        self.setItemDelegateForColumn(len(labels) - 1, _ActionDelegate(colors, self))
        self._rows = []
        offset = 2 if media else 0
        for row, track in enumerate(self.streams):
            idx = track["index"]
            check = None
            if media:
                holder = QWidget()
                line = hbox(holder)
                line.setAlignment(Qt.AlignmentFlag.AlignCenter)
                check = QCheckBox()
                check.setObjectName(f"track-{idx}")
                check.setAccessibleName(tr("选择轨道 #{index}", index=idx))
                check.toggled.connect(lambda flag, key=idx: toggle(item, key, flag))
                line.addWidget(check)
                self.setCellWidget(row, 0, holder)
                self.setItem(row, 1, QTableWidgetItem(f"#{idx}"))
            self.setItem(row, offset, QTableWidgetItem(f"{kind_label(track)}  {codec_label(track['codec'])}"))
            props = _track_meta(track, generated_title=item.is_demo or not media)
            meta = QTableWidgetItem(props)
            meta.setToolTip(props.replace("<", "&lt;"))
            self.setItem(row, offset + 1, meta)
            action = QTableWidgetItem()
            self.setItem(row, offset + 2, action)
            self._rows.append((idx, track["kind"], check, action))

    def update_plan(self, item: Item, issues: dict, locked: bool) -> None:
        actions = {track["index"]: track for spec in (item.plan or {}).get("outputs", []) for track in spec["tracks"]}
        indices = item.request["indices"]
        selected = set(indices) if indices is not None else None
        only_audio = audio_only(item.request)
        for idx, kind, check, cell in self._rows:
            irrelevant = only_audio and kind != "audio"
            chosen = not irrelevant if selected is None else idx in selected
            if check is not None:
                if check.isChecked() != chosen:
                    with QSignalBlocker(check):
                        check.setChecked(chosen)
                enabled = not locked and (not irrelevant or chosen)
                if check.isEnabled() != enabled:
                    check.setEnabled(enabled)
            if idx in issues:
                text, tone = tr("拦截  BLOCKED"), "error"
            elif idx in actions:
                action = actions[idx]
                text, tone = (tr("原样复制  COPY"), "copy") if action["action"] == "copy" else (tr("重新编码  ENCODE"), "warn")
                text += f" · {codec_label(action['codec'])}"
                if action.get("encoder") and kind == "video":
                    text += f" · {action['encoder']}"
                    if bitrate := action.get("video_bitrate_kbps"):
                        text += f" · {bitrate} kbps"
                    if action.get("video_width"):
                        text += f" · {action['video_width']}×{action['video_height']}"
                    if fps := action.get("video_fps"):
                        text += f" · {fps:g} fps"
                    if action.get("video_cpu_auto"):
                        text += tr(" · 智能分配")
                    if threads := action.get("video_threads"):
                        text += tr(" · {threads} 线程", threads=threads)
                    if segments := action.get("video_segments"):
                        text += tr(" · {segments} 段并行", segments=segments)
                if rate := action.get("audio_sample_rate"):
                    text += f" · {rate / 1000:g} kHz"
                if bitrate := action.get("audio_bitrate_kbps"):
                    text += f" · {bitrate} kbps"
                if channels := action.get("audio_channels"):
                    text += f" · {channels}ch"
            else:
                text, tone = (tr("非音轨") if irrelevant else tr("未选择") if not chosen else tr("等待预览")), "muted"
            if cell.text() != text:
                # One dataChanged notification per track, including the tooltip
                # and the delegate's tone, instead of three separate updates.
                self.model().setItemData(self.indexFromItem(cell), {
                    Qt.ItemDataRole.DisplayRole: text,
                    Qt.ItemDataRole.ToolTipRole: text.replace("<", "&lt;"),
                    Qt.ItemDataRole.UserRole: tone,
                })
