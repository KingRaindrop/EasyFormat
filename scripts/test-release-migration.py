"""Exercise the actual bundled conversion core, without launching Qt or using app data.

Run under the builder's Python with -B -I. test-installer.ps1 validates the installed
manifest first. Only pass a trusted locally built EasyFormat folder and SHA-256.
"""
import argparse
import hashlib
import importlib.abc
import importlib.util
import subprocess
import sys
import threading
from pathlib import Path

from PyInstaller.archive.readers import CArchiveReader


class BundledCore(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def __init__(self, exe, expected):
        with exe.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != expected.lower():
                raise ValueError("Expected a verified EasyFormat build")
        self.pyz = CArchiveReader(str(exe)).open_embedded_archive("PYZ.pyz")

    def find_spec(self, fullname, path=None, target=None):
        if fullname == "format_core" or fullname.startswith("format_core."):
            if fullname not in self.pyz.toc:
                raise ImportError(f"Missing packaged module {fullname}")
            return importlib.util.spec_from_loader(fullname, self, is_package=fullname == "format_core")

    def exec_module(self, module):
        exec(self.pyz.extract(module.__name__), module.__dict__)


def run(*args):
    return subprocess.check_output(list(map(str, args)), stdin=subprocess.DEVNULL,
                                   creationflags=subprocess.CREATE_NO_WINDOW, timeout=90).strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=("save", "resume"))
    parser.add_argument("app", type=Path)
    parser.add_argument("sha256")
    parser.add_argument("scratch", type=Path)
    parser.add_argument("--resume-source", action="store_true", help="Check current source before packaging")
    args = parser.parse_args()
    if not sys.flags.isolated or sys.flags.optimize or "format_core" in sys.modules:
        raise RuntimeError("Use the build Python with -I -B and assertions enabled")
    exe = args.app.resolve(strict=True) / "EasyFormat.exe"
    if args.resume_source:
        if args.step != "resume":
            parser.error("Only resume can use the current source")
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    else:
        sys.meta_path.insert(0, BundledCore(exe, args.sha256))
    import format_core as core

    if not args.resume_source and not isinstance(core.__loader__, BundledCore):
        raise RuntimeError("Did not import the actual released code")
    output = args.scratch.resolve()
    src = output / "fixture.mp4"
    bin_dir = exe.parent / "engines" / "ffmpeg" / "bin"
    ffmpeg = bin_dir / "ffmpeg.exe"
    ffprobe = bin_dir / "ffprobe.exe"
    tools = core.Tools(str(ffmpeg), str(ffprobe))
    if args.step == "save":
        output.mkdir()
        run(ffmpeg, "-nostdin", "-v", "error", "-n", "-f", "lavfi", "-i", "testsrc2=s=160x96:r=30:d=63",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=63", "-pix_fmt", "yuv420p",
            "-c:v", "libx264", "-threads:v", "2", "-preset", "ultrafast", "-g", "120", "-bf", "2",
            "-c:a", "aac", src)
    caps = core.capabilities(tools, probe_hardware=False)
    media = core.probe(src, tools)
    for encoder in ("h264", "hevc"):
        folder = output / encoder
        stop = threading.Event()
        events = []

        def update(event):
            events.append(event)
            if args.step == "save" and (event.resume or {}).get("saved") == 1:
                stop.set()

        req = core.Request("transcode", "mp4", video_acceleration="cpu", video_codec=encoder,
                           video_rate_mode="quality", video_quality=21, video_threads=3, video_preset="fast")
        plan = core.make_plan(media, req, caps)
        assert plan.ready, plan.issues
        try:
            result, = core.run_plan(plan, tools, folder, cancel=stop, on_event=update)
        except core.CoreError as err:
            if args.step != "save" or err.code != "CANCELLED":
                raise
            cache = folder / ".easyformat-resume"
            assert events[-1].resume["saved"] == 1 and not list(folder.glob("*.mp4"))
            partial, = cache.glob("*.efmp4" if encoder == "h264" else "*.mp4")
            print(encoder, "checkpoint bytes", partial.stat().st_size, flush=True)
            continue
        assert args.step == "resume" and events[-1].kind == "published"
        assert events[-1].resume["reused"] == 1, events[-1].resume
        assert list(folder.iterdir()) == [result], "Unexpected residual checkpoint"
        frames = run(ffprobe, "-v", "error", "-select_streams", "v:0", "-count_frames",
                     "-show_entries", "stream=nb_read_frames", "-of", "csv=p=0", result)
        assert frames == b"1890", frames
        hashes = [run(ffmpeg, "-nostdin", "-v", "error", "-xerror", "-i", path, "-map", "0:a:0",
                      "-c:a", "copy", "-f", "hash", "-hash", "sha256", "-") for path in (src, result)]
        assert hashes[0] == hashes[1] and hashes[0].startswith(b"SHA256=")
        print(encoder, "reused 1 part, 1890 decoded frames, original AAC, clean cache", flush=True)


if __name__ == "__main__":
    main()
