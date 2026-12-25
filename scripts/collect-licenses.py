"""Collect redistributable notices for a local or CI build, without network access.

Only read preselected license files under the relevant wheel's dist-info or
the interpreter's license. Never copy METADATA, direct_url.json or a whole
site-packages tree. No machine paths appear in the inventory.
"""
import argparse
import hashlib
from importlib import metadata
import json
from pathlib import Path
import platform
import re
import shutil
import sys

ROOT = Path(__file__).resolve().parents[1]

COMPONENTS = {
    "PySide6-Essentials": "LGPL-3.0-only",
    "shiboken6": "LGPL-3.0-only",
    "PyMuPDF": "AGPL-3.0-only",
    "Pillow": "MIT-CMU",
    "lxml": "BSD-3-Clause",
    "python-docx": "MIT",
    "openpyxl": "MIT",
    "et-xmlfile": "MIT and PSF",
    "pydantic": "MIT",
    "pydantic-core": "MIT",
    "annotated-types": "MIT",
    "typing-extensions": "PSF-2.0",
    "tzdata": "Apache-2.0 and public domain data",
    "pyinstaller": "GPL with bootloader exception",
}


def digest(file):
    with file.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def notices(name, dist, target):
    if name in ("PySide6-Essentials", "shiboken6"):
        # These wheels list a commercial license reference, even for the
        # open-source distribution. Include the applicable GNU texts.
        return ["LGPL-3.0-only.txt", "GPL-3.0-only.txt"]
    result = []
    for item in dist.files or ():
        parts = item.parts
        if not parts or not parts[0].endswith(".dist-info") or ".." in parts:
            continue
        if not re.fullmatch(r"(?:licen[cs]e[s]?|copying|notice|copyright)(?:[._-][a-z0-9.-]+)?", item.name, re.I):
            continue
        source = Path(dist.locate_file(item))
        if (not source.is_file() or source.is_symlink() or source.stat().st_size > 2_000_000
                or not source.resolve().is_relative_to(Path(dist.locate_file(parts[0])).resolve())):
            raise ValueError("Invalid license file for " + name)
        path = target / name / item.name
        path.parent.mkdir(exist_ok=True)
        if path.exists():
            raise ValueError("Duplicate license file for " + name)
        shutil.copyfile(source, path)
        result.append(path.relative_to(target).as_posix())
    if not result:
        raise ValueError("Missing license for " + name)
    if name == "PyMuPDF":
        result.append("LICENSE")
    return sorted(result)


def collect(bundle):
    internal = bundle / "_internal"
    if not internal.is_dir() or internal.is_symlink():
        raise ValueError("Expected a new native bundle")
    target = internal / "licenses"
    target.mkdir()
    for name in ["LICENSE", "THIRD_PARTY.md", "licenses/LGPL-3.0-only.txt", "licenses/GPL-3.0-only.txt"]:
        shutil.copyfile(ROOT / name, target / Path(name).name)
    shutil.copyfile(Path(sys.base_prefix) / "LICENSE.txt", target / "PYTHON.txt")
    release = json.loads((ROOT / "desktop_ui/release.json").read_text("utf8"))
    home = "https://github.com/" + release["repository"]
    rows = [{"name": "EasyFormat", "version": release["version"], "source": home,
             "license": release["license"], "texts": ["LICENSE"]},
            {"name": "CPython", "version": platform.python_version(), "license": "PSF and bundled notices",
             "texts": ["PYTHON.txt"], "source": "https://www.python.org/ftp/python/" + platform.python_version() + "/"}]
    for name, license_id in COMPONENTS.items():
        dist = metadata.distribution(name)
        version = dist.version
        if not re.fullmatch(r"[a-zA-Z0-9.]+", version):
            raise ValueError("Unexpected package version")
        texts = notices(name, dist, target)
        url = f"https://pypi.org/project/{name}/{version}/#files"
        if name in {"PySide6-Essentials", "shiboken6"}:
            url = f"https://code.qt.io/cgit/pyside/pyside-setup.git/tree/?h=v{version}"
        rows.append(dict(name=name, version=version, license=license_id, texts=texts, source=url))
    from PySide6.QtCore import qVersion
    from pymupdf import version as pymupdf_version

    qt = qVersion()
    rows.append(dict(name="Qt", version=qt, license="LGPL-3.0-only",
                     texts=["LGPL-3.0-only.txt", "GPL-3.0-only.txt"],
                     source=f"https://download.qt.io/archive/qt/{qt.rsplit('.', 1)[0]}/{qt}/submodules/"))
    mu = pymupdf_version[1]
    rows.append(dict(name="MuPDF", version=mu, license="AGPL-3.0-only",
                     texts=["LICENSE"], source=f"https://github.com/ArtifexSoftware/mupdf/tree/{mu}"))
    engine = bundle / "engines/ffmpeg"
    if engine.is_dir():
        text = (engine / "README.txt").read_text("utf-8")
        version = re.search(r"(?m)^Version: ([\w.+-]+)$", text)
        source = re.search(r"(?m)^Source Code: (https://github\.com/FFmpeg/FFmpeg/commit/[a-f0-9]+)$", text)
        if not version or not source or "License: GPL v3" not in text:
            raise ValueError("Review the engine's license and corresponding source before adding this build")
        rows.append(dict(name="FFmpeg / ffprobe (optional)", version=version[1], license="GPL-3.0",
                         texts=["GPL-3.0-only.txt"], source=source[1],
                         sha256={name: digest(engine / "bin" / name) for name in ("ffmpeg.exe", "ffprobe.exe")}))
    for entry in rows:
        if not all((target / name).is_file() for name in entry["texts"]):
            raise ValueError("Missing required license")
    (target / "components.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print("License inventory:", len(rows), "components")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", required=True, type=Path)
    collect(parser.parse_args().bundle.resolve(strict=True))
