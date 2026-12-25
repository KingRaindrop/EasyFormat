"""Offline source archive tests. Use private fixtures and preserve all originals."""
from contextlib import redirect_stderr
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("pack_source", ROOT / "scripts/pack-source.py")
package = importlib.util.module_from_spec(spec)
spec.loader.exec_module(package)


class SourcePackageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.out = self.root / "releases" / "source.zip"
        self.out.parent.mkdir()
        for name in package.SOURCES:
            dest = self.root / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            if name in package.REVIEWED_IMAGES:
                dest.write_bytes((ROOT / name).read_bytes())
            elif name == "desktop_ui/release.json":
                dest.write_text(json.dumps({"version": "1.0.0"}), encoding="utf8")
            else:
                dest.write_text("public\n", encoding="utf8")

    def test_all_application_and_build_sources_covered(self):
        entries = set(package.SOURCES)
        self.assertEqual(len(entries), len(package.SOURCES))
        for folder, types in (
                ("desktop_ui", (".py", ".json", ".ico", ".svg", ".png")),
                ("format_core", (".py",)),
                ("scripts", (".py", ".spec", ".ps1", ".iss", ".txt")),
                ("tests", (".py",)),
                ("tools", (".py",))):
            for file in (ROOT / folder).rglob("*"):
                if file.suffix in types and "__pycache__" not in file.parts and file.is_file():
                    self.assertIn(file.relative_to(ROOT).as_posix(), entries)
        self.assertTrue({"README.md", "README.en.md", "docs/guide.md", "docs/readme/banner.svg",
                         "LICENSE", "THIRD_PARTY.md", "requirements-release.txt", "requirements-desktop.txt",
                         "CHANGELOG.md", "desktop_app.py", "scripts/pack-source.py", "tests/test_source_package.py",
                         ".github/ISSUE_TEMPLATE/bug_report.yml", ".gitignore"} <= entries)

    def test_only_approved_files_and_exact_bytes_are_reproducible(self):
        for name in (".env", ".git/config", "keys/private.pem", "logs/run.log", "previews/UI.png",
                     "docs/notes.md", "docs/sharing.json", "scripts/scratch.py", "format_core/private.env",
                     "releases/other.zip", "desktop_ui/assets/photo.png", "tests/__pycache__/debug.pyc",
                     "docs/readme/unreviewed.png", "personal.mov", "other.ini", "tests/temp/notes.py",
                     ".github/workflows/publish.yml"):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"not for distribution")
        size, digest = package.pack(self.root, self.out)
        self.assertEqual(self.out.stat().st_size, size)
        with zipfile.ZipFile(self.out) as archive:
            self.assertEqual(archive.namelist(), ["EasyFormat-1.0.0/" + n for n in package.SOURCES])
            for member in archive.infolist():
                self.assertEqual(member.date_time, (1980, 1, 1, 0, 0, 0))
                self.assertEqual(member.extra, b"")
                self.assertTrue(stat.S_ISREG(member.external_attr >> 16))
                name = member.filename.split("/", 1)[1]
                self.assertEqual(archive.read(member), (self.root / name).read_bytes())
        os.utime(self.root / "README.md", (1234567890, 1234567890))
        self.assertEqual(package.pack(self.root, None), (size, digest))
        with self.assertRaises(FileExistsError):
            package.pack(self.root, self.out)

    def test_credential_and_path_reports_do_not_echo_user_data(self):
        target = self.root / "README.md"
        private = "unique-private-value"
        examples = (
            "/".join(("C:", "Users", private, "project.py")),
            "\\".join(("D:", "Downloads", private)),
            json.dumps({"field": "\\".join(("E:", "Users", private, "image.png"))}),
            "%2F".join(("", "home", private, "input")),
            "\\u005c".join(("C:", "Users", private, "folder")),
            "//" + private + "/share",
            "https://" + private + "@example.invalid/file",
            "https://example.invalid/path?" + "token" + "=" + private,
            private + "@" + "example.invalid",
            "gh" + "p_" + private,
            "sk" + "-proj-" + private,
            "GITHUB" + "_TOKEN=" + private,
            "client" + "_secret: " + private,
            "Authorization:" + " Bearer " + private,
            "-----BEGIN " + "OPENSSH PRIVATE KEY-----" + private,
            "Host" + "name=" + private,
            json.dumps({"environment": {"cpu": private}}),
            json.dumps({"machine": {"nvidia_driver": private}}),
            json.dumps({"logical_cpus": 123}),
            "Windows-10.0.12345 " + private,
            "RTX 0000 " + private,
        )
        for entry in examples:
            with self.subTest(case=examples.index(entry)):
                target.write_text("ok\n" + entry, encoding="utf8")
                with self.assertRaises(package.ReleaseError) as caught:
                    package.pack(self.root, self.out)
                self.assertIn("README.md:2:", str(caught.exception))
                self.assertNotIn(private, str(caught.exception))
                self.assertFalse(self.out.exists())
        stream = io.StringIO()
        with (patch.object(package, "ROOT", self.root), patch.object(Path, "cwd", return_value=self.root),
              patch.object(sys, "argv", ["pack-source.py", "--output", str(self.out)]), redirect_stderr(stream)):
            self.assertEqual(package.main(), 1)
        self.assertNotIn(private, stream.getvalue())
        self.assertNotIn(str(self.root), stream.getvalue())

    def test_fictional_paths_are_scoped_and_never_skip_remainder_of_line(self):
        name = "tests/test_diagnostics.py"
        fixture = package.TEST_PATHS[name][0]
        package.check_content(name, fixture.encode())
        with self.assertRaises(package.ReleaseError):
            package.check_content("README.md", fixture.encode())
        with self.assertRaises(package.ReleaseError):
            package.check_content(name, (fixture + " " + fixture.replace("secret-user", "unreviewed")).encode())

    def test_missing_invalid_or_unreviewed_files_fail_before_writing(self):
        for name, data in (("scripts/build-icon.py", None), ("desktop_ui/assets/easyformat.png", b"new icon"),
                           ("docs/readme/zh-queue.png", b"changed screenshot"),
                           ("README.md", b"x\0y"), ("docs/format-guide.md", b"\xff"),
                           ("desktop_ui/release.json", b'{"version":"../bad"}')):
            path = self.root / name
            original = path.read_bytes()
            if data is None:
                path.unlink()
            else:
                path.write_bytes(data)
            with self.assertRaises(package.ReleaseError):
                package.pack(self.root, self.out)
            self.assertFalse(self.out.exists())
            path.write_bytes(original)

    def test_hardlink_is_rejected_inside_allowlist(self):
        os.link(self.root / "desktop_app.py", self.root / "unlisted.py")
        with self.assertRaises(package.ReleaseError):
            package.pack(self.root, self.out)
        self.assertFalse(self.out.exists())

    def test_parent_link_is_rejected_even_when_target_is_inside_tree(self):
        source = self.root / "tools"
        target = self.root / "real"
        source.rename(target)
        try:
            source.symlink_to(target, target_is_directory=True)
        except OSError:
            # Restricted Windows workers often cannot create symlinks.
            # Simulate a junction while keeping a readable real directory.
            target.rename(source)
            original = Path.lstat

            def junction(path):
                info = original(path)
                if path == source:
                    return SimpleNamespace(st_mode=info.st_mode, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
                return info

            self.enterContext(patch.object(Path, "lstat", junction))
        with self.assertRaises(package.ReleaseError):
            package.pack(self.root, self.out)
        self.assertFalse(self.out.exists())

    def test_output_cannot_escape_the_project_or_replace_a_file(self):
        for target in (self.out.parent / ".." / "other.zip", self.root / "archive.7z", self.root.parent / "test.zip"):
            with self.assertRaises(package.ReleaseError):
                package.pack(self.root, target)
        self.out.write_bytes(b"existing")
        with self.assertRaises(FileExistsError):
            package.pack(self.root, self.out)
        self.assertEqual(self.out.read_bytes(), b"existing")
