"""Embedded engine directory layout and auto-discovery for portable Windows builds.

Expected portable layout next to the app root (or frozen executable):
  engines/
    ffmpeg/bin/ffmpeg.exe, ffprobe.exe   (Base layer — required for A/V & GIF/APNG)
    pandoc/pandoc.exe                    (Optional lightweight markup/DOCX layer)
    libreoffice/program/soffice.exe      (Optional full Office DOC/DOCX/PDF layer)
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


def app_root() -> Path:
    """Return the runtime root directory (supports both source checkout and PyInstaller bundles)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def bundled_ffmpeg_dir(root: Path | None = None) -> Path | None:
    base = (root or app_root()) / "engines" / "ffmpeg"
    ext = ".exe" if os.name == "nt" else ""
    for candidate in (base / "bin", base):
        if (candidate / f"ffmpeg{ext}").is_file() and (candidate / f"ffprobe{ext}").is_file():
            return candidate
    return None


def find_libreoffice(root: Path | None = None) -> Path | None:
    base = (root or app_root()) / "engines" / "libreoffice"
    exe = "soffice.exe" if os.name == "nt" else "soffice"
    for candidate in (base / "program" / exe, base / exe):
        if candidate.is_file():
            return candidate
    if os.name == "nt":
        for std in (
            Path(r"C:\Program Files\LibreOffice\program\soffice.exe"),
            Path(r"C:\Program Files (x86)\LibreOffice\program\soffice.exe"),
        ):
            if std.is_file():
                return std
    hit = shutil.which("soffice") or shutil.which("libreoffice")
    return Path(hit) if hit else None


def find_pandoc(root: Path | None = None) -> Path | None:
    base = (root or app_root()) / "engines" / "pandoc"
    exe = "pandoc.exe" if os.name == "nt" else "pandoc"
    for candidate in (base / exe, base / "bin" / exe):
        if candidate.is_file():
            return candidate
    hit = shutil.which("pandoc")
    return Path(hit) if hit else None


def engine_summary(root: Path | None = None) -> dict[str, dict[str, str | bool | None]]:
    ff = bundled_ffmpeg_dir(root)
    lo = find_libreoffice(root)
    pd = find_pandoc(root)
    return {
        "ffmpeg_bundled": {"available": ff is not None, "path": str(ff) if ff else None},
        "libreoffice": {"available": lo is not None, "path": str(lo) if lo else None},
        "pandoc": {"available": pd is not None, "path": str(pd) if pd else None},
    }
