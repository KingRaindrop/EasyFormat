"""Build and independently verify the solid 7z Windows portable release."""
import argparse
from contextlib import ExitStack
import hashlib
import lzma
import os
from pathlib import Path
import stat
import subprocess
import tempfile

import py7zr


REQUIRED = {
    "EasyFormat.exe",
    "便携版使用说明.txt",
    "_internal/desktop_ui/assets/easyformat.ico",
    "_internal/PySide6/Qt6Core.dll",
    "_internal/PySide6/Qt6Gui.dll",
    "_internal/PySide6/Qt6Widgets.dll",
    "_internal/PySide6/Qt6Network.dll",
    "_internal/PySide6/Qt6Svg.dll",
    "_internal/PySide6/plugins/platforms/qwindows.dll",
    "_internal/PySide6/plugins/styles/qmodernwindowsstyle.dll",
    "_internal/PySide6/plugins/imageformats/qico.dll",
    "_internal/PySide6/translations/qtbase_zh_CN.qm",
    "_internal/desktop_ui/locales/languages.json",
    "_internal/desktop_ui/locales/en/main.json",
    "_internal/desktop_ui/locales/en/parameters.json",
    "_internal/desktop_ui/locales/en/desktop.json",
    "_internal/desktop_ui/locales/en/core.json",
    "_internal/desktop_ui/assets/easyformat.svg",
    "_internal/desktop_ui/locales/en/appearance.json",
    "_internal/desktop_ui/locales/en/diagnostics.json",
    "_internal/desktop_ui/locales/en/failures.json",
    "_internal/desktop_ui/locales/en/session.json",
    "_internal/desktop_ui/locales/en/updates.json",
    "_internal/desktop_ui/release.json",
    "_internal/CHANGELOG.md",
    "_internal/licenses/LICENSE",
    "_internal/licenses/THIRD_PARTY.md",
    "_internal/licenses/components.json",
}
ENGINES = ("engines/ffmpeg/bin/ffmpeg.exe", "engines/ffmpeg/bin/ffprobe.exe")
ENGINE_FILES = {*ENGINES, "engines/ffmpeg/LICENSE", "engines/ffmpeg/README.txt"}


def files_in(root):
    files = {}
    for path in root.rglob("*"):
        name = path.relative_to(root).as_posix()
        if path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(f"Unexpected link: {name}")
        if path.is_dir():
            continue
        if not path.is_file() or "__pycache__" in path.parts or path.suffix in {".pyc", ".log", ".tmp"}:
            raise ValueError(f"Unexpected release file: {name}")
        files[name] = path
    return files


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write_archive(stream, files):
    # Keep both ~100 MiB static builds contiguous and within one dictionary.
    # A BCJ transform would give shared code different absolute addresses.
    filters = [{"id": lzma.FILTER_LZMA2, "preset": 6, "dict_size": 128 << 20}]
    order = sorted(files, key=lambda name: (name not in ENGINES, files[name].suffix, name))
    with py7zr.SevenZipFile(stream, "w", filters=filters) as package:
        for name in order:
            package.write(files[name], arcname=f"EasyFormat/{name}")


def verify_archive(archive, files, scratch):
    expected = {f"EasyFormat/{name}": path.stat().st_size for name, path in files.items()}
    with py7zr.SevenZipFile(archive, "r") as package:
        members = package.list()
        if (len(members) != len(expected) or not package.archiveinfo().solid
                or any(not m.is_file or m.is_symlink for m in members)
                or {m.filename: m.uncompressed for m in members} != expected):
            raise ValueError("Unexpected archive entries, sizes or compression mode")

    # Verify compatibility with a second implementation, including Unicode paths.
    tar = Path(os.environ["SystemRoot"]) / "System32" / "tar.exe"
    subprocess.run([tar, "-xf", archive, "-C", scratch], check=True, stdin=subprocess.DEVNULL)
    extracted = files_in(scratch)
    if extracted.keys() != expected.keys():
        raise ValueError("Extracted file list differs from the build")
    for name, source in files.items():
        if sha256(extracted[f"EasyFormat/{name}"]) != sha256(source):
            raise ValueError(f"SHA-256 mismatch: {name}")


def pack(source, output, *, verify_only=False):
    source = source.resolve(strict=True)
    output = output.resolve()
    if output.suffix.lower() != ".7z" or output.is_relative_to(source):
        raise ValueError("Choose a .7z path outside the build folder")
    if not verify_only and output.exists():
        raise FileExistsError(output)
    files = files_in(source)
    required = REQUIRED | ENGINE_FILES if (source / "engines/ffmpeg").exists() else REQUIRED
    missing = required - files.keys()
    if missing:
        raise ValueError(f"Missing portable files: {sorted(missing)}")
    with tempfile.TemporaryDirectory(dir=output.parent, prefix="verify-") as folder, ExitStack() as cleanup:
        scratch = Path(folder) / "extracted"
        scratch.mkdir()
        archive = output
        if not verify_only:
            # A private TemporaryDirectory grants access only to its owner on Windows.
            # Create a sibling instead so the release inherits its destination's ACL.
            archive = output.with_name(Path(folder).name + ".7z")
            print(f"Compressing {len(files)} files...", flush=True)
            with archive.open("xb") as stream:
                cleanup.callback(archive.unlink, missing_ok=True)
                write_archive(stream, files)
        print("Extracting and comparing all SHA-256 digests...", flush=True)
        verify_archive(archive, files, scratch)
        if not verify_only:
            archive.rename(output)  # Windows refuses to overwrite a concurrent build.
            cleanup.pop_all()
    print(f"Verified {len(files)} files ({sum(p.stat().st_size for p in files.values()):,} bytes)")
    print(f"{output} ({output.stat().st_size:,} bytes)\nSHA-256 {sha256(output)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="EasyFormat directory containing EasyFormat.exe")
    parser.add_argument("output", type=Path, help="Path to the .7z release")
    parser.add_argument("--verify-only", action="store_true", help="Recheck a previously built package")
    args = parser.parse_args()
    pack(args.source, args.output, verify_only=args.verify_only)
