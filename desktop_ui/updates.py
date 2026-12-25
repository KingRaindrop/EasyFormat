"""Release information and opt-in anonymous checks of one GitHub endpoint."""
from __future__ import annotations

import json
from pathlib import Path
import re
import time

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import QCheckBox, QPlainTextEdit, QWidget

from .i18n import language, tr
from .widgets import button, hbox, label, vbox

_ROOT = Path(__file__).resolve().parent.parent
_INFO = json.loads(Path(__file__).with_name("release.json").read_text(encoding="utf-8"))
VERSION = _INFO["version"]
_REPO = _INFO["repository"]
if not re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_-]+", _REPO):
    raise ValueError("Invalid GitHub project")
_HOME = "https://github.com/" + _REPO
_API = "https://api.github.com/repos/" + _REPO + "/releases/latest"
_MAX = 256 * 1024
_ENABLED = "updates/automatic"
_LAST = "updates/lastAttempt"


def _version(text):
    if isinstance(text, str) and re.fullmatch(r"v?\d{1,5}\.\d{1,5}\.\d{1,5}", text, re.ASCII):
        version = tuple(map(int, text.removeprefix("v").split(".")))
        if max(version) <= 65535:
            return version
    raise ValueError("Unrecognized release tag")


def parse_release(payload: bytes) -> str:
    """Treat remote text as data. Never follow a URL or load an asset from it."""
    if len(payload) > _MAX:
        raise ValueError("Oversized reply")
    data = json.loads(payload.decode("utf-8"))
    if not isinstance(data, dict) or data.get("draft") is not False or data.get("prerelease") is not False:
        raise ValueError("Expected a stable release")
    version = _version(data.get("tag_name"))
    return ".".join(map(str, version)) if version > _version(VERSION) else ""


def due(settings, now):
    if settings.value(_ENABLED, False, type=bool) is not True:
        return False
    try:
        last = int(settings.value(_LAST, 0))
    except (TypeError, ValueError, OverflowError):
        last = 0
    return last <= 0 or last > now or now - last >= 86400


def notes():
    try:
        text = (_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    except OSError:
        return tr("本地更新日志暂不可用，请查看发布页。")
    lines, active = [], False
    for line in text.splitlines():
        if line.startswith("## "):
            lines.extend(["", line[3:]])
            active = False
        elif line.startswith("### "):
            active = (line == "### English") == (language() != "zh_CN")
        elif active and line:
            lines.append(line.replace("- ", "• ", 1))
    return "\n".join(lines).strip()


class ReleaseCheck(QObject):
    changed = Signal()
    available = Signal(str)

    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.state = "idle"
        self.latest = ""
        self.network = None
        self.reply = None
        self.periodic = QTimer(self, interval=3600000)
        self.periodic.timeout.connect(self.automatic)
        self.periodic.start()
        QTimer.singleShot(12000, self, self.automatic)

    def enable(self, enabled):
        self.settings.setValue(_ENABLED, enabled)
        self.settings.sync()
        if enabled:
            self.automatic()
        elif self.reply is not None and self._background:
            self.reply.abort()

    def automatic(self):
        if due(self.settings, int(time.time())):
            self.check(background=True)

    def check(self, *, background=False):
        if self.reply is not None:
            return
        if self.network is None:
            self.network = QNetworkAccessManager(self)
        req = QNetworkRequest(QUrl(_API))
        req.setRawHeader(b"User-Agent", b"EasyFormat")
        req.setRawHeader(b"Accept", b"application/vnd.github+json")
        req.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute,
                         QNetworkRequest.RedirectPolicy.ManualRedirectPolicy)
        for attr in (QNetworkRequest.Attribute.CookieLoadControlAttribute,
                     QNetworkRequest.Attribute.CookieSaveControlAttribute):
            req.setAttribute(attr, QNetworkRequest.LoadControl.Manual)
        req.setTransferTimeout(12000)
        self.settings.setValue(_LAST, int(time.time()))
        self._background = background
        self.state = "checking"
        self.changed.emit()
        self.reply = self.network.get(req)
        self.reply.setReadBufferSize(_MAX + 1)
        self.reply.readyRead.connect(self._bound)
        self.reply.finished.connect(self._finish)
        QTimer.singleShot(15000, self.reply, self.reply.abort)

    def _bound(self):
        if self.reply is not None and self.reply.bytesAvailable() > _MAX:
            self.reply.abort()

    def _finish(self):
        reply, self.reply = self.reply, None
        reply.deleteLater()
        status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        self.state = "error"
        if status == 404:
            self.state = "missing"
        elif status in (403, 429):
            self.state = "limit"
        elif reply.error() == QNetworkReply.NetworkError.OperationCanceledError and self._background and not (
                self.settings.value(_ENABLED, False, type=bool)):
            self.state = "idle"
        elif status == 200 and reply.error() == QNetworkReply.NetworkError.NoError:
            try:
                self.latest = parse_release(bytes(reply.read(_MAX + 1)))
            except (ValueError, RecursionError):
                pass
            else:
                self.state = "new" if self.latest else "current"
        self.changed.emit()
        if self._background and self.state == "new":
            self.available.emit(tr("发现 EasyFormat {version}。请到设置中的「关于」查看。", version=self.latest))

    def message(self):
        return {
            "idle": tr("可随时手动检查稳定版。"),
            "checking": tr("正在向 GitHub 查询最新稳定版…"),
            "new": tr("发现新版本 {version}，可在发布页查看和下载。", version=self.latest),
            "current": tr("已是最新稳定版。"),
            "missing": tr("未找到公开的稳定版，请查看发布页。"),
            "limit": tr("GitHub 暂时限制了请求，请稍后再试。"),
            "error": tr("暂时无法检查更新，请检查网络或稍后再试。"),
        }[self.state]


class AboutPage(QWidget):
    def __init__(self, checker):
        super().__init__()
        self.checker = checker
        layout = vbox(self, (4, 6, 4, 4), 11)
        header = hbox()
        header.addWidget(label("EasyFormat  " + VERSION, "sectionTitle"))
        header.addStretch()
        self.check = button(tr("检查更新"), "primary", "checkUpdates", lambda: checker.check())
        header.addWidget(self.check)
        header.addWidget(button(tr("发布页"), "secondary", "releasePage", lambda: self.open("/releases")))
        layout.addLayout(header)
        self.status = label("", "muted", True)
        self.status.setObjectName("updateStatus")
        layout.addWidget(self.status)
        self.auto = QCheckBox(tr("每天自动检查稳定版"))
        self.auto.setObjectName("automaticUpdates")
        self.auto.setChecked(checker.settings.value(_ENABLED, False, type=bool))
        self.auto.toggled.connect(checker.enable)
        layout.addWidget(self.auto)
        layout.addWidget(label(tr("只向 GitHub 查询版本，不发送文件、路径或诊断记录。更新由你手动安装。"), "muted", True))
        layout.addWidget(label(tr("更新日志"), "sectionTitle"))
        log = QPlainTextEdit()
        log.setObjectName("releaseNotes")
        log.setReadOnly(True)
        log.setAccessibleName(tr("更新日志"))
        log.setPlainText(notes())
        layout.addWidget(log, 1)
        layout.addWidget(label(tr("开源许可为 AGPL-3.0-only。界面使用 Qt 和 PySide6。第三方组件各自保留原许可。"), "muted", True))
        footer = hbox()
        footer.addWidget(button(tr("项目源码"), "secondary", "projectSource", lambda: self.open("")))
        footer.addWidget(button(tr("许可与声明"), "secondary", "openLicenses", self.licenses))
        footer.addStretch(1)
        footer.addWidget(button(tr("反馈问题"), "secondary", "reportIssue", lambda: self.open("/issues/new/choose")))
        layout.addLayout(footer)
        layout.addWidget(label(tr("反馈前请移除个人信息、文件路径、密钥和私人素材。"), "muted", True))
        checker.changed.connect(self.refresh)
        self.refresh()

    def refresh(self):
        self.status.setText(self.checker.message())
        self.check.setEnabled(self.checker.state != "checking")

    def open(self, suffix):
        if not QDesktopServices.openUrl(QUrl(_HOME + suffix)):
            self.status.setText(tr("无法打开浏览器。项目网址为 {url}", url=_HOME))

    def licenses(self):
        folder = _ROOT / "licenses"
        if not (folder.is_dir() and QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))):
            self.status.setText(tr("无法打开许可目录，请查看项目源码。"))
