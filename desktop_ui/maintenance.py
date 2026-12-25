"""Coordinate the Windows installer with the packaged desktop process."""
from __future__ import annotations

import ctypes
import os
import sys
from contextlib import contextmanager
from pathlib import Path

_PREFIX = "Local\\EasyFormat.Desktop.Windows.x64."


@contextmanager
def _mutex(name: str, *, create: bool):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    if create:
        fn = kernel.CreateMutexW
        fn.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    else:
        fn = kernel.OpenMutexW
        fn.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_wchar_p]
    fn.restype = ctypes.c_void_p
    handle = fn(None if create else 0x00100000, False, _PREFIX + name)
    try:
        yield bool(handle)
    finally:
        if handle:
            kernel.CloseHandle(ctypes.c_void_p(handle))


def run_packaged(main) -> int:
    # The uninstaller creates its mutex before invoking the verified desktop
    # executable. Never accept a cache path on the command line.
    cleanup = sys.argv[1:] == ["/clean-resume"]
    with _mutex("Running", create=not cleanup) as running:
        with _mutex("Uninstall", create=False) as uninstalling:
            if cleanup:
                if running or not uninstalling:
                    return 1
                from PySide6.QtCore import QStandardPaths
                from .diagnostics import cleanup_diagnostics
                from .recovery import cleanup_resume_data

                local = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.GenericDataLocation)
                if not local:
                    return 1
                roots = {Path(local), Path(os.environ["USERPROFILE"]) / "AppData" / "LocalLow"}
                results = [clean(root / "EasyFormat") for root in roots if root.is_dir()
                           for clean in (cleanup_resume_data, cleanup_diagnostics)]
                return 0 if all(results) else 1
            if uninstalling:
                return 1
            return main()
