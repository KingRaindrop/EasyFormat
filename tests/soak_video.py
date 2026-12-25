"""Real, paced FFmpeg jobs through the desktop service. No UI, user input or network.

The first encode crosses the default two-hour watchdog. Subsequent short jobs
exercise service reuse. -readrate is injected only into this test process so
the workload is disk-bounded. The watchdog and encoding path are unmodified.
"""
import argparse
import ctypes
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
from unittest.mock import patch

from format_core import discover_tools, execute, probe, workbench
from tests.bench_queue import process_metrics


def awake():
    # Do not count Windows suspension as successful conversion time.
    if os.name == "nt":
        ticks = ctypes.c_uint64()
        if not ctypes.windll.kernel32.QueryUnbiasedInterruptTime(ctypes.byref(ticks)):
            raise ctypes.WinError()
        return ticks.value / 10_000_000
    return time.monotonic()


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def fixture(tools, path, length, long):
    source = ("smptebars=size=320x180:rate=12:duration=%s,scroll=horizontal=0.004" if long
              else "testsrc=size=640x360:rate=12:duration=%s,format=yuv420p") % length
    subprocess.run([tools.ffmpeg, "-nostdin", "-v", "error", "-xerror", "-n", "-filter_threads", "1",
                    "-f", "lavfi", "-i", source, "-an", "-c:v", "libx264", "-threads", "2",
                    "-preset", "veryfast", "-crf", "26", str(path)], check=True, timeout=600,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def measure(report, target, quick):
    tools = discover_tools()
    service = workbench.create_workbench(initial_tools_dir=str(Path(tools.ffmpeg).parent))
    state = {"state": "preparing", "started_utc": stamp(), "pid": os.getpid(), "test": "smoke" if quick else "soak",
             "watchdog_seconds": workbench._JOB_TIMEOUT, "target_seconds": target,
             "completed": 0, "completed_frames": 0, "encoding_seconds": 0, "output_bytes": 0,
             "longest_job_seconds": 0, "progress_events": 0, "max_progress_gap_seconds": 0,
             "code_sha256": {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                             for p in sorted(Path(workbench.__file__).parent.glob("*.py"))}}
    report.mkdir(parents=True, exist_ok=False)
    status = report / "status.json"

    def checkpoint():
        state.update(updated_utc=stamp(), parent=process_metrics())
        temp = status.with_suffix(".tmp")
        temp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf8")
        os.replace(temp, status)

    checkpoint()
    try:
        with tempfile.TemporaryDirectory(dir=report) as scratch, (report / "jobs.jsonl").open("x", encoding="utf8") as log:
            folder = Path(scratch)
            dest = folder / "out"
            dest.mkdir()
            original = execute.build_argv
            while state["encoding_seconds"] < target:
                if shutil.disk_usage(folder).free < 1_000_000_000:
                    raise RuntimeError("Insufficient free space")
                first = not state["completed"]
                rate = 1 if first else 2
                duration = (5 if first else 6) if quick else (7350 if first else 180)
                source = folder / ("long.mp4" if first else "short.mp4")
                if not source.exists():
                    fixture(tools, source, duration, first)
                request = dict(mode="transcode", target="mp4", video_codec="h264", video_acceleration="cpu",
                               video_threads=2, video_preset="balanced", video_rate_mode="quality",
                               video_quality=27, video_fps=12)
                payload = workbench.PlanPayload(path=str(source), request=request)
                preview = service.build_plan(payload)
                if not preview.get("ok") or not preview["plan"]["ready"]:
                    raise RuntimeError(str(preview.get("error") or preview["plan"]["issues"]))
                item = dict(item_id="soak", path=str(source), request=request, expect_plan=preview["plan"]["plan_id"])
                batch = workbench.StartJobPayload(items=[item], out_dir=str(dest))
                start = None

                def paced(*args, **kwargs):
                    nonlocal start
                    argv = original(*args, **kwargs)
                    i = argv.index("-i")
                    argv[i:i] = ["-readrate", str(rate), "-threads:v", "2", "-filter_threads", "1"]
                    start = awake()
                    return argv

                state.update(state="running", media_seconds=duration, readrate=rate, fraction=0)
                last_tick = last_progress = awake()
                checkpoint()
                results = []
                cursor = 0
                with patch.object(execute, "build_argv", paced):
                    key = service.start_job(batch)["job_id"]
                    job = service.find_job(key)
                    try:
                        while True:
                            job.finished.wait(0.5)
                            rows, done = service.snapshot_job(key, cursor, consume=True)
                            now = awake()
                            for cursor, row in rows:
                                if row["type"] == "result":
                                    results.append(row)
                                event = row.get("event", {})
                                if event.get("kind") == "progress" and (event.get("fraction") or 0) > state["fraction"]:
                                    state["progress_events"] += 1
                                    state["fraction"] = round(event["fraction"], 7)
                                    state["max_progress_gap_seconds"] = round(max(
                                        state["max_progress_gap_seconds"], now - last_progress), 3)
                                    last_progress = now
                            if done:
                                break
                            if (report / "STOP").exists():
                                raise InterruptedError("stop requested")
                            if now - last_progress > 120:
                                raise TimeoutError("no advancing media timestamp in 120 s")
                            if now - last_tick >= (2 if quick else 30):
                                state["active_seconds"] = round(now - start, 3) if start else 0
                                checkpoint()
                                last_tick = now
                    finally:
                        if not job.finished.is_set():
                            service.cancel_job(key)
                            job.finished.wait(30)
                if len(results) != 1 or not results[0]["ok"] or not start:
                    raise RuntimeError(str(results))
                seconds = round(awake() - start, 3)
                output, = dest.glob("*.mp4")
                actual = probe(output, tools)
                if actual.streams[0].nb_frames != duration * 12 or abs(actual.duration - duration) > 0.1:
                    raise ValueError("duration or frame count changed")
                if first and not quick and seconds <= workbench._JOB_TIMEOUT:
                    raise RuntimeError("long job did not cross watchdog threshold")
                size = output.stat().st_size
                state["completed"] += 1
                state["completed_frames"] += duration * 12
                state["encoding_seconds"] = round(state["encoding_seconds"] + seconds, 3)
                state["output_bytes"] += size
                state["longest_job_seconds"] = max(state["longest_job_seconds"], seconds)
                state.update(fraction=1, active_seconds=0)
                log.write(json.dumps(dict(utc=stamp(), seconds=seconds, bytes=size, frames=duration*12)) + "\n")
                log.flush()
                output.unlink()
                checkpoint()
        state.update(state="passed", finished_utc=stamp())
    except BaseException as exc:
        state.update(state="stopped" if isinstance(exc, InterruptedError) else "failed", error=str(exc)[:500])
        raise
    finally:
        checkpoint()
        print(state["state"], state["completed"], state["encoding_seconds"], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--hours", type=int, default=8, choices=range(8, 25))
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()
    measure(args.report.resolve(), 7 if args.smoke else args.hours * 3600, args.smoke)
