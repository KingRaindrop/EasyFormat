"""Check the desktop accent palettes without constructing a GUI."""
from importlib.util import find_spec
import unittest


def _luminance(color):
    def linear(channel):
        v = channel / 255
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4

    r, g, b = bytes.fromhex(color.removeprefix("#"))
    return 0.2126 * linear(r) + 0.7152 * linear(g) + 0.0722 * linear(b)


def _contrast(foreground, background):
    low, high = sorted((_luminance(foreground), _luminance(background)))
    return (high + 0.05) / (low + 0.05)


@unittest.skipUnless(find_spec("PySide6"), "requires Qt desktop dependencies")
class AccentTests(unittest.TestCase):
    def test_invalid_or_removed_preference_falls_back_to_gold(self):
        from desktop_ui.accents import ACCENTS, normalize_accent

        for key in ACCENTS:
            self.assertEqual(normalize_accent(key), key)
        for value in (None, 123, [], "unknown", "#f5ca49", ""):
            self.assertEqual(normalize_accent(value), "gold")

    def test_palette_edits_are_local(self):
        from desktop_ui.theme import colors_for

        for key in ("gold", "blue"):
            palette = colors_for("dark", key)
            original = palette["primary"]
            palette["primary"] = "#000000"
            self.assertEqual(colors_for("dark", key)["primary"], original)

    def test_distinct_colors_preserve_defaults_and_status_roles(self):
        from desktop_ui.accents import ACCENTS
        from desktop_ui.theme import PALETTES, colors_for

        self.assertEqual(len(ACCENTS), 16)
        for mode, primary in (("light", "#f5ca49"), ("dark", "#f6cb55")):
            original = dict(PALETTES[mode])
            self.assertEqual(original["primary"].lower(), primary)
            colors = set()
            for key, preset in ACCENTS.items():
                theme = colors_for(mode, key)
                self.assertEqual(theme.keys(), original.keys())
                self.assertEqual(theme["primary"], preset.day if mode == "light" else preset.night)
                colors.add(theme["primary"].lower())
                for role in ("copy", "copy_bg", "warn", "warn_bg", "error", "error_bg"):
                    self.assertEqual(theme[role], original[role], (mode, key, role))
            self.assertEqual(len(colors), 16, mode)
            self.assertEqual(PALETTES[mode], original)
            self.assertEqual(colors_for(mode, "gold"), original)

    def test_text_and_focus_contrast(self):
        from desktop_ui.accents import ACCENTS
        from desktop_ui.theme import colors_for

        # Normal-size text on enabled primary actions, links, tabs and selection
        # backgrounds. Focus rings are non-text elements.
        for mode in ("light", "dark"):
            for key in ACCENTS:
                c = colors_for(mode, key)
                for ink, backgrounds, minimum in (
                    ("on_primary", ("primary", "primary_hover"), 4.5),
                    ("accent_ink", ("surface", "subtle", "selected", "secondary", "page"), 4.5),
                    ("ink", ("selected", "page"), 4.5),
                    ("body", ("surface", "subtle", "selected", "page"), 4.5),
                    ("muted", ("surface", "subtle", "selected", "page"), 4.5),
                    ("focus", ("surface", "subtle", "selected", "page"), 3.0),
                ):
                    for bg in backgrounds:
                        with self.subTest(mode=mode, key=key, ink=ink, background=bg):
                            self.assertGreaterEqual(_contrast(c[ink], c[bg]), minimum)
