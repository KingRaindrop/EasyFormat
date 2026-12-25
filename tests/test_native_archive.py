"""Round-trip a small fixture without requiring an actual PyInstaller build."""
from contextlib import redirect_stdout
from importlib.util import find_spec
import io
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch


@unittest.skipUnless(os.name == "nt" and find_spec("py7zr"), "requires the Windows packaging tools")
class NativeArchiveTests(unittest.TestCase):
    def setUp(self):
        script = Path(__file__).resolve().parents[1] / "scripts/pack-native.py"
        tools = runpy.run_path(str(script))
        self.pack = tools["pack"]
        self.verify_archive = tools["verify_archive"]
        self.engine_files = tools["ENGINE_FILES"]
        self.enterContext(redirect_stdout(io.StringIO()))
        folder = Path(self.enterContext(tempfile.TemporaryDirectory())) / "含 空格"
        self.source = folder / "EasyFormat"
        self.archive = folder / "EasyFormat.7z"
        self.populate(tools["REQUIRED"] | {"_internal/docx/py.typed"})

    def populate(self, names):
        for name in names:
            file = self.source / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(b"" if name.endswith("py.typed") else name.encode("utf8"))

    def test_solid_roundtrip_and_same_size_mismatch(self):
        self.populate(self.engine_files)
        self.pack(self.source, self.archive)
        self.pack(self.source, self.archive, verify_only=True)
        with self.assertRaises(FileExistsError):
            self.pack(self.source, self.archive)
        (self.source / "EasyFormat.exe").write_bytes(b"X" * len("EasyFormat.exe"))
        with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
            self.pack(self.source, self.archive, verify_only=True)

    def test_optional_engines_must_be_complete(self):
        self.pack(self.source, self.archive)
        self.populate(self.engine_files - {"engines/ffmpeg/LICENSE"})
        with self.assertRaisesRegex(ValueError, "LICENSE"):
            self.pack(self.source, self.archive.with_name("incomplete.7z"))

    def test_archive_inherits_release_folder_access(self):
        def verify(archive, files, scratch):
            self.assertEqual(archive.parent, self.archive.parent)
            self.assertNotEqual(archive, self.archive)
            self.assertFalse(archive.is_relative_to(scratch.parent))
            self.verify_archive(archive, files, scratch)

        with patch.dict(self.pack.__globals__, verify_archive=verify):
            self.pack(self.source, self.archive)
        self.assertCountEqual(self.archive.parent.iterdir(), [self.archive, self.source])

    def test_failed_extraction_never_publishes_archive(self):
        with patch("subprocess.run", side_effect=OSError("test failure")):
            with self.assertRaisesRegex(OSError, "test failure"):
                self.pack(self.source, self.archive)
        self.assertEqual(list(self.archive.parent.iterdir()), [self.source])
