"""Produce a standalone, version-matched source companion for the external-tools build.

Offline only. Read the pinned list from our downloader, never glob an
untrusted directory and never unpack, import or execute dependency code.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import runpy
import stat
from zipfile import ZipFile, ZipInfo, ZIP_STORED

ROOT = Path(__file__).resolve().parents[1]
FETCH = runpy.run_path(str(ROOT / "scripts/fetch-component-sources.py"))
VERSION = json.loads((ROOT / "desktop_ui/release.json").read_text("utf-8"))["version"]
PREFIX = f"EasyFormat-{VERSION}-dependencies/"


def plain(path):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or path.resolve(strict=True) != path):
        raise ValueError("Expected a regular standalone source file")
    return info


def entries(folder):
    data = {"release": VERSION, "archives": []}
    for item in FETCH["ARCHIVES"]:
        path = folder / item.filename
        if path.parent != folder or path.name != item.filename:
            raise ValueError("Invalid component name")
        before = plain(path)
        row = FETCH["verify"](item, path)
        if not os.path.samestat(before, plain(path)):
            raise ValueError("Changed component")
        data["archives"].append(row)
    manifest = folder / "manifest.json"
    if plain(manifest).st_size > 1_000_000 or json.loads(manifest.read_text("utf-8")) != data:
        raise ValueError("Manifest mismatch")
    return data


def build(folder, output):
    data = entries(folder)
    if output.suffix.lower() != ".zip" or output.parent.resolve(strict=True) != output.parent:
        raise ValueError("Expected a new local ZIP")
    with output.open("xb") as stream, ZipFile(stream, "w", compression=ZIP_STORED) as archive:
        archive.writestr(ZipInfo(PREFIX + "manifest.json"), json.dumps(data, indent=2) + "\n")
        for item in data["archives"]:
            path = folder / item["filename"]
            with path.open("rb") as source, archive.open(ZipInfo(PREFIX + path.name), "w") as dest:
                if not os.path.samestat(os.fstat(source.fileno()), plain(path)):
                    raise ValueError("Source changed")
                digest = sha256()
                while chunk := source.read(1024 * 1024):
                    digest.update(chunk)
                    dest.write(chunk)
                if digest.hexdigest() != item["sha256"]:
                    raise ValueError("Source changed while archiving")
    with ZipFile(output) as check:
        if check.testzip() or len(check.namelist()) != len(data["archives"]) + 1:
            raise ValueError("Archive verification failed")
    print("Verified", len(data["archives"]), "upstream source archives")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    build(FETCH["DEST"], args.output.absolute())
