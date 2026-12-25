"""Windows hardware and constrained-process acceptance test.

Run from the project root with python -B -m tests.hardware_matrix.
Only synthetic silent video is used. The JSON contains no paths, host/device
identifiers, process IDs, driver diagnostics or raw command lines.
"""
from __future__ import annotations

import argparse
import ctypes as ct
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from time import perf_counter
from unittest.mock import patch

from format_core import CoreError, Request, capabilities, discover_tools, execute, make_plan, probe, run_plan
from format_core.child_job import WindowsJob, _Limits
from format_core.hardware import HARDWARE_ENCODERS, device_args, hardware_args

ROOT = Path(__file__).resolve().parents[1]
BUNDLED = ROOT / "releases/native/EasyFormat/engines/ffmpeg/bin"
FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)
MIB = 1024**2
LIMIT = 512 * MIB
SURFACES = {"nvenc": "cuda", "qsv": "qsv", "amf": "amf"}
SCALERS = {"nvenc": "scale_cuda", "qsv": "scale_qsv", "amf": "vpp_amf"}


def ffmpeg(tools, *args, timeout=30):
    return subprocess.run([tools.ffmpeg, "-nostdin", "-hide_banner", "-v", "error", "-xerror", "-n", *args],
                          stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, creationflags=FLAGS)


def skipped_reason(tools, encoder):
    """Retry one individual encoder, storing only a coarse allowlisted failure category."""
    try:
        trial = ffmpeg(tools, *device_args([encoder]), "-f", "lavfi", "-i",
                       "color=s=640x480:r=30,format=nv12", "-frames:v", "2", "-c:0", encoder,
                       *hardware_args(encoder, 0), "-progress", "pipe:1", "-f", "null", "-", timeout=5)
    except subprocess.TimeoutExpired:
        return "probe_timeout"
    diagnostic = trial.stderr.lower()
    if b"amfrt64.dll" in diagnostic or b"nvcuda.dll" in diagnostic or b"nvencodeapi64.dll" in diagnostic:
        return "runtime_library_unavailable"
    if b"init_hw_device" in diagnostic or b"device creation failed" in diagnostic:
        return "device_initialization_failed"
    if not trial.returncode and b"frame=2" in trial.stdout.splitlines():
        return "inconsistent_detection"
    return "trial_encode_failed"


def value(args, name):
    return args[args.index(name) + 1] if name in args else None


def convert(tools, media, caps, root, backend, codec, resize=False):
    """Check both the launched FFmpeg arguments and the final reported pipeline."""
    cpu = backend == "cpu"
    encoder = "libx264" if cpu else HARDWARE_ENCODERS[backend][codec]
    row = {"encoder": encoder, "resize": resize, "status": "failed"}
    try:
        req = Request("transcode", "mp4", video_codec=codec, video_acceleration=backend,
                      video_rate_mode="quality", video_quality=23, video_preset="balanced",
                      video_cpu_auto=True if cpu else None,
                      video_width=960 if resize else None, video_height=540 if resize else None)
        plan = make_plan(media, req, caps)
        if not plan.ready or plan.outputs[0].tracks[0].encoder != encoder:
            return dict(row, reason="plan_mismatch")
        events = []
        child_job = execute.ChildJob

        def register(proc):
            if cpu:
                row["encoder_logical_cpu_count"] = affinity(int(proc._handle)).bit_count()
            return child_job(proc)

        # Delegate every call unchanged, retaining arguments in memory only.
        with (patch.object(execute, "ChildJob", register),
              patch.object(execute, "_run_ffmpeg", wraps=execute._run_ffmpeg) as launched):
            start = perf_counter()
            out, = run_plan(plan, tools, root / (encoder + ("-scaled" if resize else "")), on_event=events.append)
            row["elapsed_ms"] = round((perf_counter() - start) * 1000)
        row["launches"] = launched.call_count
        if launched.call_count != 1 or not events or events[-1].kind != "published":
            return dict(row, reason="retry_or_incomplete")
        argv = launched.call_args.args[0]
        before, after = argv[:argv.index("-i")], argv[argv.index("-i") + 2:]
        pipeline = events[-1].gpu_pipeline or {}
        if value(after, "-c:0") != encoder:
            return dict(row, reason="encoder_changed")
        if cpu:
            if pipeline or "-hwaccel:0" in before:
                return dict(row, reason="unexpected_acceleration")
            row["threads"] = int(value(after, "-threads:0") or "0")
        else:
            surface = SURFACES[backend]
            if (pipeline.get("mode") != "gpu" or pipeline.get("encoder") != backend.upper()
                    or value(before, "-hwaccel:0") != surface
                    or value(before, "-hwaccel_output_format:0") != surface
                    or value(after, "-pix_fmt:0") != surface):
                return dict(row, reason="gpu_path_changed")
            if resize and SCALERS[backend] + "=" not in (value(after, "-filter:0") or ""):
                return dict(row, reason="scaler_changed")
            row["surface"] = surface
            if resize:
                row["scaler"] = SCALERS[backend]
        product = probe(out, tools)
        video, = product.streams
        expected = (960, 540) if resize else (1280, 720)
        if (video.kind != "video" or video.codec != codec or (video.width, video.height) != expected
                or abs((product.duration or 0) - 4) > 0.05):
            return dict(row, reason="metadata_mismatch")
        decoded = ffmpeg(tools, "-threads:v", "2", "-protocol_whitelist", "file", "-i", str(out),
                         "-map", "0:v:0", "-fps_mode", "passthrough", "-progress", "pipe:1", "-f", "null", "-")
        frames = re.findall(rb"^frame=\s*(\d+)", decoded.stdout, re.MULTILINE)
        if (decoded.returncode or b"progress=end" not in decoded.stdout.splitlines()
                or not frames or int(frames[-1]) != 120):
            return dict(row, reason="decode_or_frame_count")
        return dict(row, status="passed", frames=120, bytes=out.stat().st_size)
    except CoreError as error:
        return dict(row, reason=error.code)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return dict(row, reason="test_or_tool_error")


def matrix(tools, worker):
    with tempfile.TemporaryDirectory(prefix=".hardware-matrix-", dir=ROOT) as folder, \
            patch.dict(os.environ, CUDA_CACHE_PATH=folder):
        root = Path(folder)
        src = root / "synthetic.mp4"
        source = ffmpeg(tools, "-f", "lavfi", "-i", "testsrc2=s=1280x720:r=30:d=4",
                        "-an", "-c:v", "libx264", "-threads:v", "2", "-preset", "veryfast",
                        "-pix_fmt", "yuv420p", "-g", "30", str(src))
        if source.returncode:
            return {"status": "failed", "reason": "fixture_encode_failed"}
        media = probe(src, tools)
        caps = capabilities(tools, probe_hardware=not worker)
        if worker:
            row = convert(tools, media, caps, root, "cpu", "h264")
            row["logical_cpu_count"] = affinity().bit_count()
            if row["status"] == "passed" and (row["logical_cpu_count"] != 2
                                              or row["encoder_logical_cpu_count"] != 2
                                              or not 1 <= row["threads"] <= 2):
                row.update(status="failed", reason="affinity_or_thread_budget_mismatch")
            return row

        report = {}
        for backend, codecs in HARDWARE_ENCODERS.items():
            compiled = [enc for enc in codecs.values() if enc in caps.encoders]
            available = [enc for enc in compiled if enc in caps.hardware_encoders]
            trials, reasons, refused = [], {}, []
            for codec, encoder in codecs.items():
                if encoder in available:
                    trials.append(convert(tools, media, caps, root, backend, codec))
                    if codec == "h264":
                        trials.append(convert(tools, media, caps, root, backend, codec, True))
                else:
                    reasons[encoder] = skipped_reason(tools, encoder) if encoder in compiled else "not_compiled"
                    req = Request("transcode", "mp4", video_codec=codec, video_acceleration=backend)
                    plan = make_plan(media, req, caps)
                    if not plan.ready and any(issue.code == "MISSING_ENCODER" for issue in plan.issues):
                        refused.append(encoder)
            status = "passed" if trials else "unavailable"
            if (any(t["status"] != "passed" for t in trials) or "inconsistent_detection" in reasons.values()
                    or set(refused) != set(reasons)):
                status = "failed"
            report[backend] = dict(compiled=compiled, runtime=available, skipped=reasons,
                                   forced_choice_rejected=refused, trials=trials, status=status)
        return report


def affinity(handle=-1):
    kernel = ct.WinDLL("kernel32", winmode=0x800, use_last_error=True)
    allowed, system = ct.c_size_t(), ct.c_size_t()
    if not kernel.GetProcessAffinityMask(ct.c_void_p(handle), ct.byref(allowed), ct.byref(system)):
        raise ct.WinError(ct.get_last_error())
    return allowed.value


def constrained(tools):
    """Only this new Python child and its descendants enter the private Windows job."""
    if os.name != "nt":
        return {"status": "unavailable", "reason": "windows_job_required"}
    job = proc = None
    try:
        allowed = affinity()
        if allowed.bit_count() < 2:
            return {"status": "unavailable", "reason": "insufficient_cpus"}
        first = allowed & -allowed
        remaining = allowed ^ first
        limits = _Limits()
        limits.basic.flags = 0x2000 | 0x200 | 0x10  # kill on close, job memory, affinity
        limits.basic.affinity = first | (remaining & -remaining)
        limits.memory_limits_and_peaks[1] = LIMIT
        job = WindowsJob()
        job._set(9, limits)  # JobObjectExtendedLimitInformation
        proc = subprocess.Popen([sys.executable, "-B", "-m", "tests.hardware_matrix",
                                 "--worker", "--tools", str(Path(tools.ffmpeg).parent)],
                                cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                creationflags=FLAGS)
        # Worker waits on stdin until these limits are applied. Child processes
        # created afterwards inherit them, including the real FFmpeg encoder.
        job.assign(proc)
        raw, _ = proc.communicate(b"1", timeout=90)
        if proc.returncode:
            return {"status": "failed", "reason": "child_error"}
        result = json.loads(raw)
        info = _Limits()
        if not job.kernel.QueryInformationJobObject(job.handle, 9, ct.byref(info), ct.sizeof(info), None):
            raise ct.WinError(ct.get_last_error())
        cap, peak = info.memory_limits_and_peaks[1], info.memory_limits_and_peaks[3]
        result.update(commit_limit_bytes=cap, peak_job_commit_bytes=peak)
        if (info.basic.flags & limits.basic.flags != limits.basic.flags or cap != LIMIT or not 0 < peak <= cap
                or info.basic.affinity != limits.basic.affinity):
            result.update(status="failed", reason="job_limits_unverified")
        return result
    except (AttributeError, OSError, ValueError, subprocess.TimeoutExpired):
        return {"status": "failed", "reason": "constrained_run_error"}
    finally:
        if job is not None:
            job.close()
        if proc is not None:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            proc.stdin.close()
            proc.stdout.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tools", type=Path, help="Directory containing ffmpeg and ffprobe")
    parser.add_argument("--report", type=Path, help="New JSON report file (never overwrites)")
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker and sys.stdin.buffer.read(1) != b"1":
        return 2
    try:
        tools = discover_tools(args.tools or (BUNDLED if BUNDLED.is_dir() else None))
        result = matrix(tools, args.worker)
    except (CoreError, subprocess.TimeoutExpired, OSError):
        result = {"status": "failed", "reason": "tools_or_fixture_unavailable"}
    if not args.worker and "status" not in result:
        result["constrained"] = constrained(tools)
        result["fixture"] = "testsrc2 H.264 1280x720 30fps 4s 120 frames, no audio"
        result["platform"] = "Windows" if os.name == "nt" else "other"
        version = ffmpeg(tools, "-version")
        match = re.search(rb"ffmpeg version (\d+(?:\.\d+){1,3})", version.stdout)
        result["ffmpeg_version"] = match[1].decode() if match else None
    output = json.dumps(result, indent=2, sort_keys=True)
    if args.report and not args.worker:
        try:
            with args.report.open("x", encoding="utf8", newline="\n") as file:
                file.write(output + "\n")
        except OSError:
            print("Choose a new writable report file.", file=sys.stderr)
            return 2
    print(output)
    return int(result.get("status") == "failed" or any(
        isinstance(v, dict) and v.get("status") == "failed" for v in result.values()))


if __name__ == "__main__":
    sys.exit(main())
