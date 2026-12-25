"""Desktop-local translations. No language is part of a conversion request."""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from string import Formatter

from PySide6.QtCore import QCoreApplication, QLibraryInfo, QLocale, QSettings, QTranslator

_KEY = "appearance/language"
_ROOT = Path(__file__).with_name("locales")
LANGUAGES = json.loads((_ROOT / "languages.json").read_text(encoding="utf-8"))
SYSTEM = "system"
_SOURCE = "zh_CN"
_FALLBACK = "en"
_active = _SOURCE


def preference(settings: QSettings) -> str:
    value = settings.value(_KEY, SYSTEM)
    return value if isinstance(value, str) and value in LANGUAGES else SYSTEM


def save_preference(settings: QSettings, value: str) -> bool:
    if value not in LANGUAGES and value != SYSTEM:
        raise ValueError(value)
    settings.setValue(_KEY, value)
    settings.sync()
    return settings.status() == QSettings.Status.NoError


def resolve_language(value: str, system_languages: list[str] | None = None) -> str:
    if value in LANGUAGES:
        return value
    if system_languages is None:
        locale = QLocale.system()
        system_languages = locale.uiLanguages() or [locale.name()]
    # Prefer the UI language over regional number/date formats. Match a specific
    # locale first, then a language-only catalog, then the first available variant.
    tag = next((s for s in system_languages if s), "").replace("-", "_").casefold()
    codes = {code.casefold(): code for code in LANGUAGES}
    base = tag.split("_")[0]
    if tag in codes:
        return codes[tag]
    parts = tag.split("_")
    if len(parts) == 3 and f"{base}_{parts[-1]}" in codes:
        return codes[f"{base}_{parts[-1]}"]
    return codes.get(base) or next((code for key, code in codes.items()
                                    if key.startswith(base + "_")), _FALLBACK)


def language() -> str:
    return _active


def set_language(value: str) -> str:
    """Switch UI text and built-in Qt dialogs, leaving the user's files untouched."""
    global _active
    _active = resolve_language(value)
    app = QCoreApplication.instance()
    if app is not None and getattr(app, "_easyformat_language", None) != _active:
        previous = getattr(app, "_easyformat_qt", None)
        if previous is not None:
            app.removeTranslator(previous)
            previous.deleteLater()
        qt = LANGUAGES[_active]["qt"]
        translator = None
        if qt != "en":
            candidate = QTranslator(app)
            if candidate.load("qtbase_" + qt, QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)):
                app.installTranslator(candidate)
                translator = candidate
            else:
                candidate.deleteLater()
        app._easyformat_qt = translator
        app._easyformat_language = _active
    return _active


def fields(text: str) -> set[str]:
    return {key for _, key, _, _ in Formatter().parse(text) if key is not None}


@lru_cache(maxsize=None)
def _catalog(code: str) -> tuple[dict[str, str], tuple[tuple[re.Pattern, str], ...]]:
    strings: dict[str, str] = {}
    # Only parse dynamic patterns for known messages from the language-neutral
    # workbench. UI text uses named parameters before formatting, never regex.
    patterns = []
    if code == _SOURCE:
        return strings, ()
    if code != _FALLBACK:
        strings.update(_catalog(_FALLBACK)[0])
    for path in sorted((_ROOT / code).glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        for key, translation in data.items():
            if not isinstance(translation, str) or not translation:
                continue
            try:
                if fields(key) != fields(translation):
                    continue
            except ValueError:
                continue
            strings[key] = translation
    # Core strings can already contain interpolated paths or stream numbers.
    # Capture values verbatim; never translate the captured data as UI strings.
    templates = _core_keys()
    for key in templates:
        if key not in strings or "{" not in key:
            continue
        pieces, names, specificity = [], set(), 0
        for literal, name, _, _ in Formatter().parse(key):
            pieces.append(re.escape(literal))
            specificity += len(literal)
            if name is not None:
                if not name.isidentifier():
                    specificity = 0
                    break
                pieces.append(f"(?P={name})" if name in names else f"(?P<{name}>.*?)")
                names.add(name)
        if specificity and names:
            patterns.append((specificity, re.compile("".join(pieces), re.DOTALL), strings[key]))
    patterns.sort(key=lambda entry: -entry[0])
    return strings, tuple((pattern, value) for _, pattern, value in patterns)


@lru_cache(maxsize=1)
def _core_keys() -> tuple[str, ...]:
    try:
        return tuple(json.loads((_ROOT / _FALLBACK / "core.json").read_text(encoding="utf-8")))
    except (ValueError, OSError):
        return ()


def tr(source: str, /, **values) -> str:
    """Translate a source string with named fields, preserving the source as fallback."""
    result = _catalog(_active)[0].get(source, source)
    return result.format(**values) if values else result


def variants(source: str) -> frozenset[str]:
    """Known labels for features shared across language preferences."""
    return frozenset(_catalog(code)[0].get(source, source) for code in LANGUAGES)


def message(text: str) -> str:
    """Localize an error, issue or status produced by the conversion core."""
    if _active == _SOURCE or not text or not isinstance(text, str):
        return text
    translations, patterns = _catalog(_active)
    if text in translations:
        return translations[text]
    if len(text) <= 4096 and re.search(r"[\u3400-\u9fff]", text):
        for pattern, value in patterns:
            match = pattern.fullmatch(text)
            if match:
                return value.format(**match.groupdict())
    return text
