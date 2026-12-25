"""Offline release and license checks. Never include absolute build paths."""
import importlib.util
import json
from pathlib import Path
import runpy
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class ReleaseNotices(unittest.TestCase):
    def test_standard_text_and_release_metadata(self):
        release = json.loads((ROOT / "desktop_ui/release.json").read_text(encoding="utf8"))
        self.assertEqual(release["license"], "AGPL-3.0-only")
        self.assertIn("## " + release["version"] + "\n", (ROOT / "CHANGELOG.md").read_text("utf8"))
        self.assertIn("GNU AFFERO GENERAL PUBLIC LICENSE", (ROOT / "LICENSE").read_text("utf8"))
        self.assertIn("Remote Network Interaction", (ROOT / "LICENSE").read_text("utf8"))
        for name in ("LGPL-3.0-only", "GPL-3.0-only"):
            self.assertIn("Version 3", (ROOT / "licenses" / (name + ".txt")).read_text("utf8"))

    @unittest.skipUnless(importlib.util.find_spec("PyInstaller"), "requires release tooling")
    def test_local_notice_inventory(self):
        collect = runpy.run_path(str(ROOT / "scripts/collect-licenses.py"))["collect"]
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "_internal").mkdir()
            collect(root)
            folder = root / "_internal/licenses"
            raw = (folder / "components.json").read_text(encoding="utf8")
            rows = {r["name"]:r for r in json.loads(raw)}
            self.assertNotIn(str(root), raw)
            self.assertNotIn("FFmpeg / ffprobe (optional)", rows)
            for name in ("PyMuPDF", "MuPDF", "Qt", "PySide6-Essentials", "EasyFormat", "CPython"):
                self.assertTrue(rows[name]["texts"])
                for text in rows[name]["texts"]:
                    self.assertTrue((folder / text).is_file())
            self.assertEqual((folder / "LICENSE").read_bytes(), (ROOT / "LICENSE").read_bytes())
