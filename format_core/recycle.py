"""One local file to the Windows Recycle Bin, with no permanent-delete fallback."""
from __future__ import annotations

import ctypes as ct
import os
import re
import stat
import sys
from pathlib import Path
from uuid import UUID

_P, _DWORD, _HR = ct.c_void_p, ct.c_uint32, ct.c_int32
_GUID = ct.c_ubyte * 16
_CLSID_OPERATION = _GUID.from_buffer_copy(UUID("3ad05575-8857-4850-9277-11b85bdb8e09").bytes_le)
_IID_OPERATION = _GUID.from_buffer_copy(UUID("947aab5f-0a5c-4c13-b4d6-4bf7836fc9f8").bytes_le)
_IID_ITEM = _GUID.from_buffer_copy(UUID("43826d1e-e718-42ee-bc55-a1e261c37bfe").bytes_le)
_IID_SINK = UUID("04b0f1a7-9490-44bc-96e1-4296a31252e2").bytes_le
_IID_UNKNOWN = UUID("00000000-0000-0000-c000-000000000046").bytes_le
_TSF_DELETE_RECYCLE_IF_POSSIBLE = 0x80
_FOFX_RECYCLEONDELETE = 0x00080000
_FOFX_EARLYFAILURE = 0x00100000
_FOF_NO_UI = 0x0614
_FOF_FILESONLY = 0x0080
_FOF_NORECURSION = 0x1000
_FOF_NO_CONNECTED_ELEMENTS = 0x2000
_FLAGS = (_FOFX_RECYCLEONDELETE | _FOFX_EARLYFAILURE | _FOF_NO_UI | _FOF_FILESONLY |
          _FOF_NORECURSION | _FOF_NO_CONNECTED_ELEMENTS)
_ABORT = -2147467260  # E_ABORT
_NO_INTERFACE = -2147467262  # E_NOINTERFACE


def _stamp(info: os.stat_result) -> tuple[int, ...]:
    # Link count may change when the caller takes its safety backup.
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _identity(path: Path) -> tuple[int, ...]:
    if (not path.is_absolute() or not re.fullmatch(r"[A-Za-z]:", path.drive) or
            any(p.endswith((".", " ")) or re.search(r'[<>:"|?*\x00-\x1f]', p) for p in path.parts[1:])
            or getattr(os.path, "isreserved", lambda _: False)(path)):
        raise ValueError("Expected an absolute local file")
    kernel = ct.WinDLL("kernel32", winmode=0x800)
    if kernel.GetDriveTypeW(ct.c_wchar_p(path.anchor)) != 3:  # DRIVE_FIXED
        raise ValueError("No local fixed drive")
    for entry in reversed((path, *path.parents)):
        info = entry.lstat()
        expected = stat.S_ISREG if entry == path else stat.S_ISDIR
        if not expected(info.st_mode) or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("Unexpected file type or reparse point")
    return _stamp(info)


def _call(obj, slot: int, types=(), *args) -> int:
    """Invoke a documented IUnknown/IShellItem/IFileOperation vtable slot."""
    address = ct.cast(obj, ct.POINTER(ct.POINTER(_P))).contents[slot]
    return ct.WINFUNCTYPE(_HR, _P, *types)(address)(obj, *args)


def _item_path(item, ole) -> str:
    text = _P()
    # IShellItem::GetDisplayName(SIGDN_FILESYSPATH)
    if _call(item, 5, (_DWORD, _P), 0x80058000, ct.byref(text)) < 0 or not text.value:
        raise ValueError("Shell item has no local path")
    try:
        return ct.wstring_at(text)
    finally:
        ole.CoTaskMemFree(text)


class _RecycleGuard:
    def __init__(self, path: Path, stamp: tuple[int, ...], ole):
        self.path, self.stamp, self.ole = path, stamp, ole
        self.allowed = self.recycled = False

    def pre(self, this, flags, item):
        try:
            if (not self.allowed and item and flags & _TSF_DELETE_RECYCLE_IF_POSSIBLE
                    and Path(_item_path(item, self.ole)) == self.path and _identity(self.path) == self.stamp):
                self.allowed = True
                return 0
        except BaseException:
            # No Python exception can cross a ctypes callback boundary.
            pass
        self.allowed = False
        return _ABORT

    def post(self, this, flags, item, hr_delete, newly_created):
        # Documented as NULL when the file was permanently deleted.
        self.recycled = self.allowed and hr_delete >= 0 and bool(newly_created)
        return 0 if self.recycled else _ABORT


class _ProgressSink:
    """IFileOperationProgressSink. Hold all callbacks until COM releases the operation."""

    def __init__(self, guard: _RecycleGuard):
        refs = 1

        def add_ref(this):
            nonlocal refs
            refs += 1
            return refs

        def release(this):
            nonlocal refs
            refs -= 1
            return refs

        def query(this, iid, output):
            if output:
                output[0] = None
                if iid and ct.string_at(iid, 16) in (_IID_UNKNOWN, _IID_SINK):
                    output[0] = this
                    add_ref(this)
                    return 0
            return _NO_INTERFACE

        def callback(func, *types):
            return ct.WINFUNCTYPE(_HR, _P, *types)(func)

        def ok(*args):
            return 0

        # Native order and signatures from shobjidl_core.h, including the
        # methods unused by a single DeleteItem request.
        d, p, h = _DWORD, _P, _HR
        self.methods = (
            callback(query, p, ct.POINTER(p)), callback(add_ref), callback(release),
            callback(ok), callback(ok, h),                                     # Start / Finish
            callback(ok, d, p, p), callback(ok, d, p, p, h, p),                 # Rename
            callback(ok, d, p, p, p), callback(ok, d, p, p, p, h, p),           # Move
            callback(ok, d, p, p, p), callback(ok, d, p, p, p, h, p),           # Copy
            callback(guard.pre, d, p), callback(guard.post, d, p, h, p),       # Delete
            callback(ok, d, p, p), callback(ok, d, p, p, p, d, h, p),           # New
            callback(ok, d, d), callback(ok), callback(ok), callback(ok),     # Progress, timers
        )
        self.table = (p * len(self.methods))(*(ct.cast(fn, p) for fn in self.methods))
        self.interface = p(ct.addressof(self.table))


def _perform(path: Path, stamp: tuple[int, ...], ole) -> bool:
    shell = ct.WinDLL("shell32", winmode=0x800)
    op, item = _P(), _P()
    guard = _RecycleGuard(path, stamp, ole)
    sink = _ProgressSink(guard)
    try:
        if ole.CoCreateInstance(ct.byref(_CLSID_OPERATION), None, 1, ct.byref(_IID_OPERATION),
                                ct.byref(op)) < 0 or not op.value:
            return False
        if shell.SHCreateItemFromParsingName(ct.c_wchar_p(str(path)), None, ct.byref(_IID_ITEM),
                                             ct.byref(item)) < 0 or not item.value:
            return False
        aborted = ct.c_int(1)
        return (_call(op, 5, (_DWORD,), _FLAGS) >= 0  # SetOperationFlags
                and _call(op, 18, (_P, _P), item, ct.byref(sink.interface)) >= 0  # DeleteItem
                and _call(op, 21) >= 0  # PerformOperations
                and _call(op, 22, (_P,), ct.byref(aborted)) >= 0  # GetAnyOperationsAborted
                and not aborted.value and guard.recycled and not os.path.lexists(path))
    finally:
        if op.value:
            _call(op, 2)  # Release
        if item.value:
            _call(item, 2)


def recycle_file(path: Path, expected: os.stat_result | None = None) -> bool:
    """Return True only for a confirmed move. The caller keeps its backup on failure."""
    if os.name != "nt" or not isinstance(path, Path) or sys.getwindowsversion()[:2] < (6, 2):
        return False
    try:
        stamp = _identity(path)
        if expected is not None and stamp != _stamp(expected):
            return False
        ole = ct.WinDLL("ole32", winmode=0x800)
        if ole.CoInitializeEx(None, 0x06) < 0:  # STA, disable legacy OLE1 DDE
            return False
        try:
            return _perform(path, stamp, ole)
        finally:
            ole.CoUninitialize()
    except (OSError, ValueError, TypeError, AttributeError, ct.ArgumentError):
        return False
