"""Launch the EasyFormat Windows desktop application."""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from format_core.explorer_menu import ExplorerMenu, launch_command


def _explorer_menu(tools_dir: str | None) -> ExplorerMenu | None:
    if os.name != "nt":
        return None
    from desktop_ui.i18n import tr, variants
    from format_core.workbench import INPUT_EXTENSIONS

    executable = Path(sys.executable).resolve()
    script = None if getattr(sys, "frozen", False) else Path(__file__).resolve()
    if script is not None:
        windowed = executable.with_name("pythonw.exe")
        if windowed.is_file():
            executable = windowed
    try:
        command = launch_command(executable, script, Path(tools_dir).resolve() if tools_dir else None)
    except (OSError, ValueError):
        return None
    return ExplorerMenu(command, INPUT_EXTENSIONS, label=lambda: tr("用 EasyFormat 打开"),
                        known_labels=variants("用 EasyFormat 打开"))


def _run_desktop_window(tools_dir: str | None, desktop, initial_file: str | None) -> int:
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtWidgets import QApplication
    from desktop_ui.window import WorkbenchWindow

    app = QApplication.instance()
    window = WorkbenchWindow(tools_dir=tools_dir, explorer_menu=_explorer_menu(tools_dir))

    def receive_launch(path: str | None) -> None:
        if window.isMinimized():
            window.setWindowState(window.windowState() & ~Qt.WindowState.WindowMinimized)
        window.show()
        window.raise_()
        window.activateWindow()
        if path is not None:
            window.controller.offer_paths([path])

    desktop.requested.connect(receive_launch)
    app.aboutToQuit.connect(desktop.stop_accepting)
    exit_code = None
    try:
        window.show()
        if initial_file is not None:
            QTimer.singleShot(0, lambda: receive_launch(initial_file))
        exit_code = app.exec()
        return exit_code
    finally:
        desktop.stop_accepting()
        desktop.requested.disconnect(receive_launch)
        app.aboutToQuit.disconnect(desktop.stop_accepting)
        window.controller.shutdown(clean=exit_code == 0)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="启动 EasyFormat 原生桌面工作台")
    parser.add_argument("--tools-dir", default=None, help="指定包含 ffmpeg.exe 与 ffprobe.exe 的目录")
    parser.add_argument("--open", metavar="FILE", help="将一个本地文件加入桌面转换队列")
    args = parser.parse_args(argv)

    from desktop_ui.diagnostics import Diagnostics
    reporter = Diagnostics()
    try:
        from PySide6.QtCore import QSettings, QStandardPaths
        data_dir = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.GenericDataLocation)
        if data_dir:
            reporter.arm(Path(data_dir) / "EasyFormat")

        from PySide6.QtWidgets import QApplication
        qt_app = QApplication([sys.argv[0]])
        from desktop_ui.updates import VERSION
        qt_app.setApplicationName("EasyFormat")
        qt_app.setApplicationVersion(VERSION)
        qt_app.setOrganizationName("EasyFormat")

        from desktop_ui.i18n import preference, set_language
        from desktop_ui.widgets import application_icon
        from format_core.desktop_instance import DesktopInstance
        set_language(preference(QSettings("EasyFormat", "EasyFormat")))
        qt_app.setWindowIcon(application_icon())
        if not data_dir:
            raise OSError("找不到当前用户的应用数据目录。")

        desktop = DesktopInstance(Path(data_dir) / "EasyFormat" / "ipc")
        try:
            initial_file = str(Path(args.open).absolute()) if args.open is not None else None
            if not desktop.acquire_or_forward(initial_file):
                return 0
            reporter.watch()
            from desktop_ui.recovery import track_resume_data
            track_resume_data(Path(data_dir) / "EasyFormat")
            return _run_desktop_window(args.tools_dir, desktop, initial_file)
        finally:
            desktop.close()
    except Exception as exc:
        reporter.fatal(exc)
        return 1
    finally:
        reporter.close()


if __name__ == "__main__":
    if os.name == "nt" and getattr(sys, "frozen", False):
        from desktop_ui.maintenance import run_packaged
        raise SystemExit(run_packaged(main))
    raise SystemExit(main())
