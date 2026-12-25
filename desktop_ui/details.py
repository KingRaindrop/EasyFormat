"""Read-only source details and a plain-text report, using Qt Widgets only."""
from __future__ import annotations

import math
import re
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QApplication, QButtonGroup, QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel,
                               QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy, QStackedWidget, QVBoxLayout,
                               QWidget)

from .i18n import message, tr
from .theme import mono_font, set_role
from .widgets import codec_label

Fact = tuple[str, str, bool]
Section = tuple[str, list[tuple[str | None, list[Fact]]]]
_EMPTY_TAG = re.compile(r"^(?:\[0\]){4}$|^0x0+$", re.IGNORECASE)
_SELECTABLE = Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard


def _source_note(is_demo: bool) -> str:
    if is_demo:
        return tr("示例数据，不参与转换。")
    return tr("这些是 FFprobe 读取的源文件参数。播放器滤镜、渲染器、实时帧率和解码输出格式不属于源文件。")


def _number(value: Any) -> bool:
    # FFprobe uses bounded native integers and doubles; do not feed arbitrary
    # values into float formatters if a fixture or broken probe exceeds those bounds.
    return type(value) in (int, float) and abs(value) <= 10**24


def format_number(value: float | int, max_decimals: int = 3) -> str:
    rounded = round(value, max_decimals) or 0
    text = f"{rounded:,.{max_decimals}f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def format_bytes(size: float | int | None) -> str:
    if not _number(size) or size < 0:
        return tr("未报告")
    if size < 1024:
        return f"{int(size):,} B"
    for power, unit in ((3, "GiB"), (2, "MiB"), (1, "KiB")):
        if size >= 1024**power:
            return tr("{size} {unit}（{bytes} B）", size=format_number(size / 1024**power, 2),
                      unit=unit, bytes=f"{int(size):,}")
    return tr("未报告")


def format_duration(seconds: float | int | None, *, signed: bool = False) -> str:
    if not _number(seconds) or (seconds < 0 and not signed):
        return tr("未报告")
    millis = round(abs(seconds) * 1000)
    whole, remainder = divmod(millis, 1000)
    base = f"{whole // 3600:02d}:{(whole // 60) % 60:02d}:{whole % 60:02d}"
    return ("−" if seconds < 0 else "") + base + (f".{remainder:03d}" if remainder else "")


def format_bitrate(bps: float | int | None) -> str:
    if not _number(bps) or bps <= 0:
        return tr("未报告")
    return f"{format_number(bps / 1000, 3)} kb/s" if bps >= 1000 else f"{format_number(bps, 0)} b/s"


def format_dimensions(stream: dict[str, Any], prefix: str = "") -> str:
    width, height = stream.get(prefix + "width"), stream.get(prefix + "height")
    if type(width) is int and type(height) is int and width > 0 and height > 0:
        return f"{width} × {height} px"
    return tr("未报告")


def _reported(value: Any) -> str:
    if value is None or str(value).strip().lower() in ("", "n/a", "unknown", "unspecified", "und"):
        return tr("未报告")
    return str(value)


def _metric(value: Any, unit: str) -> str:
    return f"{format_number(value)} {unit}" if _number(value) and value > 0 else tr("未报告")


def _level(codec: str, value: Any) -> str:
    if type(value) is not int or value < 0:
        return tr("未报告")
    if codec == "h264" and value in (10, 11, 12, 13, 20, 21, 22, 30, 31, 32, 40, 41, 42, 50, 51, 52, 60, 61, 62):
        return f"{value // 10}.{value % 10}"
    if codec == "hevc" and value in (30, 60, 63, 90, 93, 120, 123, 150, 153, 156, 180, 183, 186):
        return f"{value // 30}.{value % 30 // 3}"
    return tr("{value}（FFprobe 原值）", value=value)


def _scan(value: Any) -> str:
    return {"progressive": tr("逐行（progressive）"), "tt": tr("隔行，顶场先显示（tt）"),
            "bb": tr("隔行，底场先显示（bb）"), "tb": tr("隔行，底场先显示（tb）"),
            "bt": tr("隔行，顶场先显示（bt）")}.get(value, _reported(value))


def _is_cover(stream: dict[str, Any]) -> bool:
    return stream.get("kind") == "video" and bool(
        stream.get("attached_pic") or "attached_pic" in (stream.get("dispositions") or ())
    )


def stream_kind_label(stream: dict[str, Any]) -> str:
    kind = str(stream.get("kind") or "unknown")
    dispositions = stream.get("dispositions") or ()
    if kind == "image":
        return tr("动图") if "animated" in dispositions else tr("图片")
    if kind == "document":
        return tr("文档／表格")
    if _is_cover(stream):
        return tr("封面图")
    return {"video": tr("视频"), "audio": tr("音频"), "subtitle": tr("字幕"),
            "attachment": tr("附件"), "data": tr("数据")}.get(kind, tr("未知轨道"))


def build_overview_facts(name: str, media: dict[str, Any], *, is_demo: bool = False) -> list[Fact]:
    streams = media.get("streams") or []
    first = streams[0] if streams else {}
    kind = first.get("kind")
    is_container = kind not in ("image", "document")
    family = " / ".join(str(fmt) for fmt in (media.get("format_names") or ()) if fmt)
    description = _reported(media.get("format_long_name"))
    stamp = media.get("stamp") or {}
    facts: list[Fact] = [(tr("文件名"), message(name) if is_demo else name, True)]
    if not is_demo:
        facts.append((tr("文件路径"), _reported(media.get("source")), True))
    facts.extend([
        (tr("封装格式族") if is_container else tr("文件格式"), family or description, False),
        (tr("文件大小"), format_bytes(stamp.get("size")), False),
    ])
    if is_container:
        facts.extend([
            (tr("总时长"), format_duration(media.get("duration")), False),
            (tr("容器总码率"), format_bitrate(media.get("bit_rate")), False),
            (tr("开始时间"), format_duration(media.get("start_time"), signed=True), False),
            (tr("轨道数／章节数"), tr("{tracks} 条／{chapters} 章", tracks=len(streams),
                                  chapters=len(media.get("chapters") or ())), False),
        ])
        if description != tr("未报告") and family and description.lower() != family.lower():
            facts.append((tr("格式说明"), description, True))
    elif kind == "image":
        facts.extend([
            (tr("图像尺寸"), format_dimensions(first), False),
            (tr("颜色模式／帧信息"), message(_reported(first.get("title"))), False),
            (tr("透明通道"), tr("有") if "alpha" in (first.get("dispositions") or ()) else tr("无"), False),
        ])
    elif kind == "document":
        facts.append((tr("文档信息"), message(_reported(first.get("title"))), True))
    return facts


def build_track_facts(stream: dict[str, Any], *, is_demo: bool = False) -> list[Fact]:
    codec = str(stream.get("codec") or "unknown")
    kind = stream.get("kind")
    is_cover = _is_cover(stream)
    tag = _reported(stream.get("codec_tag"))
    hex_tag = _reported(stream.get("codec_tag_hex"))
    tags = list(dict.fromkeys(v for v in (tag, hex_tag) if v != tr("未报告") and not _EMPTY_TAG.fullmatch(v)))
    facts: list[Fact] = [
        (tr("原始编码"), tr("未报告") if codec == "unknown" else codec_label(codec), False),
        (tr("编码标签（FourCC／编号）"), " · ".join(tags) or tr("未报告"), False),
        (tr("编码配置（Profile）"), _reported(stream.get("profile")), False),
    ]
    if kind == "video":
        facts.extend([
            (tr("画面尺寸"), format_dimensions(stream), False),
            (tr("编码尺寸（含对齐）"), format_dimensions(stream, "coded_"), False),
            (tr("像素格式（探测值）"), _reported(stream.get("pix_fmt")), False),
            (tr("画面宽高比（DAR）"), _reported(stream.get("display_aspect_ratio")), False),
            (tr("像素宽高比（SAR）"), _reported(stream.get("sample_aspect_ratio")), False),
            (tr("编码级别（Level）"), _level(codec, stream.get("level")), False),
        ])
        if not is_cover:
            facts.extend([
                (tr("平均帧率"), _metric(stream.get("avg_frame_rate"), "fps"), False),
                (tr("基准帧率（非实时）"), _metric(stream.get("r_frame_rate"), "fps"), False),
                (tr("视频轨码率"), format_bitrate(stream.get("bit_rate")), False),
                (tr("扫描方式"), _scan(stream.get("field_order")), False),
                (tr("原始每分量位深"), _metric(stream.get("bits_per_raw_sample"), "bit"), False),
                (tr("色彩范围"), _reported(stream.get("color_range")), False),
                (tr("颜色矩阵"), _reported(stream.get("color_space")), False),
                (tr("传递特性"), _reported(stream.get("color_transfer")), False),
                (tr("色彩原色"), _reported(stream.get("color_primaries")), False),
                (tr("色度位置"), _reported(stream.get("chroma_location")), False),
            ])
    elif kind == "audio":
        channels = stream.get("channels")
        count = tr("{count} 声道", count=format_number(channels)) if _number(channels) and channels > 0 else tr("未报告")
        facts.extend([
            (tr("采样率"), _metric(stream.get("sample_rate"), "Hz"), False),
            (tr("声道数"), count, False),
            (tr("声道布局"), _reported(stream.get("channel_layout")), False),
            (tr("音频轨码率"), format_bitrate(stream.get("bit_rate")), False),
            (tr("原始采样位深"), _metric(stream.get("bits_per_raw_sample"), "bit"), False),
            (tr("标注采样位深"), _metric(stream.get("reported_bits_per_sample"), "bit"), False),
            (tr("样本格式（探测值）"), _reported(stream.get("sample_fmt")), False),
        ])
    if kind in ("video", "audio") and not is_cover:
        timing = [
            (tr("轨道时长"), stream.get("duration"), lambda n: format_duration(n)),
            (tr("轨道开始时间"), stream.get("start_time"), lambda n: format_duration(n, signed=True)),
            (tr("容器记录的帧数"), stream.get("nb_frames"), lambda n: format_number(n, 0)),
        ]
        facts.extend((key, formatter(value), False) for key, value, formatter in timing if _number(value))
    long_name = _reported(stream.get("codec_long_name"))
    if long_name != tr("未报告") and long_name.lower() != codec:
        facts.append((tr("编码全名"), long_name, True))
    language, title = _reported(stream.get("language")), _reported(stream.get("title"))
    if language != tr("未报告"):
        facts.append((tr("语言"), language, False))
    dispositions = stream.get("dispositions") or ()
    flags = {"default": tr("默认"), "forced": tr("强制"), "attached_pic": tr("封面"), "hearing_impaired": tr("听障辅助"),
             "visual_impaired": tr("视障辅助"), "comment": tr("评论"), "dub": tr("配音"), "original": tr("原始")}
    if dispositions:
        facts.append((tr("轨道标记"), " · ".join(flags.get(flag, flag) for flag in dispositions), False))
    if title != tr("未报告"):
        facts.append((tr("轨道标题"), message(title) if is_demo else title, True))
    return facts


def source_sections(name: str, media: dict[str, Any], *, is_demo: bool = False) -> list[Section]:
    sections: list[Section] = [(tr("文件概况"), [(None, build_overview_facts(name, media, is_demo=is_demo))])]
    streams = media.get("streams") or []
    if not streams or streams[0].get("kind") in ("image", "document"):
        return sections
    groups: dict[str, list[tuple[str | None, list[Fact]]]] = {"video": [], "audio": [], "other": []}
    for track in streams:
        kind = track.get("kind")
        group = kind if kind in ("video", "audio") and not _is_cover(track) else "other"
        caption = tr("轨道 #{index} · {kind}", index=track.get("index", "?"), kind=stream_kind_label(track))
        groups[group].append((caption, build_track_facts(track, is_demo=is_demo)))
    for key, title in (("video", tr("视频信息")), ("audio", tr("音频信息")), ("other", tr("其他轨道"))):
        if groups[key]:
            sections.append((title, groups[key]))
    chapters = media.get("chapters") or ()
    if chapters:
        chapter_rows = []
        for index, chapter in enumerate(chapters, 1):
            title = _reported(chapter.get("title"))
            chapter_rows.append((tr("章节 {index}", index=index), [
                (tr("标题"), message(title) if is_demo else title, True),
                (tr("开始"), format_duration(chapter.get("start"), signed=True), False),
                (tr("结束"), format_duration(chapter.get("end"), signed=True), False)]))
        sections.append((tr("章节"), chapter_rows))
    return sections


def format_source_report(sections: list[Section], is_demo: bool) -> str:
    lines = [tr("EasyFormat · 源文件详情"), _source_note(is_demo)]
    for title, blocks in sections:
        lines.extend(("", f"[{title}]"))
        for caption, facts in blocks:
            if caption:
                lines.append(caption)
            for key, value, _ in facts:
                # Keep multi-line metadata readable and prevent it impersonating another report field.
                indented = value.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\n    ")
                lines.append("  " + tr("{key}：{value}", key=key, value=indented))
    return "\n".join(lines)


def _plain_label(text: str, value: str, *, selectable: bool = False, wrap: bool = False) -> QLabel:
    widget = QLabel()
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setText(text)
    set_role(widget, value, repolish_widget=False)
    if wrap:
        widget.setWordWrap(True)
        widget.setMinimumWidth(0)
        widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
    if selectable:
        widget.setTextInteractionFlags(_SELECTABLE)
    return widget


def _facts_grid(facts: list[Fact], columns: int = 3) -> QWidget:
    container = QWidget()
    grid = QGridLayout(container)
    grid.setContentsMargins(0, 0, 0, 0)
    grid.setHorizontalSpacing(12)
    grid.setVerticalSpacing(7)
    for column in range(columns):
        grid.setColumnStretch(column, 1)
    row = column = 0
    for key, value, wide in facts:
        cell = QWidget(container)
        box = QVBoxLayout(cell)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(1)
        box.addWidget(_plain_label(key, "factLabel", wrap=True))
        box.addWidget(_plain_label(value, "factValue" if value != tr("未报告") else "muted", selectable=True, wrap=True))
        if wide:
            if column:
                row, column = row + 1, 0
            grid.addWidget(cell, row, 0, 1, columns)
            row += 1
        else:
            grid.addWidget(cell, row, column)
            column += 1
            if column == columns:
                row, column = row + 1, 0
    return container


class SourceDetailsDialog(QDialog):
    """Read-only native dialog with grouped metadata and a copyable report."""

    def __init__(self, name: str, media: dict[str, Any], *, is_demo: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("sourceDetailsDialog")
        self.setWindowTitle(tr("源文件详情"))
        self.setModal(True)
        self.resize(790, 705)
        self.setMinimumSize(485, 380)
        sections = source_sections(name, media, is_demo=is_demo)
        self._report = format_source_report(sections, is_demo)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        header = QFrame(self)
        set_role(header, "dialogHead", repolish_widget=False)
        head = QVBoxLayout(header)
        head.setContentsMargins(16, 12, 16, 9)
        head.setSpacing(6)
        row = QHBoxLayout()
        row.addWidget(_plain_label(tr("源文件详情"), "dialogTitle"))
        row.addStretch(1)
        toggle = QFrame(header)
        set_role(toggle, "segments", repolish_widget=False)
        buttons = QHBoxLayout(toggle)
        buttons.setContentsMargins(3, 3, 3, 3)
        buttons.setSpacing(2)
        tabs = QButtonGroup(toggle)
        for index, (title, key) in enumerate(((tr("分组详情"), "sourceGroupedView"), (tr("文本报告"), "sourceReportView"))):
            mode = QPushButton(title, toggle)
            mode.setObjectName(key)
            set_role(mode, "segment", repolish_widget=False)
            mode.setCheckable(True)
            mode.setAutoDefault(False)
            tabs.addButton(mode, index)
            buttons.addWidget(mode)
        tabs.button(0).setChecked(True)
        row.addWidget(toggle)
        head.addLayout(row)
        note = _source_note(is_demo)
        head.addWidget(_plain_label(note, "muted", wrap=True))
        root.addWidget(header)

        stack = QStackedWidget(self)
        tabs.idToggled.connect(lambda index, checked: stack.setCurrentIndex(index) if checked else None)
        grouped = QScrollArea(stack)
        grouped.setObjectName("sourceDetailsScroll")
        grouped.setWidgetResizable(True)
        grouped.setFrameShape(QFrame.Shape.NoFrame)
        grouped.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        grouping = QWidget(grouped)
        body = QVBoxLayout(grouping)
        body.setContentsMargins(16, 11, 16, 14)
        body.setSpacing(8)
        headings: dict[str, QLabel] = {}
        for title, blocks in sections:
            headings[title] = heading = _plain_label(title, "sectionTitle")
            body.addWidget(heading)
            for caption, facts in blocks:
                card = QFrame(grouping)
                set_role(card, "trackCard", repolish_widget=False)
                layout = QVBoxLayout(card)
                layout.setContentsMargins(11, 8, 11, 9)
                layout.setSpacing(6)
                if caption:
                    layout.addWidget(_plain_label(caption, "trackTitle", selectable=True))
                layout.addWidget(_facts_grid(facts))
                body.addWidget(card)
        body.addStretch(1)
        grouped.setWidget(grouping)
        stack.addWidget(grouped)

        report_page = QWidget(stack)
        page = QVBoxLayout(report_page)
        page.setContentsMargins(16, 11, 16, 12)
        report = QPlainTextEdit(report_page)
        report.setObjectName("sourcePlainReport")
        report.setAccessibleName(tr("源文件文本报告"))
        report.setPlainText(self._report)
        report.setReadOnly(True)
        report.setFont(mono_font())
        page.addWidget(report)
        stack.addWidget(report_page)
        root.addWidget(stack, 1)

        if len(headings) > 1:
            def jump_to(heading: QLabel) -> None:
                tabs.button(0).setChecked(True)
                body.activate()
                grouped.verticalScrollBar().setValue(max(0, heading.y() - 10))

            shortcuts = QHBoxLayout()
            shortcuts.setSpacing(5)
            shortcuts.addWidget(_plain_label(tr("跳转到"), "muted"))
            for index, (title, heading) in enumerate(headings.items()):
                jump = QPushButton(title, header)
                jump.setObjectName(f"jumpSourceSection-{index}")
                jump.setAutoDefault(False)
                set_role(jump, "link", repolish_widget=False)
                jump.clicked.connect(lambda _, destination=heading: jump_to(destination))
                shortcuts.addWidget(jump)
            shortcuts.addStretch(1)
            head.addLayout(shortcuts)

        footer = QFrame(self)
        set_role(footer, "dialogFoot", repolish_widget=False)
        foot = QHBoxLayout(footer)
        foot.setContentsMargins(16, 9, 16, 9)
        copy = QPushButton(tr("复制完整报告"), footer)
        copy.setObjectName("copySourceReport")
        copy.setAutoDefault(False)
        set_role(copy, "secondary", repolish_widget=False)
        self._status = _plain_label("", "muted", wrap=True)
        copy.clicked.connect(self._copy_report)
        foot.addWidget(copy)
        foot.addWidget(self._status, 1)
        close = QPushButton(tr("关闭"), footer)
        close.setObjectName("closeSourceDetails")
        set_role(close, "secondary", repolish_widget=False)
        close.setDefault(True)
        close.clicked.connect(self.accept)
        foot.addWidget(close)
        root.addWidget(footer)

    def _copy_report(self) -> None:
        QApplication.clipboard().setText(self._report)
        self._status.setText(tr("已复制到剪贴板"))


def show_source_details(parent: QWidget | None, name: str, media: dict[str, Any], *, is_demo: bool = False) -> None:
    SourceDetailsDialog(name, media, is_demo=is_demo, parent=parent).exec()
