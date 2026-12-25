"""Build a deterministic, offline EasyFormat source release from the project root.

The release list is intentionally explicit. Review changed artwork and new
source files before updating it. Reports identify a rule and the location in
a known source file only. No raw matches or local paths are printed.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys
import unicodedata
from urllib.parse import unquote
import zipfile

ROOT = Path(__file__).absolute().parents[1]
# Do not glob source directories. Personal notes, test captures, credentials
# and build trees must stay out even when they have a familiar extension.
LAYOUT = {
    ".": """
        .gitignore CHANGELOG.md LICENSE README.md README.en.md THIRD_PARTY.md desktop_app.py
        requirements-desktop.txt requirements-release.txt
    """,
    "desktop_ui": """
        __init__.py accents.py appearance.py controller.py details.py diagnostics.py encoding.py
        failures.py i18n.py maintenance.py motion.py recovery.py release.json resources.py session.py
        settings.py theme.py tracks.py updates.py video.py widgets.py window.py
    """,
    "desktop_ui/assets": "easyformat.ico easyformat.png easyformat.svg",
    "desktop_ui/locales": "languages.json",
    "desktop_ui/locales/en": """
        appearance.json core.json desktop.json diagnostics.json failures.json main.json parameters.json
        session.json updates.json
    """,
    "format_core": """
        __init__.py __main__.py audio.py checkpoints.py child_job.py cli.py cpu_auto.py
        desktop_instance.py doc_core.py engines.py execute.py explorer_menu.py gpu_pipeline.py
        hardware.py image_core.py live_cpu.py media_verify.py model.py mp4_append.py mp4_audio.py
        mp4_flat.py mp4_fragments.py mp4_timeline.py output.py planner.py probe.py recycle.py
        resource_job.py resume.py scheduler.py segments.py serialize.py video.py video_execute.py
        video_sink.py winload.py workbench.py worker_cpu.py
    """,
    "tests": """
        bench_fixed_threads.py bench_queue.py bench_video.py hardware_matrix.py soak_video.py
        test_accents.py test_audio_options.py test_auto_options.py test_cli.py test_core_translation.py
        test_cpu_auto.py test_cpu_options.py test_desktop_controller.py test_desktop_imports.py
        test_desktop_instance.py test_diagnostics.py test_doc_and_engines.py test_execute.py
        test_explorer_menu.py test_failure_hints.py test_gpu_pipeline.py test_hardware_encoding.py
        test_i18n.py test_image_and_anim.py test_installer_menu.py test_live_cpu.py
        test_media_integration.py test_media_verify.py test_mp4_append.py test_mp4_audio.py
        test_mp4_flat.py test_mp4_fragments.py test_mp4_timeline.py test_native_archive.py
        test_output_options.py test_planner.py test_probe.py test_real_tracks.py test_recycle.py
        test_release_notices.py test_resource_job.py test_resource_policy.py test_resume_cleanup.py
        test_resume_conversion.py test_resume_store.py test_scheduler.py test_segments.py
        test_session.py test_size_feedback.py test_source_metadata.py test_source_package.py
        test_tuning_transport.py test_updates.py test_video_budget.py test_video_codec_plans.py
        test_video_execute_options.py test_video_sink.py test_window_updates.py test_workbench.py
        test_worker_cpu.py ui_accents_smoke.py ui_bulk_smoke.py ui_language_smoke.py ui_motion_smoke.py
        ui_native_smoke.py ui_preview_perf.py ui_release_smoke.py ui_resources_smoke.py
        ui_resume_smoke.py ui_session_smoke.py ui_source_folder_smoke.py ui_tuning_smoke.py
        ui_video_options.py verify_video.py video_metrics.py workbench_perf.py
    """,
    "tools": "build_format_catalog.py",
    "examples": "preview.py",
    "docs": """
        component-sources-171.md desktop-performance.md fixed-thread-171.md format-catalog.csv
        format-guide.md guide.md hardware-171.json hardware-171.md localization.md performance-140.json
        queue-benchmark.json release-171.md video-performance-150.json video-performance-160.json
        video-performance-170.json windows-release-171.md
    """,
    "docs/catalog-src": "image.psv media.psv other.psv",
    "docs/readme": """
        banner.svg
        en-budget.png en-limits.png en-palette.png en-queue-night.png en-queue.png
        zh-budget.png zh-limits.png zh-palette.png zh-queue-night.png zh-queue.png
    """,
    "scripts": """
        EasyFormat.spec build-icon.py build-installer.ps1 build-native.ps1 check-native-icon.py
        check-native-state.ps1 collect-licenses.py fetch-component-sources.py pack-native.py
        pack-dependencies.py pack-source.py packaging.md test-installer.ps1 test-native-formats.py test-native-package.ps1
        test-release-migration.py test-release-vm.ps1 windows-release.ps1 便携版使用说明.txt
    """,
    "scripts/installer": "EasyFormat.iss art.py cleanup.iss explorer.iss messages.iss tools.iss wizard.iss",
    "licenses": "GPL-3.0-only.txt LGPL-3.0-only.txt",
    ".github/ISSUE_TEMPLATE": "bug_report.yml",
}
SOURCES = tuple(sorted((PurePosixPath(folder) / name).as_posix()
                       for folder, names in LAYOUT.items() for name in names.split()))
# Only reviewed icons and screenshots may enter the archive. Even a metadata
# change requires another review of the file and its visible contents.
REVIEWED_IMAGES = {
    "desktop_ui/assets/easyformat.ico": "a30a2d5ba21524915b2974c7aa20a159c7d33051da70b2b13e39a8d31d56312d",
    "desktop_ui/assets/easyformat.png": "fd5294064e0a6e6b322325921fe4d9d40cb2149b33969cbe67798ed6c2bdeb89",
    "docs/readme/en-budget.png": "57717bab4321dfd0c096fc7b6e8d171a0d8d8a31cd2e3175a6317ec97fed614b",
    "docs/readme/en-limits.png": "6795c4bb4cf20f8bd71f6de6a5fc79af6cbaa03e85edd6005c766508de9aac6e",
    "docs/readme/en-palette.png": "c5069b895babfee0eff717bae1e3c5b5096b3930686602424c2091eca0d0b604",
    "docs/readme/en-queue-night.png": "ef40bc59d244751a455e24895c5cb024760aad2385e3a36d1f71b2f1498c3eb9",
    "docs/readme/en-queue.png": "90e823f8a89006f9bc33f643f47c17e01e7442485e3607b5c94401c5d6e05135",
    "docs/readme/zh-budget.png": "19a1b5d41e22121b877848c5b7140b0477a636dce257bf8e9b16c3f54d659241",
    "docs/readme/zh-limits.png": "0563bd13669851f43352f5d2b1ec83c5c4348f8872ddb581af2fdbbb2b2cb5b7",
    "docs/readme/zh-palette.png": "fee8283177be975c181b3ce1b9b8025ee60f6529b5cdb307fce8ed2587acfe1f",
    "docs/readme/zh-queue-night.png": "2334d37cb53bb2be09ac30a3eff5c3393026ab113d9b93c09ed92c086d0e9046",
    "docs/readme/zh-queue.png": "0a1c1e845501db339180fbe3ca9153964c53592d70666e048cdfd37ceb2dca33",
}
MAX_FILE = 2 * 1024**2

# Only these synthetic fixture paths are exempt in their own tests. The
# remainder of each line still goes through every check.
TEST_PATHS = {
    "tests/test_diagnostics.py": (
        "/".join(("C:", "Users", "secret-user", "video.mp4?key=private")),
        "/".join(("C:", "Users", "secret-user", "desktop_ui", "window.py")),
    ),
    "tests/test_probe.py": ("file:" + "///fake.mp4", "//" + "server/share/a.mp4", "//" + "?/UNC/server/share/a.mp4"),
    "tests/test_recycle.py": ("//" + "server/share/foo.mp4",),
    "tests/test_updates.py": ("file:" + "///ignore",),
    "tests/test_workbench.py": ("//" + "remote/share/out", "//" + "remote/share/media.mkv", "//" + "./COM1"),
}
PATH_RISK = re.compile(
    r"(?i)/(?:users|home|documents and settings|appdata|downloads|desktop|onedrive|private/var|var/folders|"
    r"mnt/[a-z]/users|\.ssh|\.aws|\.codex|桌面|下载)/|file:/{1,3}(?=[\w.])|(?<![:\w/])/{2,}[\w.-]+/[\w.-]+"
    r"|//\?/unc/[\w-]|(?:^|[\s'\x22])/(?:tmp|root|private/tmp)/|\bS-1-5-21-(?:\d+-){3}\d+"
    r"|[a-z]:/+(?:temp|documents|pictures|videos|personal|private|work|workspace|projects|repos|programdata)/"
)
CREDENTIAL = re.compile(
    r"(?i)-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----|\b(?:gh[pousr]_|github_pat_|sk-|xox[baprs]-)[\w-]{14,}"
    r"|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|\beyJ[\w-]{10,}\.[\w-]{8,}\.[\w-]{8,}"
    r"|\b(?:bearer|authorization\W+basic)\s+[\w+/=.~-]{12,}|(?:https?|ssh|ftp)://[^/\s]+@"
    r"|https?://[^\s]+[?&](?:token|sig|secret|key)=[^\s&]{4,}"
    r"|\s--?(?:password|token|secret|api-key)\s+[\w+/=~-]{4,}"
    r"|(?-i:\b(?:[A-Z_]+_)?(?:TOKEN|SECRET|PAT)\s*=\s*[a-zA-Z0-9_+/=~-]{5,})"
    r"|(?:^|[^\w])(?:secret|(?:[\w-]+[_-])?(?:api[_-]?key|access[_-]?key|password|passwd|secret[_-]?key|"
    r"auth[_-]?token|access[_-]?token|private[_-]?key|client[_-]?secret|github[_-]?token))"
    r"['\x22]?\s*[:=]\s*['\x22]?[^\s'$\x22{}<>;,]{3,}"
    r"|\btoken['\x22]?\s*[:=]\s*['\x22][a-z0-9_+/.=-]{8,}"
)
LOCAL_METADATA = re.compile(
    r"(?i)(?:^|[^\w])(?:computername|machine_guid|machine_name|host_name|hostname|userprofile|username|"
    r"serial_number|device_id)['\x22]?\s*[:=]\s*['\x22]?[a-z0-9_.-]{3,}(?![a-z0-9_.(-])"
    r"|[\w.%+-]+@[\w.-]+\.(?!dll\b)[a-z]{2,}\b"
)


# Public benchmarks can describe a workload without identifying the host.
BENCHMARK_HOST = re.compile(
    r'(?i)"(?:cpu|gpu|nvidia_driver|logical_cpus|logical_cores|logical_processors|cpu_percent)"\s*:\s*(?:"[^"]+"|\d)'
    r"|\b(?:RTX|GTX|RX)\s*\d{3,4}\b|\b(?:Intel\s+Core|AMD\s+Ryzen)\s+[\w-]+"
    r"|\bWindows[- ](?:10|11)\.\d+\.\d{4,}|\b\d+\s+logical processors\b"
)


class ReleaseError(Exception):
    """Only use fixed messages, allowlisted source names and line numbers."""


def check_content(name: str, data: bytes) -> None:
    if name in REVIEWED_IMAGES:
        if hashlib.sha256(data).hexdigest() != REVIEWED_IMAGES[name]:
            raise ReleaseError(f"{name}: unreviewed image")
        return
    try:
        text = data.decode("utf-8-sig")
    except UnicodeError:
        raise ReleaseError(f"{name}: expected UTF-8") from None
    if "\0" in text:
        raise ReleaseError(f"{name}: binary data")
    for number, line in enumerate(text.splitlines(), 1):
        line = unicodedata.normalize("NFKC", unquote(line))
        if (name.startswith("docs/") or name.startswith("README")) and BENCHMARK_HOST.search(line):
            raise ReleaseError(f"{name}:{number}: possible benchmark host information")
        path = re.sub(r"(?i)https?://[^\s\x22'<>)]*", "", line)
        path = re.sub(r"(?i)\\(?:x|u00)(?:5c|2f)", "/", path).replace("\\", "/")
        # Match Python and JSON escapes without destroying a leading UNC pair.
        path = re.sub(r"(?<=[\w:])//(?=[\w.])", "/", path)
        for fixture in TEST_PATHS.get(name, ()):
            path = path.replace(fixture, "")
        for pattern, value, reason in ((PATH_RISK, path, "local path"),
                                       (CREDENTIAL, line, "credential"),
                                       (LOCAL_METADATA, line, "host metadata")):
            if pattern.search(value):
                raise ReleaseError(f"{name}:{number}: possible {reason}")


def plain(path: Path, *, folder=False) -> os.stat_result:
    item = path.lstat()
    check = stat.S_ISDIR if folder else stat.S_ISREG
    if (not check(item.st_mode) or getattr(item, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or (not folder and item.st_nlink != 1)):
        raise ReleaseError("Unexpected link or file type")
    return item


def check_parents(root: Path, directory: Path) -> None:
    plain(root, folder=True)
    node = root
    for part in directory.relative_to(root).parts:
        if part in ("", ".", ".."):
            raise ReleaseError("Invalid directory")
        node /= part
        plain(node, folder=True)


def snapshot(root: Path) -> dict[str, bytes]:
    """Never reread a file after its content has passed the privacy scan."""
    result = {}
    for name in SOURCES:
        path = root / name
        try:
            check_parents(root, path.parent)
            before = plain(path)
            if before.st_size > MAX_FILE:
                raise ReleaseError("Oversized source")
            with path.open("rb") as stream:
                if not os.path.samestat(before, os.fstat(stream.fileno())):
                    raise ReleaseError("Source identity changed")
                data = stream.read(MAX_FILE + 1)
            after = plain(path)
            if (not os.path.samestat(before, after) or before.st_size != len(data)
                    or before.st_mtime_ns != after.st_mtime_ns):
                raise ReleaseError("Source changed during read")
        except (OSError, ReleaseError):
            raise ReleaseError(f"{name}: missing, unsafe or changed source file") from None
        check_content(name, data)
        result[name] = data
    return result


def source_zip(files: dict[str, bytes]) -> bytes:
    try:
        version = json.loads(files["desktop_ui/release.json"])["version"]
        if not re.fullmatch(r"\d{1,5}\.\d{1,5}\.\d{1,5}", version, re.ASCII):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise ReleaseError("Invalid release version") from None
    prefix = f"EasyFormat-{version}/"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name in SOURCES:
            entry = zipfile.ZipInfo(prefix + name)  # fixed timestamp, no owner information
            entry.create_system = 3
            entry.external_attr = (stat.S_IFREG | 0o644) << 16
            archive.writestr(entry, files[name], compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    with zipfile.ZipFile(buffer) as archive:
        if archive.namelist() != [prefix + name for name in SOURCES]:
            raise ReleaseError("Invalid ZIP manifest")
        for name in SOURCES:
            if archive.read(prefix + name) != files[name]:
                raise ReleaseError("Source verification failed")
    return buffer.getvalue()


def pack(root: Path, output: Path | None) -> tuple[int, str]:
    data = source_zip(snapshot(root))
    if output is not None:
        destination = root / output
        if (not destination.is_relative_to(root) or destination.suffix.lower() != ".zip"
                or not re.fullmatch(r"[A-Za-z0-9_.-]+", destination.name)):
            raise ReleaseError("Choose a new ZIP file inside the project")
        check_parents(root, destination.parent)
        # No unverified bytes reach disk, no overwrite even if another build
        # has just published to this location.
        with destination.open("xb") as stream:
            stream.write(data)
    return len(data), hashlib.sha256(data).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--output", type=Path, help="New ZIP inside an existing project directory")
    action.add_argument("--check", action="store_true", help="Review the archive in memory without writing")
    args = parser.parse_args()
    try:
        if Path.cwd() != ROOT:
            raise ReleaseError("Run from the project root")
        size, digest = pack(ROOT, args.output)
    except ReleaseError as exc:
        print(f"Source package rejected. {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError, zipfile.BadZipFile):
        print("Source package failed. Check files, output permissions and available space.", file=sys.stderr)
        return 1
    print(f"Verified {len(SOURCES)} files, {size} bytes, SHA-256 {digest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
