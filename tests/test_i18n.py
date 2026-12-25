"""Contracts for native UI language selection and editable catalogs."""
import ast
import json
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch


UI = Path(__file__).resolve().parents[1] / "desktop_ui"


@unittest.skipUnless(find_spec("PySide6"), "requires Qt desktop dependencies")
class LanguageTests(unittest.TestCase):
    def setUp(self):
        from desktop_ui import i18n

        self.i18n = i18n
        self.addCleanup(i18n.set_language, i18n.language())

    def test_system_and_explicit_choices(self):
        resolve = self.i18n.resolve_language
        for tags, expected in ((["zh-Hans-CN", "en-US"], "zh_CN"),
                               (["zh-TW"], "zh_CN"), (["zh"], "zh_CN"),
                               (["EN_GB", "zh-CN"], "en"), (["de-DE"], "en"), ([], "en")):
            self.assertEqual(resolve("system", tags), expected)
            self.assertEqual(resolve("en", tags), "en")
            self.assertEqual(resolve("zh_CN", tags), "zh_CN")

    def test_preference_survives_restart_and_unknown_values_follow_system(self):
        from PySide6.QtCore import QSettings

        with tempfile.TemporaryDirectory() as folder:
            def read():
                return QSettings(str(Path(folder) / "settings.ini"), QSettings.Format.IniFormat)

            settings = read()
            self.assertEqual(self.i18n.preference(settings), "system")
            self.assertEqual(settings.allKeys(), [])
            for choice in ("en", "zh_CN", "system"):
                self.assertTrue(self.i18n.save_preference(settings, choice))
                self.assertEqual(self.i18n.preference(read()), choice)
            settings.setValue("appearance/language", "unknown")
            self.assertEqual(self.i18n.preference(settings), "system")

    def test_catalogs_cover_desktop_and_preserve_fields(self):
        def unique(pairs):
            self.assertEqual(len(pairs), len(dict(pairs)), "Duplicate translation")
            return dict(pairs)

        english = {}
        for path in sorted((UI / "locales/en").glob("*.json")):
            catalog = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
            for key, value in catalog.items():
                self.assertNotIn(key, english, f"Duplicate entry in {path.name}")
                self.assertTrue(value)
                self.assertEqual(self.i18n.fields(key), self.i18n.fields(value), key)
                self.assertNotRegex(value, r"[\u3400-\u9fff]")
                english[key] = value
        for path in UI.glob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if (isinstance(node, ast.Constant) and isinstance(node.value, str)
                        and node.value != "已转换"  # Actual directory name on disk.
                        and any("\u3400" <= char <= "\u9fff" for char in node.value)):
                    self.assertTrue(node.value in english, f"{path.name}:{node.lineno} {node.value}")

    def test_partial_language_uses_english_fallback(self):
        i18n = self.i18n
        with patch.dict(i18n.LANGUAGES, {"fr": {"name": "Français", "qt": "fr"}}):
            self.assertEqual(i18n.resolve_language("system", ["fr-CA"]), "fr")
            i18n.set_language("fr")
            self.assertEqual(i18n.tr("设置"), "Settings")
            self.assertEqual(i18n.message("分段编码 · 已完成 3/5 段"), "Encoding segments · 3/5 complete")
            self.assertEqual(i18n.tr("new {name}", name="{x}"), "new {x}")
