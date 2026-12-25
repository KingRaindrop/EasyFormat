"""Single desktop instance per user session, with path-only local IPC."""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

from PySide6.QtCore import QLockFile, QObject, QTimer, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket

_MAX_PATH = 1024  # Matches the local planning API.
_MAX_FRAME = 8192
_ACCEPTED = b"\x01"
_REJECTED = b"\x00"


def _session_id() -> str:
    if os.name != "nt":
        return "local"
    import ctypes
    value = ctypes.c_ulong()
    return str(value.value) if ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(value)) else "local"


class DesktopInstance(QObject):
    requested = Signal(object)  # absolute path, or None to raise the window without importing

    def __init__(self, state_dir: Path) -> None:
        super().__init__()
        state_dir.mkdir(parents=True, exist_ok=True)
        identity = os.path.normcase(str(state_dir.resolve())) + ":" + _session_id()
        key = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]
        self._endpoint = f"EasyFormat.Desktop.{key}"
        self._lock = QLockFile(str(state_dir / f"desktop-{key}.lock"))
        self._lock.setStaleLockTime(0)  # Long-running sessions must not expire by age.
        self._server = QLocalServer(self)
        self._server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self._server.setMaxPendingConnections(16)
        self._server.newConnection.connect(self._accept)
        self._peers: set[QLocalSocket] = set()

    def acquire_or_forward(self, path: str | None, *, timeout: float = 15.0) -> bool:
        """Return True to run the app, False after acknowledgement by another instance."""
        if path is not None and (not path or len(path) > _MAX_PATH or "\0" in path or not Path(path).is_absolute()):
            raise ValueError("请选择路径有效的本地文件。")
        frame = json.dumps({"path": path}, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
        deadline = time.monotonic() + timeout
        while True:
            if self._lock.tryLock(0):
                # Only the current lock owner may clean up an abandoned endpoint.
                QLocalServer.removeServer(self._endpoint)
                if self._server.listen(self._endpoint):
                    return True
                self._lock.unlock()
                raise OSError("无法启动 EasyFormat 的本机窗口通信。")
            if self._lock.error() != QLockFile.LockError.LockFailedError:
                raise OSError("无法获取 EasyFormat 的单实例锁，请检查当前用户的数据目录权限。")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("现有 EasyFormat 窗口未响应。请稍后重试，不会再打开一个窗口。")
            client = QLocalSocket()
            try:
                client.connectToServer(self._endpoint)
                if client.state() != QLocalSocket.LocalSocketState.ConnectedState and not client.waitForConnected(max(1, min(250, int(remaining * 1000)))):
                    time.sleep(min(.05, remaining))
                    continue
                self._allow_foreground()
                if client.write(frame) != len(frame):
                    raise OSError("无法向现有 EasyFormat 窗口发送文件。")
                while client.bytesToWrite() > 0:
                    if not client.waitForBytesWritten(max(1, int((deadline - time.monotonic()) * 1000))):
                        raise OSError("无法向现有 EasyFormat 窗口发送文件。")
                if not client.bytesAvailable():
                    client.waitForReadyRead(max(1, int((deadline - time.monotonic()) * 1000)))
                if client.read(1) == _ACCEPTED:
                    return False
                # A connected peer might have accepted the request even if the reply was lost.
                # Don't reopen or blindly send it twice.
                raise OSError("未能确认现有 EasyFormat 窗口收到请求。请检查该窗口后重试。")
            finally:
                client.abort()

    def _allow_foreground(self) -> None:
        if os.name == "nt":
            import ctypes
            info = self._lock.getLockInfo()  # PySide returns (pid, hostname, appname).
            if info is not None:
                pid = info[0]
                if 0 < pid < 0xFFFFFFFF:
                    ctypes.windll.user32.AllowSetForegroundWindow(pid)

    def _accept(self) -> None:
        while self._server.hasPendingConnections():
            peer = self._server.nextPendingConnection()
            if len(self._peers) >= 16:
                peer.abort()
                peer.deleteLater()
                continue
            self._peers.add(peer)
            peer.setReadBufferSize(_MAX_FRAME + 1)
            peer.readyRead.connect(lambda p=peer: self._read(p))
            peer.disconnected.connect(lambda p=peer: self._release_peer(p))
            timer = QTimer(peer)
            timer.setSingleShot(True)
            timer.timeout.connect(peer.abort)
            timer.start(3000)
            self._read(peer)

    def _release_peer(self, peer: QLocalSocket) -> None:
        self._peers.discard(peer)
        peer.deleteLater()

    def _read(self, peer: QLocalSocket) -> None:
        if peer.property("answered"):
            return
        if not peer.canReadLine() and peer.bytesAvailable() <= _MAX_FRAME:
            return
        peer.setProperty("answered", True)
        try:
            raw = bytes(peer.readLine(_MAX_FRAME + 1))
            if not raw.endswith(b"\n") or len(raw) > _MAX_FRAME or peer.bytesAvailable():
                raise ValueError
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict) or set(data) != {"path"}:
                raise ValueError
            path = data["path"]
            if path is not None and (not isinstance(path, str) or not 0 < len(path) <= _MAX_PATH or "\0" in path or not Path(path).is_absolute()):
                raise ValueError
        except (ValueError, UnicodeError, RecursionError):
            peer.write(_REJECTED)
        else:
            peer.write(_ACCEPTED)
            QTimer.singleShot(0, lambda: self.requested.emit(path))
        peer.flush()
        peer.disconnectFromServer()

    def stop_accepting(self) -> None:
        self._server.close()
        for peer in tuple(self._peers):
            peer.abort()

    def close(self) -> None:
        self.stop_accepting()
        if self._lock.isLocked():
            self._lock.unlock()
