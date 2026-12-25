"""Native settings for conversion resources, FFmpeg and the Explorer verb."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QDialog, QFileDialog, QLineEdit, QMessageBox,
                               QPlainTextEdit, QStackedWidget, QWidget)

from format_core.model import CoreError
from format_core.workbench import ExplorerPreference, _local_path
from .accents import DEFAULT_ACCENT
from .appearance import AppearanceEditor
from .controller import WorkbenchController
from .failures import failure_hint
from .encoding import Choice, hardware_report
from .i18n import LANGUAGES, SYSTEM, message, preference, resolve_language, save_preference, set_language, tr
from .resources import ResourceEditor
from .updates import AboutPage
from .widgets import button, frame, hbox, label, vbox


class SettingsDialog(QDialog):
    def __init__(self, controller: WorkbenchController, parent, *, motion=None) -> None:
        super().__init__(parent)
        self.c = controller
        self.motion = motion
        self.setObjectName("settingsDialog")
        self.resize(690, 650)
        self.setMinimumWidth(480)
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.menu_busy = False

        vbox(self)
        self._build_pages()
        self.c.changed.connect(self._sync_locked)
        self.c.tools_finished.connect(self._show_tools)

    def _build_pages(self) -> None:
        self.setWindowTitle(tr("设置 · EasyFormat"))
        self.content = QWidget()
        self.layout().addWidget(self.content)
        layout = vbox(self.content, (17, 15, 17, 15), 12)
        tabs = frame("segments")
        row = hbox(tabs, (4, 4, 4, 4), 4)
        self.pages = QStackedWidget()
        self.tabs = QButtonGroup(self.content)
        for index, (text, key) in enumerate(((tr("常规与引擎"), "generalTab"),
                                             (tr("转换与资源"), "resourcesTab"),
                                             (tr("外观"), "appearanceTab"),
                                             (tr("关于"), "aboutTab"))):
            tab = button(text, "segment", key)
            tab.setCheckable(True)
            self.tabs.addButton(tab, index)
            row.addWidget(tab, 1)
        self.tabs.button(0).setChecked(True)
        self.tabs.idClicked.connect(self.pages.setCurrentIndex)
        layout.addWidget(tabs)
        layout.addWidget(self.pages, 1)
        general = QWidget()
        self.pages.addWidget(general)
        settings = self.parentWidget().settings
        self.editor = ResourceEditor(self.c, settings)
        self.pages.addWidget(self.editor)
        self.appearance = AppearanceEditor(self.parentWidget())
        self.pages.addWidget(self.appearance)
        self.pages.addWidget(AboutPage(self.parentWidget().updates))
        panel = vbox(general, spacing=8)
        language_row = hbox(spacing=12)
        title = label(tr("界面语言"), "sectionTitle")
        self.language_choice = Choice("interfaceLanguage", title.text(), self._language_changed)
        title.setBuddy(self.language_choice)
        current = LANGUAGES[resolve_language(SYSTEM)]["name"]
        choices = [(tr("跟随系统（{name}）", name=current), SYSTEM)]
        choices.extend((info["name"], code) for code, info in LANGUAGES.items())
        self.language_choice.sync(choices, preference(settings))
        language_row.addWidget(title)
        language_row.addStretch(1)
        self.language_choice.setMinimumWidth(250)
        language_row.addWidget(self.language_choice)
        panel.addLayout(language_row)
        motion = self.motion
        if motion is not None:
            self.switch_motion = QCheckBox(tr("操作模式和格式切换动画"))
            self.switch_motion.setObjectName("switchMotionToggle")
            self.switch_motion.setChecked(motion.preference)
            self.switch_motion.setToolTip(tr("Windows 关闭动画效果时，工作台也会停用过渡动画。"))
            self.switch_motion.toggled.connect(motion.set_preference)
            panel.addWidget(self.switch_motion)
        panel.addWidget(label(tr("Windows 集成"), "sectionTitle"))
        self.menu = QCheckBox(tr("资源管理器右键菜单"))
        self.menu.setObjectName("explorerMenuToggle")
        self.menu.setEnabled(False)
        panel.addWidget(self.menu)
        self.menu_note = label(tr("在支持的文件上显示「用 EasyFormat 打开」。Windows 11 中可在「显示更多选项」里找到。"), "muted", True)
        panel.addWidget(self.menu_note)
        self.menu.toggled.connect(self._set_menu)
        self.menu_repair = button(tr("移除现有菜单"), "link", callback=lambda: self._set_menu(False))
        self.menu_repair.hide()
        panel.addWidget(self.menu_repair, alignment=Qt.AlignmentFlag.AlignLeft)
        self.menu_status = label("", "muted", True)
        panel.addWidget(self.menu_status)

        panel.addSpacing(4)
        panel.addWidget(label(tr("工具目录（留空则使用随附引擎、环境变量或 PATH）"), "sectionTitle", True))
        controls = hbox()
        self.directory = QLineEdit()
        self.directory.setObjectName("toolsDirectory")
        self.directory.setPlaceholderText(tr(r"例如 D:\ffmpeg\bin"))
        self.directory.setAccessibleName(tr("FFmpeg 工具目录"))
        controls.addWidget(self.directory, 1)
        self.browse = button(tr("浏览"), callback=self._browse)
        self.apply = button(tr("校验并应用"), "primary", "applyTools", self._approve)
        controls.addWidget(self.browse)
        controls.addWidget(self.apply)
        panel.addLayout(controls)
        panel.addWidget(label(tr("请只选择可信来源的 FFmpeg；应用自定义目录前需要确认。"), "muted", True))
        self.tool_note = label("", "muted", True)
        panel.addWidget(self.tool_note)
        self.report = QPlainTextEdit()
        self.report.setObjectName("toolCapabilities")
        self.report.setAccessibleName(tr("已探测工具与编解码能力"))
        self.report.setReadOnly(True)
        panel.addWidget(self.report, 1)
        footer = hbox()
        self.refresh = button(tr("重新探测能力"), callback=lambda: self.c.refresh_tools(True))
        footer.addWidget(self.refresh)
        diagnostics = button(tr("诊断记录"), "secondary", "showDiagnostics", self._open_diagnostics)
        footer.addWidget(diagnostics)
        self.pages.currentChanged.connect(lambda index: diagnostics.setVisible(index == 0))
        reset = button(tr("恢复资源默认值"), "secondary", "resetResources", self.editor.reset)
        reset.hide()
        footer.addWidget(reset)
        reset_color = button(tr("恢复默认色"), "secondary", "resetAccent",
                             lambda: self.parentWidget().set_accent(DEFAULT_ACCENT))
        reset_color.hide()
        footer.addWidget(reset_color)
        self.pages.currentChanged.connect(lambda index: reset_color.setVisible(index == 2))
        self.pages.currentChanged.connect(lambda index: self.refresh.setVisible(index == 0))
        self.pages.currentChanged.connect(lambda index: reset.setVisible(index == 1))
        footer.addStretch(1)
        footer.addWidget(button(tr("完成"), "primary", "settingsDone", self.accept))
        layout.addLayout(footer)

    def _open_diagnostics(self) -> None:
        from .diagnostics import show_diagnostics
        show_diagnostics(self)

    def _language_changed(self, value: str) -> None:
        window = self.parentWidget()
        if value == preference(window.settings):
            return
        saved = save_preference(window.settings, value)
        set_language(value)
        window.retranslate()
        self.retranslate()
        self.language_choice.setFocus()
        if not saved:
            self.c.message.emit("warn", tr("语言设置未能保存到本机，当前会话仍然有效。"))

    def retranslate(self) -> None:
        # Preserve edits to the tool path that have not yet been approved.
        directory = self.directory.text()
        page = self.pages.currentIndex()
        old = self.content
        self.layout().removeWidget(old)
        old.hide()
        old.setParent(None)
        old.deleteLater()
        self._build_pages()
        self.pages.setCurrentIndex(page)
        self.tabs.button(page).setChecked(True)
        if self.c.tools:
            self._show_tools(self.c.tools)
        self.directory.setText(directory)
        if not self.menu_busy:
            self._read_menu()
        self._sync_locked()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self.c.tools:
            self.directory.setText(self.c.tools.get("configured_dir") or "")
            self._show_tools(self.c.tools)
        if not self.menu_busy:
            self._read_menu()
        self._sync_locked()

    def _sync_locked(self) -> None:
        enabled = not (self.c.active or self.c.tools_busy)
        for widget in (self.directory, self.browse, self.apply, self.refresh):
            widget.setEnabled(enabled)
        if self.c.tools_busy:
            self.tool_note.setText(tr("正在检测引擎与编码能力…"))

    def _show_tools(self, status: dict) -> None:
        if not status.get("ok"):
            info = status.get("error") or {}
            summary = message(info.get("message") or "未找到 FFmpeg 和 ffprobe。")
            self.tool_note.setText("\n".join(filter(None, (summary, failure_hint(info)))))
            if not self.c.tools or not self.c.tools.get("ok"):
                self.report.setPlainText(message(info.get("detail") or ""))
            return
        self.tool_note.setText(tr("工具链就绪。"))
        self.directory.setText(status.get("configured_dir") or "")
        engines = status.get("engines") or {}
        addons = [tr("{name}：{path}", name=name, path=(engines.get(key) or {}).get("path") or tr("未安装"))
                  for name, key in (("LibreOffice", "libreoffice"), ("Pandoc", "pandoc"))]
        self.report.setPlainText("\n".join((tr("硬件视频编码 · 本机试编码结果"), hardware_report(status),
            tr("批量转换根据 CPU、内存和视频编码引擎负载自动调节并发。"), "",
            tr("{name}：{path}", name="FFmpeg", path=status["ffmpeg"]),
            tr("{name}：{path}", name="FFprobe", path=status["ffprobe"]), *addons,
            "", tr("封装器（{count}）", count=len(status["muxers"])), " · ".join(status["muxers"]),
            "", tr("FFmpeg 编译时包含的编码器（{count}）", count=len(status["encoders"])), " · ".join(status["encoders"]))))

    def _browse(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, tr("选择包含 ffmpeg.exe 与 ffprobe.exe 的目录"), self.directory.text())
        if chosen:
            self.directory.setText(chosen)

    def _approve(self) -> None:
        path = self.directory.text().strip()
        if not path:
            self.c.refresh_tools(apply=True)
            return
        try:
            approved: Path = _local_path(path, kind="directory")
        except CoreError as exc:
            self.tool_note.setText(message(str(exc)))
            return
        confirm = QMessageBox(self)
        confirm.setWindowTitle(tr("确认工具目录"))
        confirm.setIcon(QMessageBox.Icon.Warning)
        confirm.setTextFormat(Qt.TextFormat.PlainText)
        confirm.setText(tr("允许从以下目录运行 FFmpeg 和 ffprobe？\n\n{approved}\n\n只确认你信任的本地程序。", approved=approved))
        allow = confirm.addButton(tr("信任并应用"), QMessageBox.ButtonRole.AcceptRole)
        reject = confirm.addButton(tr("取消"), QMessageBox.ButtonRole.RejectRole)
        confirm.setDefaultButton(reject)
        confirm.exec()
        if confirm.clickedButton() is allow:
            self.c.refresh_tools(apply=True, approved=approved)

    def _read_menu(self) -> None:
        self.menu_busy = True
        self.menu.setEnabled(False)
        self.c.submit(self.c.service.get_explorer_menu, self._menu_done)

    def _set_menu(self, enabled: bool) -> None:
        if self.menu_busy:
            return
        self.menu_busy = True
        self.menu.setEnabled(False)
        self.menu_repair.setEnabled(False)
        self.c.submit(lambda: self.c.service.set_explorer_menu(ExplorerPreference(enabled=enabled)), self._menu_done)

    def _menu_done(self, status, exc) -> None:
        self.menu_busy = False
        if exc:
            self.menu_status.setText(self.c.brief(exc))
            self.menu.setEnabled(False)
            self.menu_repair.setEnabled(False)
            return
        with QSignalBlocker(self.menu):
            self.menu.setChecked(bool(status.get("enabled")))
        self.menu.setEnabled(bool(status.get("available")))
        self.menu_repair.setEnabled(bool(status.get("available")))
        self.menu_repair.setVisible(bool(status.get("needs_repair")))
        self.menu_status.setText(tr("检测到旧的或不完整的菜单设置，重新开启可修复。") if status.get("needs_repair") else
                                 tr("仅 Windows 桌面版可修改此选项。") if not status.get("available") else "")
