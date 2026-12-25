"""The recycle helper must fail closed. Unit tests never send files to the Shell."""
import ctypes as ct
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from format_core import recycle


class RecycleGuardTests(unittest.TestCase):
    def setUp(self):
        self.path = Path("test.mp4")
        self.stamp = (1, 2, 3, 4)
        self.guard = recycle._RecycleGuard(self.path, self.stamp, None)

    def test_no_recycle_bit_aborts_before_processing(self):
        with patch.object(recycle, "_item_path") as get_path:
            self.assertLess(self.guard.pre(None, 0x202, 1234), 0)
            get_path.assert_not_called()
        self.assertFalse(self.guard.allowed)
        self.assertLess(self.guard.post(None, 0x282, 1234, 0, 5678), 0)
        self.assertFalse(self.guard.recycled)

    def test_unexpected_path_changed_file_or_callback_error_aborts(self):
        with patch.object(recycle, "_item_path", return_value="other.mp4"):
            self.assertLess(self.guard.pre(None, 0x282, 1234), 0)
        with (patch.object(recycle, "_item_path", return_value=str(self.path)),
              patch.object(recycle, "_identity", side_effect=[(1, 3, 3, 4), OSError("gone")])):
            self.assertLess(self.guard.pre(None, 0x282, 1234), 0)
            self.assertLess(self.guard.pre(None, 0x282, 1234), 0)
        self.assertFalse(self.guard.allowed)

    def test_post_requires_actual_recycle_bin_item_and_successful_status(self):
        with (patch.object(recycle, "_item_path", return_value=str(self.path)),
              patch.object(recycle, "_identity", return_value=self.stamp)):
            self.assertEqual(self.guard.pre(None, 0x282, 1234), 0)
        for status, created in ((0, None), (0, 0), (-1, 5678)):
            self.assertLess(self.guard.post(None, 0x282, 1234, status, created), 0)
            self.assertFalse(self.guard.recycled)
        self.assertEqual(self.guard.post(None, 0x282, 1234, 0x270008, 5678), 0)
        self.assertTrue(self.guard.recycled)

    def test_non_windows_relative_or_missing_file_never_invokes_operation(self):
        with patch.object(recycle, "_perform") as perform:
            self.assertFalse(recycle.recycle_file(Path("relative.mp4")))
            self.assertFalse(recycle.recycle_file(Path(__file__).with_name("missing-recycle-test.mp4")))
            perform.assert_not_called()


@unittest.skipUnless(os.name == "nt", "Windows Shell integration")
class WindowsRecycleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "原件 '视频'.mp4"
        self.path.write_bytes(b"test data")

    def test_local_fixed_drive_allows_backup_but_rejects_junctions(self):
        import _winapi
        backup = self.root / "backup.tmp"
        expected = self.path.lstat()
        os.link(self.path, backup)
        self.assertEqual(recycle._identity(self.path), recycle._identity(backup))
        self.assertEqual(recycle._identity(self.path), recycle._stamp(expected))
        directory = self.root / "folder"
        directory.mkdir()
        child = directory / "test.mp4"
        child.write_bytes(b"linked")
        junction = self.root / "junction"
        _winapi.CreateJunction(str(directory), str(junction))
        unsafe = [self.root, junction / child.name, self.root / ".." / self.root.name / self.path.name,
                  Path(r"\\server\share\foo.mp4"), Path(r"\\?\C:\test.mp4"), Path("C:relative.mp4"),
                  Path(str(self.path) + ":stream"), Path(str(self.path) + "\0suffix")]
        with patch.object(recycle, "_perform") as perform:
            for path in unsafe:
                with self.subTest(path=path):
                    self.assertFalse(recycle.recycle_file(path))
            replacement = self.root / "replacement.mp4"
            replacement.write_bytes(self.path.read_bytes())
            os.utime(replacement, ns=(expected.st_atime_ns, expected.st_mtime_ns))
            os.replace(replacement, self.path)
            self.assertFalse(recycle.recycle_file(self.path, expected))
            perform.assert_not_called()
        self.assertEqual(child.read_bytes(), b"linked")

    def test_unsupported_volume_and_incompatible_apartment_preserve_file(self):
        with (patch.object(recycle, "_perform") as perform,
              patch.object(ct, "WinDLL") as lib):
            lib.return_value.GetDriveTypeW.return_value = 4
            self.assertFalse(recycle.recycle_file(self.path))
            lib.return_value.GetDriveTypeW.return_value = 3
            lib.return_value.CoInitializeEx.return_value = -2147417850
            self.assertFalse(recycle.recycle_file(self.path))
            lib.return_value.CoUninitialize.assert_not_called()
            perform.assert_not_called()
        self.assertTrue(self.path.exists())

    def test_com_vtable_and_no_ui_operation_flags(self):
        self.assertEqual(recycle._FLAGS & 0x80000, 0x80000)
        self.assertEqual(recycle._FLAGS & 0x0614, 0x0614)
        self.assertEqual(recycle._FLAGS & 0x2000, 0x2000)
        guard = recycle._RecycleGuard(self.path, recycle._identity(self.path), None)
        sink = recycle._ProgressSink(guard)
        ptr = ct.byref(sink.interface)
        result = ct.c_void_p()
        for iid in (recycle._IID_SINK, recycle._IID_UNKNOWN):
            self.assertEqual(recycle._call(ptr, 0, (ct.c_void_p, ct.c_void_p),
                                           ct.c_char_p(iid), ct.byref(result)), 0)
            self.assertEqual(result.value, ct.addressof(sink.interface))
            self.assertEqual(recycle._call(ptr, 2), 1)
        self.assertLess(recycle._call(ptr, 0, (ct.c_void_p, ct.c_void_p),
                                      ct.byref(recycle._IID_ITEM), ct.byref(result)), 0)
        self.assertIsNone(result.value)
        with patch.object(recycle, "_item_path", return_value=str(self.path)):
            self.assertLess(recycle._call(ptr, 11, (ct.c_uint32, ct.c_void_p), 2, 1), 0)
            self.assertEqual(recycle._call(ptr, 11, (ct.c_uint32, ct.c_void_p), 0x282, 1), 0)
            self.assertEqual(recycle._call(ptr, 12, (ct.c_uint32, ct.c_void_p, ct.c_int32, ct.c_void_p),
                                          0x282, 1, 0x270008, 2), 0)
        self.assertTrue(guard.recycled)
        self.assertTrue(self.path.exists())

    def test_operation_failure_does_not_attempt_a_permanent_delete(self):
        with patch.object(recycle, "_perform", side_effect=OSError("failed")) as perform:
            self.assertFalse(recycle.recycle_file(self.path))
            perform.assert_called_once()
        self.assertEqual(self.path.read_bytes(), b"test data")
