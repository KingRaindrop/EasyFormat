"""The EasyFormat Windows workbench, rendered entirely with Qt Widgets."""
from __future__ import annotations

import sys
from itertools import islice
from pathlib import Path

from PySide6.QtCore import QEvent, QPoint, QSettings, QSignalBlocker, QSize, Qt, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QLabel, QMainWindow,
                               QMenu, QMessageBox, QProgressBar, QPushButton, QWidget)

from format_core.hardware import resolve_video_encoder
from format_core.model import VIDEO_REQUEST_FIELDS
from format_core.planner import VIDEO_CODEC_OPTIONS, VIDEO_DEFAULT_CODEC, VIDEO_ENCODERS
from format_core.workbench import INPUT_EXTENSIONS
from .accents import ACCENT_KEY, normalize_accent
from .controller import ANIM_TARGETS, MAX_FILES, Item, STATUS, WorkbenchController, audio_only, request_for
from .details import show_source_details
from .encoding import (AUDIO_KEYS, AudioControls, VideoAcceleration, audio_enabled, compatible_audio,
                       hardware_report, video_capabilities)
from .failures import failure_hint
from .i18n import SYSTEM, language, message, preference, resolve_language, set_language, tr
from .motion import ChipRail, InspectorMotion, ModeRail
from .recovery import recovery_settings
from .resources import load_resources
from .settings import SettingsDialog
from .theme import PALETTES, apply_theme, colors_for, set_prop
from .tracks import TrackTable
from .video import VideoControls, gpu_caption
from .widgets import (VIDEO_CODEC_LABELS, ElidedLabel, application_icon, brand_symbol, button, codec_label, frame, glyph, hbox, icon,
                      kind_label,
                      label, media_illustration, repolish, role, scroll, size_label, timecode, vbox)

_PAGE_SIZE = 20
_MODES = (("remux", "换封装"), ("extract", "原样提取"), ("transcode", "明确转码"))
_NOTES = {
    "remux": "只换容器，保留原始编码。遇到不兼容的轨道时，转换会暂停，等你调整选择。",
    "extract": "直接复制所选音轨，每条音轨单独输出。选择「自动匹配」会按原始编码匹配格式。",
    "transcode": "视频转码默认复制原音轨。需要更改音频编码时，请勾选「重新编码音频」。",
}
_TONE = {"ready": "success", "done": "success", "blocked": "warn", "error": "error", "running": "warn"}


def _clear(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        if widget := item.widget():
            widget.hide()
            widget.setParent(None)
            widget.deleteLater()
        elif child := item.layout():
            _clear(child)
            child.deleteLater()


def _tone(widget, tone: str) -> None:
    if widget.property("tone") != tone:
        widget.setProperty("tone", tone)
        repolish(widget)


def _flat_tag(text: str, tone: str = "info") -> QLabel:
    out = label(text, "tag")
    out.setProperty("tone", tone)
    return out


def _source_icon(item: Item) -> str:
    if item.kind in ("image", "document"):
        return "picture" if item.kind == "image" else "document"
    if any(s["kind"] == "video" and not s.get("attached_pic") for s in item.streams):
        return "film"
    return "audio" if any(s["kind"] == "audio" for s in item.streams) else "file"


def _output_label(path: str | None, source_folder: bool) -> str:
    return tr("各自的原文件夹") if source_folder else path or tr("源文件同级 / 已转换")


class QueueCard(QFrame):
    def __init__(self, host: WorkbenchWindow, item: Item) -> None:
        super().__init__()
        role(self, "fileRow")
        self.host, self.item = host, item
        self.setObjectName("queue-" + item.id)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(86)
        layout = vbox(self, (12, 10, 10, 6), 3)
        top = hbox(spacing=8)
        self.mark = label(value="fileIcon")
        self.mark.setFixedSize(38, 38)
        self.mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        top.addWidget(self.mark)
        text = vbox(spacing=0)
        self.title = ElidedLabel(value="fileName")
        self.meta = ElidedLabel(value="mono")
        text.addWidget(self.title)
        text.addWidget(self.meta)
        top.addLayout(text, 1)
        self.number = label(value="mono")
        top.addWidget(self.number)
        layout.addLayout(top)
        end = hbox()
        self.status = label(value="status")
        end.addWidget(self.status)
        end.addStretch(1)
        self.remove = button("", "icon", "remove-" + item.id, lambda: host.controller.remove(item.id))
        self.remove.setFixedSize(32, 32)
        self.remove.setToolTip(tr("从队列移除"))
        end.addWidget(self.remove)
        layout.addLayout(end)
        self.source_notice = label(value="muted", wrap=True)
        layout.addWidget(self.source_notice)
        self._source = self._state = self._appearance = None
        self._index = self._active = self._notice = None

    def update_item(self, index: int, selected: bool) -> None:
        item = self.item
        # Status changes are frequent. Keep them independent of path parsing,
        # text measurement, accessibility updates and icon generation.
        source = (item.path, id(item.media))
        if self._source != source:
            self._source = source
            name, media = item.name, item.media or {}
            self.setAccessibleName(name)
            self.title.set_full(name)
            self.remove.setAccessibleName(tr("移除 {name}", name=name))
            self.meta.set_full(tr("示例 · 只预览") if item.is_demo else " · ".join(filter(None, (
                item.ext.upper(), size_label((media.get("stamp") or {}).get("size")),
                timecode(media["duration"]) if media.get("duration") is not None else ""))))
            self._symbol = _source_icon(item)
        appearance = (selected, self.host.mode, self.host.accent, self._symbol)
        if self._appearance != appearance:
            self._appearance = appearance
            set_prop(self, "selected", selected)
            set_prop(self.mark, "selected", selected)
            colors = self.host.colors
            self.mark.setPixmap(glyph(self._symbol, colors["on_primary"] if selected else colors["muted"], 20))
            self.remove.setIcon(icon("x", colors["muted"], 13))
        if self._index != index:
            self._index = index
            self.number.setText(f"{index:02}")
        state = item.status, item.priority
        if self._state != state:
            self._state = state
            flag = tr("  ·  优先") if item.priority and item.status != "done" else ""
            self.status.setText(f"●  {tr(STATUS[item.status])}{flag}")
            _tone(self.status, _TONE.get(item.status, "info"))
        if self._notice != item.source_notice:
            self._notice = item.source_notice
            self.source_notice.setText(message(item.source_notice))
            self.source_notice.setVisible(bool(item.source_notice))
        if self._active != self.host.controller.active:
            self._active = self.host.controller.active
            self.remove.setEnabled(not self._active)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.host.controller.select(self.item.id)
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.host.controller.select(self.item.id)
        elif event.key() == Qt.Key.Key_Menu or (event.key() == Qt.Key.Key_F10 and event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
            self._menu(self.mapToGlobal(QPoint(12, self.height())))
        else:
            super().keyPressEvent(event)
            return
        event.accept()

    def contextMenuEvent(self, event) -> None:
        self._menu(event.globalPos())
        event.accept()

    def _menu(self, position) -> None:
        self.host.controller.select(self.item.id)
        menu = QMenu(self)
        details = menu.addAction(tr("查看源文件详情"))
        priority = menu.addAction(tr("取消优先") if self.item.priority else tr("优先转换"))
        priority.setEnabled(not self.host.controller.active and not self.item.is_demo and self.item.status != "done")
        remove = menu.addAction(tr("从队列移除"))
        details.setEnabled(bool(self.item.media))
        remove.setEnabled(not self.host.controller.active)
        chosen = menu.exec(position)
        if chosen == details:
            self.host.show_details(self.item)
        elif chosen == priority:
            self.host.controller.toggle_priority(self.item.id)
        elif chosen == remove:
            self.host.controller.remove(self.item.id)
        menu.deleteLater()


class WorkbenchWindow(QMainWindow):
    def __init__(self, *, tools_dir: str | None = None, explorer_menu=None, settings: QSettings | None = None) -> None:
        super().__init__()
        self.settings = settings if settings is not None else QSettings("EasyFormat", "EasyFormat")
        set_language(preference(self.settings))
        self._set_title()
        self.setObjectName("easyFormatWindow")
        if self.windowIcon().isNull():
            self.setWindowIcon(application_icon())
        self.setMinimumSize(1024, 680)
        self.resize(1400, 880)
        self.setAcceptDrops(True)
        self.motion = InspectorMotion(self.settings, self)
        system_mode = "dark" if QApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark else "light"
        self.mode = self.settings.value("appearance/theme", system_mode)
        if self.mode not in PALETTES:
            self.mode = "light"
        self.accent = normalize_accent(self.settings.value(ACCENT_KEY))
        self.controller = WorkbenchController(tools_dir=tools_dir, explorer_menu=explorer_menu,
                                              settings=settings if settings is not None else recovery_settings(), parent=self)
        self.controller.resources = load_resources(self.settings)
        from .updates import ReleaseCheck
        self.updates = ReleaseCheck(self.settings, self)
        self.updates.available.connect(lambda text: self.show_notice("info", text))
        self._tools_dialog = None
        self._toast_timer = QTimer(self, singleShot=True)
        self._toast_timer.timeout.connect(lambda: self.toast.hide())
        self.controller.changed.connect(self.sync)
        self.controller.progress_changed.connect(self._sync_progress)
        self.controller.message.connect(self.show_notice)
        self._build_view()
        self.controller.restore_session()
        QTimer.singleShot(0, self, self._startup)

    def _startup(self) -> None:
        c = self.controller
        if c._closing:
            return
        if not c.recovery_prompt:
            c.refresh_tools()
            return
        # A native crash report gets first attention. Don't stack two modal dialogs.
        if QApplication.activeModalWidget() is not None:
            QTimer.singleShot(150, self, self._startup)
            return
        dialog = QDialog(self)
        dialog.setObjectName("recoverQueue")
        dialog.setWindowTitle(tr("恢复转换队列 · EasyFormat"))
        box = vbox(dialog, (24, 22, 24, 20), 14)
        count = len(c.interrupted)
        title = tr("继续上次中断的转换？") if count else tr("上次的队列已恢复")
        box.addWidget(label(title, "sectionTitle"))
        box.addWidget(label(tr("EasyFormat 上次未正常退出。已找回 {total} 个文件的转换设置。", total=len(c.items)), "body", True))
        summary = frame("source")
        details = vbox(summary, (16, 14, 16, 14), 7)
        done = sum(i.status == "done" for i in c.items.values())
        details.addWidget(label(tr("待继续 {count} 项    ·    已完成 {done} 项    ·    仅恢复 {other} 项",
                                   count=count, done=done, other=len(c.items) - done - count), "fileName", True))
        output = _output_label(*c.destination)
        destination = ElidedLabel(tr("输出到 {destination}", destination=output), "muted")
        destination.setToolTip(output.replace("<", "&lt;"))
        details.addWidget(destination)
        box.addWidget(summary)
        if count:
            box.addWidget(label(tr("只继续上次已开始或排队等待转换的任务。已完成的文件会跳过，符合条件的视频会复用已保存的分段。"), "body", True))
            box.addWidget(label(tr("不会覆盖原文件。源文件或转换方案有变化、已有部分输出的任务需要单独核对。"), "muted", True))
        else:
            box.addWidget(label(tr("没有可直接继续的任务。可核对文件和设置后手动开始转换。"), "muted", True))
        actions = hbox()
        discard = button(tr("不恢复队列"), "link", "discardQueue", lambda: dialog.done(2))
        discard.setToolTip(tr("只清除本次队列记录，保留源文件、成品和视频断点。"))
        actions.addWidget(discard)
        actions.addStretch(1)
        review = button(tr("仅恢复队列") if count else tr("查看队列"), "secondary" if count else "primary",
                        "reviewQueue", dialog.reject)
        review.setDefault(True)
        actions.addWidget(review)
        if count:
            actions.addWidget(button(tr("继续转换"), "primary", "continueQueue", dialog.accept))
        box.addLayout(actions)
        dialog.setFixedWidth(520)
        dialog.finished.connect(self._recovery_decided)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.open()
        review.setFocus()

    def _recovery_decided(self, result: int) -> None:
        c = self.controller
        if not c._closing:
            c.decide_recovery({1: "continue", 2: "discard"}.get(result, "review"))
            c.refresh_tools()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if (event.type() == QEvent.Type.LocaleChange and hasattr(self, "toast")
                and preference(self.settings) == SYSTEM and resolve_language(SYSTEM) != language()):
            set_language(SYSTEM)
            self.retranslate()
            if self._tools_dialog is not None:
                self._tools_dialog.retranslate()

    def retranslate(self) -> None:
        """Replace only the widget tree. Jobs, recovery and signals belong to the controller."""
        self.motion.stop()
        self._toast_timer.stop()
        checked, scope = self.overwrite.isChecked(), self._overwrite_scope
        queue_y = self.queue_scroll.verticalScrollBar().value()
        config_y = self.config_scroll.verticalScrollBar().value()
        old = self.takeCentralWidget()
        old.hide()
        old.deleteLater()
        self._set_title()
        self._build_view()
        if checked and self._overwrite_scope == scope and self.controller.can_overwrite:
            self.overwrite.setChecked(True)

        def restore_scroll() -> None:
            self.queue_scroll.verticalScrollBar().setValue(queue_y)
            self.config_scroll.verticalScrollBar().setValue(config_y)

        QTimer.singleShot(0, self.centralWidget(), restore_scroll)

    def _build_view(self) -> None:
        self._cards: dict[str, QueueCard] = {}
        self._running: list[Item] = []
        self._page_key = self._output_key = self._tools_key = self._pending_key = None
        self._inspect_key = None
        self._inspector_item = None
        self._inspector_shell = None
        self._mode_rail: ModeRail | None = None
        self._mode_note: QLabel | None = None
        self._target_heading: QLabel | None = None
        self._target_slot = None
        self._target_rail: ChipRail | None = None
        self._alpha_note: QLabel | None = None
        self._transcode_slot = None
        self._codec_rail: ChipRail | None = None
        self._codec_default_note: QLabel | None = None
        self._codec_hint: QLabel | None = None
        self._audio_check: QCheckBox | None = None
        self._acceleration: VideoAcceleration | None = None
        self._video_controls: VideoControls | None = None
        self._audio_controls: AudioControls | None = None
        self._table: TrackTable | None = None
        self._tail_slot = None
        self._transcode_shape = None
        self._focus_restore: tuple[str, QWidget | None] | None = None
        self._progress = None
        self._progress_note = None
        self._icons: list[tuple[QWidget, str, str, int]] = []

        root = QWidget()
        root.setObjectName("workbench")
        self.setCentralWidget(root)
        layout = vbox(root, spacing=0)
        layout.addWidget(self._topbar())
        content = QWidget()
        body = vbox(content, (24, 6, 24, 16), 14)
        body.addLayout(self._workspace_header())
        panels = hbox(spacing=14)
        panels.addWidget(self._queue_panel(), 1)
        panels.addWidget(self._properties_panel(), 3)
        body.addLayout(panels, 1)
        body.addWidget(self._dock())
        layout.addWidget(content, 1)

        self.toast = frame("notice")
        self.toast.setParent(root)
        self.toast.setObjectName("workbenchNotice")
        toast_row = hbox(self.toast, (11, 7, 7, 7))
        self.toast_text = label("", wrap=True)
        toast_row.addWidget(self.toast_text, 1)
        dismiss = button("", "icon", callback=self.toast.hide)
        dismiss.setAccessibleName(tr("关闭提示"))
        self._attach_icon(dismiss, "x")
        dismiss.setFixedSize(32, 32)
        toast_row.addWidget(dismiss)
        self.toast.hide()
        self.apply_appearance(self.mode, persist=False)

    @property
    def colors(self) -> dict:
        return colors_for(self.mode, self.accent)

    def set_accent(self, key: str) -> None:
        key = normalize_accent(key)
        if key == self.accent:
            return
        self.accent = key
        self.settings.setValue(ACCENT_KEY, key)
        self.settings.sync()
        self._inspect_key = None
        self.apply_appearance(self.mode, persist=False)
        if self.settings.status() != QSettings.Status.NoError:
            self.show_notice("warn", tr("主题色未能保存，当前会话仍然有效。"))

    def _attach_icon(self, widget, name: str, color: str = "muted", size: int = 17) -> None:
        self._icons.append((widget, name, color, size))

    def apply_appearance(self, mode: str, *, persist: bool = True) -> None:
        if persist:
            self.settings.setValue("appearance/theme", mode)
        self.light.setChecked(mode == "light")
        self.dark.setChecked(mode == "dark")
        if self.mode == mode and self._inspect_key is not None:
            return
        self.motion.stop()
        self.mode = mode
        apply_theme(QApplication.instance(), mode, self.accent)
        self.brand_mark.setPixmap(brand_symbol(self.colors, self.accent))
        if self._tools_dialog is not None:
            self._tools_dialog.appearance.sync()
        for widget, name, color, size in self._icons:
            if isinstance(widget, QLabel):
                widget.setPixmap(glyph(name, self.colors[color], size))
            else:
                rendered = icon(name, self.colors[color], size)
                if color == "on_primary":
                    rendered.addPixmap(glyph(name, self.colors["muted"], size), QIcon.Mode.Disabled)
                widget.setIcon(rendered)
                widget.setIconSize(QSize(size, size))
        self._inspect_key = None
        self._inspector_shell = None
        self.sync()

    def _icon_label(self, name: str, value: str | None = None, fixed: int = 18, color: str = "muted", size: int = 17) -> QLabel:
        out = label(value=value)
        out.setFixedSize(fixed, fixed)
        out.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._attach_icon(out, name, color, size)
        return out

    def _set_title(self) -> None:
        self.setWindowTitle(tr("格式工厂 · 精密媒体工作台"))

    def _topbar(self) -> QFrame:
        bar = frame("topbar")
        bar.setFixedHeight(64)
        row = hbox(bar, (24, 0, 24, 0), 10)
        mark = label()
        mark.setObjectName("brandMark")
        mark.setFixedSize(40, 40)
        self.brand_mark = mark
        row.addWidget(mark)
        brand_widget = QWidget()
        brand = vbox(brand_widget, spacing=0)
        title = tr("格式工厂")
        brand.addWidget(label(title, "brandTitle"))
        if title != "EasyFormat":
            brand.addWidget(label("EasyFormat", "brandSub"))
        row.addWidget(brand_widget, alignment=Qt.AlignmentFlag.AlignVCenter)
        row.addStretch(1)
        self.engine = button(tr("◌  检测引擎  ›"), "link", "engineStatus", self._open_settings)
        row.addWidget(self.engine)
        toggle = frame("segments")
        tint = hbox(toggle, (4, 4, 4, 4), 2)
        self.light = button("", "segment", "lightTheme", lambda: self.apply_appearance("light"))
        self.dark = button("", "segment", "darkTheme", lambda: self.apply_appearance("dark"))
        for bt, hint, name in ((self.light, tr("亮色模式"), "sun"), (self.dark, tr("暗色模式"), "moon")):
            bt.setCheckable(True)
            bt.setFixedSize(38, 32)
            bt.setProperty("themeSwitch", True)
            bt.setToolTip(hint)
            bt.setAccessibleName(hint)
            self._attach_icon(bt, name)
            tint.addWidget(bt)
        row.addWidget(toggle, alignment=Qt.AlignmentFlag.AlignVCenter)
        tools = button("", "icon", "showSettings", self._open_settings)
        tools.setAccessibleName(tr("工具链设置"))
        tools.setToolTip(tr("设置"))
        tools.setFixedSize(36, 36)
        self._attach_icon(tools, "settings", "body", 21)
        row.addWidget(tools)
        return bar

    def _workspace_header(self):
        row = hbox(margins=(2, 0, 0, 4), spacing=10)
        titles = vbox(spacing=3)
        titles.addWidget(label(tr("媒体转换工作台"), "title"))
        titles.addWidget(label(tr("批量转换音视频、图片与文档，在输出前核对每个文件的处理方式。"), "subtitle"))
        row.addLayout(titles, 1)
        self._import_buttons = []
        if not getattr(sys, "frozen", False):
            # The offline sample is for source-mode previews and UI tests only.
            demo = button(tr("查看示例"), "tonal", "addDemo", self.controller.add_demo)
            self._attach_icon(demo, "play", "accent_ink", 18)
            self._import_buttons.append(demo)
        self.add = button(tr("添加文件"), "primary", "addFiles", self._pick_files)
        self._attach_icon(self.add, "plus", "on_primary", 20)
        self._import_buttons.append(self.add)
        for action in self._import_buttons:
            action.setProperty("large", True)
            row.addWidget(action)
        return row

    def _panel_head(self, panel_layout, title: str, name: str):
        head = frame("panelHead")
        head.setFixedHeight(54)
        row = hbox(head, (18, 0, 18, 0), 9)
        row.addWidget(self._icon_label(name, fixed=20, color="accent_ink", size=20))
        row.addWidget(label(title, "sectionTitle"))
        panel_layout.addWidget(head)
        return row

    def _queue_panel(self):
        widget = frame("panel")
        widget.setObjectName("fileQueue")
        widget.setAccessibleName(tr("文件队列"))
        layout = vbox(widget, spacing=0)
        header = self._panel_head(layout, tr("文件队列"), "files")
        header.setSpacing(6)
        self.count = label("0", "badge")
        self.count.setProperty("tone", "accent")
        header.addWidget(self.count, alignment=Qt.AlignmentFlag.AlignVCenter)
        header.addStretch(1)
        self.clear = button(tr("清理已完成"), "link", "clearDone", self.controller.clear_done)
        header.addWidget(self.clear)
        listing = QWidget()
        stack = vbox(listing, (12, 0, 12, 12), 10)
        self.recovery_panel = frame("source")
        self.recovery_panel.setObjectName("pendingVideos")
        recovery = vbox(self.recovery_panel, (11, 9, 11, 8), 5)
        heading = hbox(spacing=6)
        heading.addWidget(self._icon_label("convert", color="accent_ink"))
        self.recovery_title = label("", "fileName")
        heading.addWidget(self.recovery_title, 1)
        recovery.addLayout(heading)
        self.recovery_files = ElidedLabel(value="muted")
        self.recovery_output = ElidedLabel(value="muted")
        recovery.addWidget(self.recovery_files)
        recovery.addWidget(self.recovery_output)
        actions = hbox(spacing=4)
        self.restore = button(tr("恢复到队列"), "tonal", "restoreVideos", self.controller.restore_videos)
        self.restore.setToolTip(tr("恢复原设置并重新预览。核对后再开始转换。"))
        self.dismiss_recovery = button(tr("忽略"), "link", "dismissVideos", self.controller.dismiss_videos)
        self.dismiss_recovery.setToolTip(tr("仅移除这组恢复记录。保留源文件、成品和已保存的分段。"))
        actions.addWidget(self.restore)
        actions.addStretch(1)
        actions.addWidget(self.dismiss_recovery)
        recovery.addLayout(actions)
        stack.addWidget(self.recovery_panel)
        self.queue_rows = vbox(spacing=6)
        stack.addLayout(self.queue_rows)
        self.drop = button(tr("拖入文件或点击选择\n支持音视频、图片和文档"), "drop", "dropArea", self._pick_files)
        self._attach_icon(self.drop, "upload", "accent_ink", 23)
        stack.addWidget(self.drop)
        stack.addStretch(1)
        self.queue_scroll = scroll(listing)
        # Keep a baseline for the list while allowing longer translated headers to fit.
        self.queue_scroll.setMinimumWidth(254)
        self.queue_scroll.setObjectName("queueScroll")
        layout.addWidget(self.queue_scroll, 1)
        self.pages = QWidget()
        pages = hbox(self.pages, (10, 4, 10, 6), 4)
        self.page = QComboBox()
        self.page.setObjectName("queuePage")
        self.page.setAccessibleName(tr("跳转到文件队列页码"))
        self.page.currentIndexChanged.connect(self._go_to_page)
        self.prev_page = button(tr("上一页"), "link", "previousPage", lambda: self._go_to_page(self.page.currentIndex() - 1))
        self.next_page = button(tr("下一页"), "link", "nextPage", lambda: self._go_to_page(self.page.currentIndex() + 1))
        pages.addWidget(self.prev_page)
        pages.addWidget(self.page, 1)
        pages.addWidget(self.next_page)
        layout.addWidget(self.pages)
        foot = frame("panelFoot")
        foot.setMinimumHeight(44)
        row = hbox(foot, (16, 2, 16, 2), 5)
        row.addWidget(self._icon_label("shield", fixed=16, color="copy", size=16))
        row.addWidget(label(tr("仅本机处理"), "muted"))
        row.addStretch(1)
        self.queue_tail = label(tr("0 个本地文件"), "muted")
        row.addWidget(self.queue_tail)
        layout.addWidget(foot)
        return widget

    def _properties_panel(self):
        widget = frame("panel")
        widget.setObjectName("configPanel")
        layout = vbox(widget, spacing=0)
        header = self._panel_head(layout, tr("配置与预览"), "settings")
        header.addStretch(1)
        self.apply_similar = button(tr("应用到同类"), "tonal", "applySimilar", self._apply_to_similar)
        self.apply_similar.setToolTip(tr("分析完成后，批量应用当前格式与编码参数。跳过已手动选轨、已恢复、已写出或配置相同的文件。"))
        header.addWidget(self.apply_similar)
        self.config_badge = label(value="badge")
        header.addWidget(self.config_badge, alignment=Qt.AlignmentFlag.AlignVCenter)
        content = QWidget()
        self.inspector = vbox(content, spacing=0)
        self.config_scroll = scroll(content)
        self.config_scroll.setObjectName("configScroll")
        layout.addWidget(self.config_scroll, 1)
        return widget

    def _dock(self):
        box = frame("dock")
        box.setMinimumHeight(68)
        row = hbox(box, (16, 10, 14, 10), 12)
        row.addWidget(self._icon_label("folder", "fileIcon", 40, "accent_ink", 21))
        destination = vbox(spacing=0)
        destination.addWidget(label(tr("输出位置"), "fileName"))
        self.output = ElidedLabel(value="muted")
        self.output.setMinimumWidth(125)
        self.output.setMaximumWidth(390)
        destination.addWidget(self.output)
        row.addLayout(destination)
        self.out_button = button(tr("更改"), "secondary", "selectOutput", self._pick_output)
        self.out_source = button(tr("原文件夹"), "tonal", "sourceFolder",
                                 lambda: self.controller.set_output(None, source_folder=True))
        self.out_source.setToolTip(tr("分别将成品写到各源文件所在的文件夹。默认保留原文件。"))
        self.out_reset = button(tr("默认"), "link", "resetOutput", lambda: self.controller.set_output(None))
        self.overwrite = QCheckBox(tr("覆盖原文件"))
        self.overwrite.setObjectName("overwriteSource")
        self._overwrite_scope = ()
        row.addWidget(self.out_source)
        row.addWidget(self.overwrite)
        row.addWidget(self.out_button)
        row.addWidget(self.out_reset)
        self.batch_note = ElidedLabel(tr("暂无可执行任务"), "muted")
        self.batch_note.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.batch_note.setObjectName("batchStatus")
        row.addWidget(self.batch_note, 1)
        self.start = button(tr("转换就绪文件"), "primary", "startBatch", self._start_batch)
        self.cancel = button(tr("取消批次"), "secondary", "cancelBatch", self.controller.cancel)
        self._attach_icon(self.start, "arrow", "on_primary", 15)
        self._attach_icon(self.cancel, "stop", "muted", 15)
        self.start.setProperty("large", True)
        self.cancel.setProperty("large", True)
        row.addWidget(self.start)
        row.addWidget(self.cancel)
        return box

    def _start_batch(self) -> None:
        self.controller.start(confirm_overwrite=self._confirm_overwrite if self.overwrite.isChecked() else None)

    def _apply_to_similar(self) -> None:
        source = self.controller.selected
        if source is None:
            return

        def confirm(targets: list[Item]) -> bool:
            dialog = QMessageBox(self)
            dialog.setWindowTitle(tr("批量应用设置"))
            dialog.setTextFormat(Qt.TextFormat.PlainText)
            dialog.setText(tr("将当前设置应用到另外 {count} 个同类文件？", count=len(targets)))
            mode = tr(dict(_MODES)[source.request["mode"]])
            target = source.request["target"].upper()
            dialog.setInformativeText(tr(
                "{mode} · {target}。将替换这些文件的格式和编码设置，并按各自的默认轨道重新预览。"
                "已手动选轨、已恢复或已写出的文件会跳过。", mode=mode, target=target))
            dialog.setDetailedText("\n".join(item.path for item in targets))
            accept = dialog.addButton(tr("应用并预览"), QMessageBox.ButtonRole.AcceptRole)
            cancel = dialog.addButton(tr("取消"), QMessageBox.ButtonRole.RejectRole)
            dialog.setDefaultButton(cancel)
            dialog.exec()
            confirmed = dialog.clickedButton() is accept
            dialog.deleteLater()
            return confirmed

        self.controller.apply_to_similar(source, confirm)

    def _confirm_overwrite(self, items: list[Item]) -> bool:
        dialog = QMessageBox(self)
        dialog.setIcon(QMessageBox.Icon.Warning)
        dialog.setWindowTitle(tr("确认覆盖原文件"))
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setText(tr("确认覆盖 {count} 个原文件？", count=len(items)))
        dialog.setInformativeText(tr("校验通过后，原文件将移至回收站。已有的其他同名文件不会被覆盖。\n"
                                  "如需找回原文件，请在清空回收站前还原。"))
        dialog.setDetailedText("\n".join(item.path for item in items))
        accept = dialog.addButton(tr("确认覆盖并转换"), QMessageBox.ButtonRole.DestructiveRole)
        cancel = dialog.addButton(tr("取消"), QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(cancel)
        dialog.setEscapeButton(cancel)
        dialog.exec()
        confirmed = dialog.clickedButton() is accept
        dialog.deleteLater()
        if not confirmed:
            self.overwrite.setChecked(False)
        return confirmed

    def _open_settings(self) -> None:
        if self._tools_dialog is None:
            self._tools_dialog = SettingsDialog(self.controller, self, motion=self.motion)
        self._tools_dialog.open()

    def _pick_files(self) -> None:
        if self.controller.active:
            return
        patterns = " ".join(f"*.{ext}" for ext in sorted(INPUT_EXTENSIONS))
        filters = tr("支持的文件 ({patterns});;所有文件 (*)", patterns=patterns)
        paths, _ = QFileDialog.getOpenFileNames(self, tr("选择本地音视频、图片或文档文件"), "", filters)
        self.controller.offer_paths(paths)

    def _pick_output(self) -> None:
        if self.controller.active:
            return
        picked = QFileDialog.getExistingDirectory(self, tr("选择转换输出目录"), self.controller.out_dir or "")
        if picked:
            self.controller.set_output(picked)

    def show_details(self, item: Item) -> None:
        if item.media:
            show_source_details(self, item.name, item.media, is_demo=item.is_demo)

    def show_notice(self, tone: str, text: str) -> None:
        self.toast_text.setText(text)
        _tone(self.toast, tone)
        self.toast.show()
        self._place_notice()
        self.toast.raise_()
        self._toast_timer.start(9000 if tone == "error" else 4500)

    def _place_notice(self) -> None:
        if not self.toast.isVisible():
            return
        root = self.centralWidget()
        width = min(350, root.width() - 44)
        height = max(42, self.toast.heightForWidth(width), self.toast.sizeHint().height())
        self.toast.setGeometry(root.width() - width - 22, root.height() - height - 82, width, height)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "toast"):
            self._place_notice()

    def dragEnterEvent(self, event) -> None:
        if any(url.isLocalFile() for url in event.mimeData().urls()):
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dropEvent(self, event) -> None:
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if paths:
            event.acceptProposedAction()
            self.controller.offer_paths(paths)
        else:
            super().dropEvent(event)

    def closeEvent(self, event) -> None:
        if not self.controller.active:
            event.accept()
            return
        question = tr("关闭工作台会取消正在运行的批次。已写出的文件会保留。")
        if self.controller.recovery.records:
            question += tr("未完成的视频任务可在下次打开时恢复。支持断点续转的任务将保留已完成的分段。")
        answer = QMessageBox.question(self, tr("正在转换"), question + tr("现在关闭？"),
                                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
        if answer == QMessageBox.StandardButton.Yes:
            self.controller.cancel()
            event.accept()
        else:
            event.ignore()

    def _go_to_page(self, page: int) -> None:
        start = page * _PAGE_SIZE
        if 0 <= start < len(self.controller.items):
            self.queue_scroll.verticalScrollBar().setValue(0)
            self.controller.select(next(islice(self.controller.items, start, None)))

    def _sync_queue(self, selected: Item | None) -> tuple[int, int, int]:
        items = self.controller.items
        # Compute all counters and the selected page together. Progress-only
        # signals never change item status and can use the same running list.
        self._running.clear()
        page = ready = probing = published = demos = 0
        done = cancelled = False
        for index, item in enumerate(items.values()):
            if item is selected:
                page = index // _PAGE_SIZE
            demos += item.is_demo
            published += len(item.published)
            status = item.status
            if status == "probing":
                probing += 1
            elif status == "ready":
                ready += item.ready
            elif status == "running":
                self._running.append(item)
            elif status == "done":
                done = True
            elif status == "cancelled":
                cancelled = True
        total = len(items)
        count = (total + _PAGE_SIZE - 1) // _PAGE_SIZE
        if self._page_key != (page, count):
            self._page_key = page, count
            self.pages.setVisible(count > 1)
            with QSignalBlocker(self.page):
                if self.page.count() != count:
                    self.page.clear()
                    self.page.addItems([f"{n + 1} / {count}" for n in range(count)])
                self.page.setCurrentIndex(page)
            self.prev_page.setEnabled(page > 0)
            self.next_page.setEnabled(page + 1 < count)
        start = page * _PAGE_SIZE
        visible = tuple(islice(items, start, start + _PAGE_SIZE))
        for key in self._cards.keys() - visible:
            card = self._cards.pop(key)
            self.queue_rows.removeWidget(card)
            card.hide()
            card.deleteLater()
        for row, key in enumerate(visible):
            card = self._cards.get(key)
            if card is None:
                card = self._cards[key] = QueueCard(self, items[key])
                self.queue_rows.insertWidget(row, card)
            card.update_item(start + row + 1, selected is card.item)
        self.count.setText(str(total))
        self.drop.setText(tr("继续添加文件") if total else tr("拖入文件或点击选择\n一次最多添加 {count} 个文件", count=MAX_FILES))
        self.queue_tail.setText(tr("已写出 {count} 个文件", count=published) if published else
                                tr("{count} 个本地文件", count=total - demos))
        self.clear.setVisible(done)
        self.clear.setEnabled(not self.controller.active)
        continuing = len(self.controller.cancelled_videos) if cancelled and not ready else 0
        return ready, continuing, total - probing

    def sync(self) -> None:
        c = self.controller
        pending = c.pending_videos
        pending_key = (pending[0].destination, tuple(r.path for r in pending)) if pending else None
        if self._pending_key != pending_key:
            self._pending_key = pending_key
            if pending:
                self.recovery_title.setText(tr("{count} 项视频未完成", count=len(pending)))
                self.recovery_files.set_full(tr("、").join(Path(r.path).name for r in pending),
                                             tooltip="\n".join(r.path.replace("<", "&lt;") for r in pending))
                self.recovery_output.set_full(tr("输出到 {destination}", destination=_output_label(*pending[0].destination)))
        self.recovery_panel.setVisible(bool(pending))
        if pending:
            self.restore.setEnabled(not c.tools_busy and c.tools is not None)
        selected = c.selected
        ready, continuing, analyzed = self._sync_queue(selected)
        for bt in (*self._import_buttons, self.drop, self.out_button, self.out_source, self.out_reset):
            bt.setEnabled(not c.active)
        output_key = c.destination, self.mode, self.accent
        if self._output_key != output_key:
            self._output_key = output_key
            output = _output_label(*c.destination)
            self.output.setFixedWidth(min(200, max(109, self.output.fontMetrics().horizontalAdvance(output) + 2)))
            default = not c.source_folder and c.out_dir is None
            self.output.set_full(output, tooltip=tr("源文件同级 / {folder}", folder="已转换") if default else None)
            self.out_reset.setVisible(not default)
            self.out_source.setVisible(not c.source_folder)
        self.overwrite.setVisible(c.source_folder and not c.active)
        candidates = c.start_items if c.source_folder and not c.active else ()
        eligible = bool(candidates) and all(i.replaceable for i in candidates)
        scope = tuple((i.id, i.revision) for i in candidates) if eligible else ()
        if not scope or scope != self._overwrite_scope:
            self.overwrite.setChecked(False)
        self._overwrite_scope = scope
        self.overwrite.setEnabled(eligible)
        self.overwrite.setToolTip(tr("校验通过后，原文件将移至回收站，转换前需再次确认。") if eligible else
                                  tr("仅适用于每个文件输出一个完整成品的转换。提取、排除轨道、PDF 拆页和动图首帧导出不支持覆盖。"))
        tone = "info" if c.tools_busy or c.tools is None else "success" if c.tools["ok"] else "error"
        if self._tools_key != (tone, c.tools):
            self._tools_key = tone, c.tools
            self.engine.setText(tr({"info": "◌  检测引擎  ›", "success": "●  引擎就绪  ›", "error": "●  引擎未连接  ›"}[tone]))
            _tone(self.engine, tone)
            if tone == "success":
                self.engine.setToolTip(hardware_report(c.tools))
            else:
                self.engine.setToolTip(tr("正在试编码，检测硬件支持") if tone == "info" else tr("打开设置检查工具目录"))
        self.config_badge.setVisible(bool(selected and selected.media))
        self.apply_similar.setVisible(bool(selected and not selected.is_demo and len(c.items) > 1))
        self.apply_similar.setEnabled(bool(selected and c.has_similar_items(selected)))
        badge = ""
        if selected and selected.is_demo:
            badge = tr("示例 · 仅预览")
        elif selected and selected.kind not in ("image", "document"):
            badge = tr("{count} 条轨道", count=len(selected.streams))
        elif selected and selected.streams:
            badge = kind_label(selected.streams[0])
        self.config_badge.setText(badge)
        self.start.setText(tr("继续转换") if continuing else tr("转换就绪文件"))
        self.start.setVisible(not c.active)
        self.start.setEnabled(bool((ready or continuing) and c.tools and c.tools["ok"] and not c.tools_busy
                                   and not c.resuming))
        self.cancel.setVisible(c.active)
        self.cancel.setEnabled(bool(c.job_id and not c.cancelling))
        self.cancel.setText(tr("正在取消") if c.cancelling else tr("取消批次"))
        key = (selected.id, selected.revision, selected.status, id(selected.media), tuple(selected.published), c.active, c.tools_busy) if selected else (None,)
        inspector_changed = self._inspect_key != key
        if inspector_changed:
            self._inspect_key = key
            self._render_inspector(selected)
        if not c.active:
            if c.resuming:
                self.batch_note.set_full(tr("正在核验上次的任务…"))
            elif c.analyzing and len(c.items) > _PAGE_SIZE:
                self.batch_note.set_full(tr("已分析 {analyzed}/{total}", analyzed=analyzed, total=len(c.items)),
                                         tooltip=tr("当前仅转换 {count} 个已就绪文件", count=ready))
            else:
                self.batch_note.set_full(tr("{count} 项已通过预览", count=ready) if ready else
                                        tr("{count} 项视频待继续", count=continuing) if continuing else tr("暂无可执行任务"))
        self._sync_progress(inspector_changed=inspector_changed)

    def _sync_progress(self, *, inspector_changed: bool = False) -> None:
        c = self.controller
        if c.active:
            running = self._running
            note = tr("自动并发 · {count} 项处理中", count=len(running)) if running else tr("正在处理批次")
            if len(running) == 1:
                progress = running[0].progress or {}
                resume = progress.get("resume") or {}
                if resume.get("enabled") and resume.get("total") and (
                        resume.get("reused") or not progress.get("message")):
                    note = tr("已保存 {saved}/{total} 段", saved=resume['saved'], total=resume['total'])
                    if resume.get("reused"):
                        note += tr(" · 复用 {count} 段", count=resume['reused'])
                elif segments := running[0].request.get("video_segments"):
                    note = message(progress.get("message") or "") or tr("准备并行处理 {segments} 段", segments=segments)
                elif running[0].request.get("video_cpu_auto"):
                    choice = progress.get("cpu_choice")
                    if progress.get("message"):
                        note = message(progress["message"])
                    elif choice:
                        split = (choice.get("parts") or choice["segments"]) > 1
                        note = tr("分段编码") if split else tr("整片转换")
                        if (load := choice.get("load")) is not None:
                            note += f" · CPU {load:.0f}%"
                    else:
                        note = tr("正在分配 CPU 线程")
                elif pipeline := progress.get("gpu_pipeline"):
                    note = gpu_caption(pipeline)
                if speed := progress.get("speed"):
                    note += f" · {speed.removesuffix('x')}×"
            completed, total = c.batch_progress
            self.batch_note.set_full(tr("已处理 {completed}/{total} · 并发 {running}", completed=completed,
                                        total=total, running=len(running)) if total > 1 else note, tooltip=note)
        selected = c.selected
        # VideoControls.sync has already refreshed estimates on an inspector
        # rebuild. Other queue entries waiting to start have no live metrics.
        if (not inspector_changed and c.active and selected and selected.status in ("running", "done")
                and self._video_controls is not None):
            self._video_controls.update_estimate()
        self._render_progress(selected)

    def _render_inspector(self, item: Item | None) -> None:
        child = self.config_scroll.widget()
        same_item = item is not None and self._inspector_item == item.id
        bar = self.config_scroll.verticalScrollBar()
        old_scroll = bar.value() if same_item else 0
        active = QApplication.focusWidget()
        focused = active.objectName() if active and same_item and child.isAncestorOf(active) else ""
        if not focused and same_item and self._focus_restore and active is self._focus_restore[1]:
            focused = self._focus_restore[0]
        self._focus_restore = None
        shell = (item.id, item.kind, item.name, item.path, bool(item.media), self.mode,
                 (item.media or {}).get("duration"), len(item.streams)) if item else None
        rebuild = not same_item or shell != self._inspector_shell
        # Keep the active selectors alive while FFmpeg validates a request. Only the
        # preview and controls whose actual choice list changed need replacement.
        if focused and (rebuild or not focused.startswith(("mode-", "target-", "video", "audio", "encodeAudio"))):
            self.config_scroll.setFocus(Qt.FocusReason.OtherFocusReason)
        self._inspector_shell = shell
        self._inspector_item = item.id if item else None
        locked = self.controller.active or self.controller.tools_busy
        if rebuild:
            self.motion.stop()
            _clear(self.inspector)
            self._mode_rail = self._mode_note = self._target_rail = self._codec_rail = None
            self._transcode_shape = self._audio_check = self._video_controls = None
            self._table = None
        self._progress = self._progress_note = None
        if item is None:
            pane = QWidget()
            centre = vbox(pane, (18, 18, 18, 18), 8)
            centre.addStretch(1)
            art = label()
            art.setPixmap(media_illustration(self.colors, self.accent))
            centre.addWidget(art, alignment=Qt.AlignmentFlag.AlignHCenter)
            centre.addWidget(label(tr("添加文件，预览转换方案"), "emptyTitle"), alignment=Qt.AlignmentFlag.AlignHCenter)
            centre.addWidget(label(tr("从左侧队列选择文件，设置目标格式并检查输出。"), "subtitle"), alignment=Qt.AlignmentFlag.AlignHCenter)
            centre.addSpacing(16)
            guide = hbox(spacing=12)
            guide.addStretch(1)
            for symbol, tone, title, subtitle in (
                ("arrows", "accent_ink", tr("换封装"), tr("只换容器，保留编码")),
                ("audio", "copy", tr("原样提取"), tr("逐条复制所选音轨")),
                ("convert", "warn", tr("明确转码"), tr("指定格式与编码")),
            ):
                tile = frame("source")
                tile.setFixedWidth(188)
                tile_box = hbox(tile, (12, 14, 12, 14), 10)
                mark = label(value="guideIcon")
                mark.setFixedSize(36, 36)
                mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
                mark.setProperty("tone", tone)
                mark.setPixmap(glyph(symbol, self.colors[tone], 20))
                tile_box.addWidget(mark)
                captions = vbox(spacing=2)
                captions.addWidget(label(title, "fileName"))
                captions.addWidget(label(subtitle, "muted"))
                tile_box.addLayout(captions, 1)
                guide.addWidget(tile)
            guide.addStretch(1)
            centre.addLayout(guide)
            centre.addStretch(1)
            self.inspector.addWidget(pane, 1)
            return

        if rebuild:
            source = frame("source")
            source.setMinimumHeight(58)
            source_row = hbox(source, (13, 7, 13, 7))
            mark = label()
            mark.setPixmap(glyph(_source_icon(item), self.colors["accent_ink"], 22))
            source_row.addWidget(mark)
            name = vbox(spacing=1)
            file_name = ElidedLabel(item.name, "fileName")
            file_name.setToolTip(item.path.replace("<", "&lt;"))
            name.addWidget(file_name)
            meta = item.ext.upper()
            if item.media and item.kind not in ("image", "document"):
                meta += f" · {timecode(item.media['duration'])} · " + tr("{count} 条轨道", count=len(item.streams))
            name.addWidget(label(meta, "mono"))
            source_row.addLayout(name, 1)
            if item.media:
                details = button(tr("源文件详情"), "secondary", "sourceDetails", lambda: self.show_details(item))
                details.setIcon(icon("info", self.colors["accent_ink"], 16))
                source_row.addWidget(details, alignment=Qt.AlignmentFlag.AlignVCenter)
            source_box = hbox(margins=(16, 0, 16, 0))
            source_box.addWidget(source)
            self.inspector.addLayout(source_box)
            self._build_controls(item, locked)
            self._preview = frame("preview")
            self._preview.setObjectName("planPreview")
            preview_box = vbox(self._preview, (18, 10, 18, 12), 8)
            preview_box.setAlignment(Qt.AlignmentFlag.AlignTop)
            self._plan_header = vbox(spacing=7)
            self._plan_outputs = vbox(spacing=7)
            preview_box.addLayout(self._plan_header)
            preview_box.addLayout(self._plan_outputs)
            self.inspector.addWidget(self._preview)
            self._tail_slot = vbox(spacing=0)
            self.inspector.addLayout(self._tail_slot)
            self.inspector.addStretch(1)
        self._sync_controls(item, locked)
        # Retain space, never the previous plan's text or actions. Otherwise a
        # short-lived pending preview can shrink the scrollbar and lose the
        # reader's position before the replacement plan arrives.
        pending_floor = 0
        if not rebuild and item.status == "probing" and item.media:
            pending_floor = max(self._preview.minimumHeight(), self._preview.sizeHint().height())
        self._preview.setMinimumHeight(pending_floor)
        self._render_preview(item, locked)
        _clear(self._tail_slot)
        if item.status in ("running", "done") or item.progress:
            panel = frame("source")
            progress = vbox(panel, (13, 9, 13, 9))
            self._progress_note = label(value="fileName")
            self._progress = QProgressBar()
            self._progress.setObjectName("conversionProgress")
            self._progress.setTextVisible(False)
            self._progress.setFixedHeight(8)
            progress.addWidget(self._progress_note)
            progress.addWidget(self._progress)
            self._tail_slot.addWidget(panel)
        if item.published:
            published_panel = QWidget()
            published_layout = vbox(published_panel, (13, 10, 13, 10))
            published_layout.addWidget(label(tr("已写出文件"), "sectionTitle"))
            if item.source_notice:
                published_layout.addWidget(label(message(item.source_notice), "muted", True))
            for path in item.published:
                row = hbox()
                row.addWidget(ElidedLabel(path if item.source_notice else Path(path).name), 1)
                row.addWidget(button(tr("定位文件"), "link", callback=lambda _, target=path: self.controller.locate(target)))
                published_layout.addLayout(row)
            self._tail_slot.addWidget(published_panel)
        self.inspector.activate()
        bar.setValue(old_scroll)
        if focused:
            token = self._focus_restore = (focused, QApplication.focusWidget())
            key = self._inspect_key

            def restore_focus() -> None:
                if self._inspect_key != key or self._focus_restore is not token:
                    return
                self._focus_restore = None
                if QApplication.focusWidget() is token[1]:
                    candidate = child.findChild(QWidget, focused)
                    if candidate is not None and candidate.isEnabled() and candidate.isVisible():
                        candidate.setFocus(Qt.FocusReason.OtherFocusReason)

            # Widgets constructed by the layout become focusable after its posted Show event.
            QTimer.singleShot(0, child, restore_focus)

    def _build_controls(self, item: Item, locked: bool) -> None:
        area = QWidget()
        box = vbox(area, (18, 12, 18, 12), 7)
        request = item.request
        if item.kind not in ("image", "document"):
            box.addWidget(label(tr("操作模式"), "fileName"))
            rail = self._mode_rail = ModeRail(self.motion, self.colors)
            rail.setObjectName("operationModeRail")
            for key, text in _MODES:
                rail.add_choice(key, tr(text), "mode-" + key, "segment", lambda _, k=key: self._change_mode(item, k))
            rail.finish_setup(request["mode"], locked)
            box.addWidget(rail)
            self._mode_note = label("", "muted", True)
            box.addWidget(self._mode_note)
        self._target_heading = label("", "fileName")
        box.addWidget(self._target_heading)
        self._target_slot = vbox(spacing=0)
        box.addLayout(self._target_slot)
        self._alpha_note = label(tr("源图片含透明通道，输出时将以白色背景铺底。"), "muted", True)
        box.addWidget(self._alpha_note)
        self._transcode_slot = vbox(spacing=7)
        box.addLayout(self._transcode_slot)
        self.inspector.addWidget(area)

    def _sync_controls(self, item: Item, locked: bool) -> None:
        request = item.request
        mode, target = request["mode"], request["target"]
        if self._mode_rail is not None:
            self._mode_rail.setEnabled(not locked)
            self._mode_rail.sync_selection(mode, locked=locked)
            hint = tr(_NOTES[mode])
            if mode == "transcode" and audio_only(request):
                hint = tr("每条所选音轨单独输出。采样率可选常用的 44.1 kHz，FLAC 和 WAV 还支持 44 kHz。")
            elif mode == "extract" and item.music:
                hint = tr("原样提取会保留原始音频。需要调整采样率、码率或声道时，请选择「明确转码」。")
            self._mode_note.setText(hint)
        video_container = target in VIDEO_CODEC_OPTIONS and item.kind not in ("image", "document")
        self._target_heading.setText(tr("图片输出格式") if item.kind == "image" else tr("文档／表格输出格式") if item.kind == "document" else
                                     tr("封装格式") if video_container else tr("目标格式"))
        targets = tuple(item.targets)
        if self._target_rail is None or self._target_rail.keys != targets:
            _clear(self._target_slot)
            rail = self._target_rail = ChipRail(self.motion, self.colors)
            rail.setObjectName("targetFormatRail")
            for key in targets:
                rail.add_choice(key, tr("自动匹配") if key == "auto" else key.upper(), "target-" + key, "chip",
                                lambda _, k=key: self._change_target(item, k))
            rail.finish_setup(target, locked)
            self._target_slot.addWidget(rail)
        self._target_rail.setEnabled(not locked)
        self._target_rail.sync_selection(target, locked=locked)
        self._alpha_note.setVisible(bool(item.kind == "image" and item.streams and
            "alpha" in item.streams[0].get("dispositions", []) and target in ("jpg", "bmp", "pdf")))
        video_job = video_container and mode == "transcode"
        video = video_job and (not item.media or not item.music)
        audio = video_job and (not item.media or any(s["kind"] == "audio" for s in item.streams))
        tune = audio or audio_enabled(request)
        if self._transcode_shape != (audio, video, tune):
            self._transcode_shape = (audio, video, tune)
            _clear(self._transcode_slot)
            self._codec_rail = self._audio_check = self._acceleration = self._audio_controls = self._video_controls = None
            if video:
                heading = hbox(spacing=6)
                heading.addWidget(label(tr("视频编码"), "fileName"))
                self._codec_default_note = label("", "muted")
                heading.addWidget(self._codec_default_note)
                heading.addStretch(1)
                self._transcode_slot.addLayout(heading)
                rail = self._codec_rail = ChipRail(self.motion, self.colors)
                rail.setObjectName("videoCodecRail")
                for key, caption in VIDEO_CODEC_LABELS.items():
                    rail.add_choice(key, caption, "videoCodec-" + key, "chip", lambda _, k=key: self._change_video_codec(item, k))
                rail.finish_setup(request["video_codec"] or VIDEO_DEFAULT_CODEC[target], locked)
                self._transcode_slot.addWidget(rail)
                self._codec_hint = label("", "muted", True)
                self._transcode_slot.addWidget(self._codec_hint)
                self._acceleration = VideoAcceleration(lambda key: self._change_acceleration(item, key))
                self._transcode_slot.addWidget(self._acceleration)
                self._video_controls = VideoControls(item, lambda changes: self._change_video(item, changes))
                self._transcode_slot.addWidget(self._video_controls)
            if audio:
                check = self._audio_check = QCheckBox(tr("重新编码音频（默认保留原音轨）"))
                check.setObjectName("encodeAudio")
                check.toggled.connect(lambda flag: self._change_audio(item, {"encode_audio": flag}))
                self._transcode_slot.addWidget(check)
            if tune:
                self._audio_controls = AudioControls(lambda changes: self._change_audio(item, changes))
                self._transcode_slot.addWidget(self._audio_controls)
        if self._audio_controls is not None:
            self._audio_controls.setVisible(audio_enabled(request))
            if audio_enabled(request):
                self._audio_controls.sync(request, locked)
        if self._audio_check is not None:
            with QSignalBlocker(self._audio_check):
                self._audio_check.setChecked(request["encode_audio"])
            self._audio_check.setEnabled(not locked)
        if self._codec_rail is None:
            return
        default = VIDEO_DEFAULT_CODEC[target]
        self._codec_default_note.setText(tr("{target} 默认：{codec}", target=target.upper(), codec=codec_label(default)))
        choices = VIDEO_CODEC_OPTIONS[target]
        tools = self.controller.tools or {}
        caps = video_capabilities(tools)
        backend = request.get("video_acceleration")
        active_codec = request["video_codec"] or default
        self._acceleration.sync(item, active_codec, caps, locked)
        self._video_controls.sync(locked, caps.hardware_encoders)
        missing = []
        for key, caption in VIDEO_CODEC_LABELS.items():
            encoder = resolve_video_encoder(key, backend, caps)
            reason = (tr("{target} 不提供 {codec} 转码预设", target=target.upper(), codec=caption) if key not in choices else
                      tr("尚未检测到 FFmpeg 编码能力") if not tools.get("ok") else
                      tr("当前加速方式不支持 {codec}", codec=caption) if not encoder and backend not in (None, "auto", "cpu") else
                      tr("当前 FFmpeg 缺少 {encoder}", encoder=VIDEO_ENCODERS[key]) if not encoder else "")
            if reason and key in choices:
                missing.append(caption)
            btn = self._codec_rail.button_for(key)
            btn.setEnabled(not locked and not reason)
            description = reason or (tr("自动为每条视频轨道选择可用编码器") if backend == "auto" else
                                     tr("使用 {encoder} 重新编码视频", encoder=encoder))
            btn.setToolTip(description)
            btn.setAccessibleDescription(description)
        self._codec_rail.sync_selection(active_codec, locked=locked)
        hint = ""
        if missing and tools.get("ok"):
            hint = tr("当前加速方式不可用的编码：{codecs}。可尝试其他加速方式。", codecs=tr("、").join(missing))
        elif len(choices) < len(VIDEO_CODEC_LABELS):
            hint = tr("{target} 可选：{codecs}。", target=target.upper(), codecs=tr("、").join(map(codec_label, choices)))
        self._codec_hint.setText(hint)
        self._codec_hint.setVisible(bool(hint))

    def _change_audio(self, item: Item, changes: dict) -> None:
        requested = {**item.request, **changes}
        valid = compatible_audio(requested)
        if valid != item.request:
            self.controller.change(item, valid)
            if audio_enabled(requested) and valid != requested:
                self.show_notice("info", tr("原码率与新参数不兼容，已恢复默认码率，请核对。"))

    def _change_video(self, item: Item, changes: dict) -> None:
        request = {**item.request, **changes}
        for key in changes:
            if request[key] is None:
                del request[key]
        self.controller.change(item, request)

    def _change_acceleration(self, item: Item, backend: str) -> None:
        self._change_video(item, {"video_acceleration": backend,
                                  "video_cpu_auto": True if backend == "cpu" else None,
                                  "video_threads": None, "video_segments": None})

    def _change_video_codec(self, item: Item, codec: str) -> None:
        target = item.request["target"]
        if (item.request["mode"] == "transcode" and codec in VIDEO_CODEC_OPTIONS.get(target, ())
                and codec != (item.request["video_codec"] or VIDEO_DEFAULT_CODEC[target])):
            self.controller.change(item, {**item.request, "video_codec": codec})

    def _change_mode(self, item: Item, mode: str) -> None:
        if mode != item.request["mode"]:
            self.controller.change(item, request_for(mode, "flac" if mode == "transcode" and item.music else None))

    def _change_target(self, item: Item, target: str) -> None:
        if target == item.request["target"]:
            return
        new = {**item.request, "target": target}
        if audio_only(new) != audio_only(item.request):
            new["indices"] = None
        if audio_only(new) or target in ANIM_TARGETS:
            new["encode_audio"] = False
        if new["mode"] != "transcode" or target not in VIDEO_CODEC_OPTIONS:
            new["video_acceleration"] = None
            for key in VIDEO_REQUEST_FIELDS:
                new.pop(key, None)
        elif new.get("video_acceleration") is None:
            new.update(video_acceleration="auto", video_rate_mode="smart")
        compatible = compatible_audio(new)
        reset_audio = any(compatible.get(key) != new.get(key) for key in AUDIO_KEYS)
        new = compatible
        previous = new["video_codec"]
        if previous not in VIDEO_CODEC_OPTIONS.get(target, ()):
            new["video_codec"] = None
        self.controller.change(item, new)
        if reset_audio:
            self.show_notice("info", tr("已重置不适用于新格式的音频参数，请核对。"))
        if previous is not None and new["video_codec"] is None and target in VIDEO_DEFAULT_CODEC:
            self.show_notice("info", tr("{target} 不提供 {previous} 预设；已选默认 {default}，请核对新预览。",
                                        target=target.upper(), previous=codec_label(previous),
                                        default=codec_label(VIDEO_DEFAULT_CODEC[target])))

    def _toggle_track(self, item: Item, index: int, flag: bool) -> None:
        chosen = set(item.indices)
        if flag:
            chosen.add(index)
        else:
            chosen.discard(index)
        self.controller.change(item, {**item.request, "indices": [s["index"] for s in item.streams if s["index"] in chosen]})

    def _render_preview(self, item: Item, locked: bool) -> None:
        box = self._plan_header
        _clear(box)
        _clear(self._plan_outputs)
        if item.review:
            reason = (tr("源文件或转换方案已变化。请核对设置后重新预览。") if item.review == "changed" else
                      tr("可能已有部分文件写出。请先检查输出位置，再决定是否重新转换。") if item.review == "partial" else
                      tr("这项任务需要单独核对，未自动继续。"))
            box.addWidget(label(reason, "body", True))
            check = button(tr("核对后重新预览"), "secondary", "reviewTask",
                           lambda: self.controller.change(item, item.request.copy()))
            check.setEnabled(not locked)
            box.addWidget(check, alignment=Qt.AlignmentFlag.AlignLeft)
        elif item.status == "done" and not item.media:
            box.addWidget(label(tr("这项任务已在上次运行时完成，不会重复转换。"), "body", True))
        if item.error:
            error = item.error
            summary = _flat_tag(error.get("code", tr("转换提示")) + " · " +
                                message(error.get("message", tr("无法完成操作。"))), "error")
            summary.setWordWrap(True)
            box.addWidget(summary)
            if hint := failure_hint(error):
                advice = label(hint, "body", True)
                advice.setObjectName("failureHint")
                advice.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                box.addWidget(advice)
            if detail := error.get("detail"):
                if error.get("code") == "PLAN_BLOCKED":
                    detail = "; ".join(message(part) for part in detail.split("; "))
                else:
                    detail = message(detail)
                diagnosis = label(detail, "muted", True)
                diagnosis.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                box.addWidget(diagnosis)
        if item.status == "probing" and not item.media:
            box.addWidget(label(tr("◌  正在分析源文件与转换兼容性…"), "muted"))
        if not item.media:
            if item.status in ("error", "cancelled"):
                retry = button(tr("重新预览计划"), "secondary", "retryPlan", lambda: self.controller.change(item, item.request.copy()))
                retry.setEnabled(not locked)
                box.addWidget(retry, alignment=Qt.AlignmentFlag.AlignLeft)
            return

        plan = item.plan or {}
        title = hbox()
        title.addWidget(label(tr("逐轨预览") if item.kind not in ("image", "document") else tr("转换预览"), "sectionTitle"))
        if item.status == "probing":
            title.addWidget(label(tr("正在更新…"), "muted"))
        title.addStretch(1)
        if plan.get("ready"):
            title.addWidget(label(tr("预览指纹 {fingerprint}", fingerprint=plan['plan_id'][:12]), "muted"))
        if item.request["indices"] is not None:
            reset = button(tr("恢复默认选择 ›"), "link", "resetTracks",
                           lambda: self.controller.change(item, {**item.request, "indices": None}))
            reset.setEnabled(not locked)
            title.addWidget(reset)
        box.addLayout(title)
        issues = plan.get("issues", [])
        for issue in issues:
            prefix = tr("轨道 #{index} · ", index=issue['index']) if issue["index"] is not None else ""
            alert = _flat_tag(prefix + message(issue["message"]), "error")
            alert.setWordWrap(True)
            box.addWidget(alert)
        issue_map = {i["index"]: i for i in issues if i["index"] is not None}
        fixes = hbox(spacing=5)
        if issue_map:
            indices = set(item.indices)
            excludable = {s["index"] for s in item.streams if s["index"] in issue_map
                          and not (item.request["mode"] == "transcode" and not audio_only(item.request)
                                   and s["kind"] == "video" and not s.get("attached_pic"))}
            if excludable & indices and indices - excludable:
                fix = button(tr("明确排除 {count} 条不兼容轨道", count=len(indices & excludable)), "secondary", "excludeBlocked",
                             lambda: self.controller.change(item, {**item.request, "indices": [i for i in item.indices if i not in excludable]}))
                fix.setEnabled(not locked)
                fixes.addWidget(fix)
        if any(issue["code"] == "TRANSCODE_REQUIRED" for issue in issues):
            for text, req in ((tr("改为自动原样提取"), request_for("extract")),
                              (tr("明确切换到转码"), request_for("transcode", item.request["target"]))):
                fix = button(text, "secondary", callback=lambda _, value=req: self.controller.change(item, value))
                fix.setEnabled(not locked)
                fixes.addWidget(fix)
        if item.request["mode"] == "transcode" and item.request["target"] == "webm" and not item.request["encode_audio"] and any(
            s["kind"] == "audio" and (issue_map.get(s["index"]) or {}).get("code") == "COPY_UNVERIFIED" for s in item.streams
        ):
            fix = button(tr("开启音轨重编码（Opus）"), "primary",
                         callback=lambda: self.controller.change(item, {**item.request, "encode_audio": True}))
            fix.setEnabled(not locked)
            fixes.addWidget(fix)
        if fixes.count():
            fixes.addStretch(1)
            box.addLayout(fixes)
        # Source metadata is serialized anew for each preview. Compare its value,
        # including stream order and absolute indices, before reusing the rows.
        if self._table is None or self._table.streams != item.streams:
            if self._table is not None:
                self._table.hide()
                self._table.setParent(None)
                self._table.deleteLater()
            self._table = TrackTable(item, self.colors, self._toggle_track)
            self._preview.layout().insertWidget(1, self._table)
        self._table.update_plan(item, issue_map, locked)
        box = self._plan_outputs
        if plan.get("ready"):
            outputs = plan["outputs"]
            for start in range(0, min(len(outputs), 24), 2):
                row = hbox(spacing=6)
                if start == 0:
                    row.addWidget(label(tr("将生成 {count} 个文件", count=len(outputs)), "muted"))
                for output in outputs[start:start + 2]:
                    tracks = output["tracks"]
                    actions = "/".join(sorted({t["action"].upper() for t in tracks}))
                    name = f"{output['name_suffix']}.{output['format']} · {output['muxer']} · {actions}"
                    row.addWidget(_flat_tag(name, "output"))
                row.addStretch(1)
                box.addLayout(row)
            if len(outputs) > 24:
                box.addWidget(label(tr("另有 {count} 个输出文件", count=len(outputs) - 24), "muted"))
        if item.status in ("error", "cancelled"):
            retry = button(tr("重新预览计划"), "secondary", "retryPlan", lambda: self.controller.change(item, item.request.copy()))
            retry.setEnabled(not locked)
            box.addWidget(retry, alignment=Qt.AlignmentFlag.AlignLeft)

    def _render_progress(self, item: Item | None) -> None:
        if item is None or self._progress is None:
            return
        done = item.status == "done"
        progress = item.progress or {}
        fraction = 1.0 if done else progress.get("fraction")
        if item.status == "running" and fraction is None:
            if self._progress.maximum() != 0:
                self._progress.setRange(0, 0)
        else:
            if self._progress.maximum() != 100:
                self._progress.setRange(0, 100)
            value = round(100 * min(1, max(0, fraction or 0)))
            if self._progress.value() != value:
                self._progress.setValue(value)
        total = len((item.plan or {}).get("outputs", [])) or 1
        output = (progress.get("output_index") or 0) + 1
        extra = f" · {output}/{total} · {timecode(progress.get('seconds'))} · {progress.get('speed') or '—'}" if progress else ""
        status = tr("写出完成") if done else tr("正在输出") if item.status == "running" else tr(STATUS[item.status])
        self._progress_note.setText(status + extra)
