"""Small Windows CPU probe, forced serial checkpoints on a short 4K synthetic clip.

Run with python -B -m tests.bench_fixed_threads. Uses the project's FFmpeg,
NVENC to create the input, libx264 for all measurements and no user files.
Simulates both RAM decisions, overriding the serial duration gate to cover
two parts without encoding a minute of video each time.
"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import tempfile
import threading
from time import perf_counter
from unittest.mock import patch

from format_core import CoreError, Request, capabilities, discover_tools, make_plan, probe, run_plan
from format_core import segments
from format_core.winload import Load
from tests.bench_queue import process_metrics
from tests.verify_video import audio, decode, timeline, video_stream
from tests.video_metrics import VideoMetrics


def benchmark(folder: Path):
    src = folder / "input.mp4"
    tools = discover_tools()
    subprocess.run([tools.ffmpeg, "-v", "error", "-nostdin", "-xerror", "-f", "lavfi",
                    "-i", "testsrc2=s=3840x2160:r=30:d=8", "-f", "lavfi",
                    "-i", "anullsrc=r=48000:cl=stereo:d=8", "-pix_fmt", "yuv420p",
                    "-c:v", "h264_nvenc", "-preset", "p4", "-rc", "vbr", "-cq", "20",
                    "-b:v", "0", "-g", "120", "-bf", "3", "-c:a", "aac", str(src)],
                   check=True, env=dict(os.environ, CUDA_CACHE_PATH=str(folder / "driver-cache")))
    request = Request("transcode", "mp4", video_acceleration="cpu", video_codec="h264",
                      video_threads=14, video_rate_mode="quality", video_quality=23,
                      video_preset="balanced")
    plan = make_plan(probe(src, tools), request, capabilities(tools, probe_hardware=False))
    assert plan.ready, plan.issues
    events = []
    outputs = []

    def pressure(queue):
        load = Load(memory=80 if queue == 5 else 50, free_bytes=8 * 1024**3)
        return patch.object(segments.LoadMeter, "sample", return_value=load)

    for i, queue in enumerate([8, 5, 5, 8]):
        dest = folder / f"run-{i}"
        events.clear()
        with pressure(queue), VideoMetrics() as monitor:
            before = process_metrics()
            started = perf_counter()
            path, = run_plan(plan, tools, dest, on_event=events.append)
            elapsed = perf_counter() - started
            parent = process_metrics()["cpu_ms"] - before["cpu_ms"]
        rows = monitor.report()["processes"]
        encoders = [p for p in rows if p["role"] == "encode"]
        assert len(encoders) == 2 and len(rows) == 3 and events[-1].kind == "published"
        assert events[-1].resume["total"] == 2 and not events[-1].resume["reused"]
        print(f"sync={queue}, seconds={elapsed:.4f}, cpu_s={(sum(p['cpu_ms'] for p in rows)+parent)/1000:.3f}, "
              f"peak_MB={max(p['peak_working_set_bytes'] for p in encoders)/1e6:.2f}", flush=True)
        outputs.append(path)

    stop = threading.Event()
    dest = folder / "resume"

    def pause(e):
        if (e.resume or {}).get("saved") == 1:
            stop.set()

    with pressure(8):
        try:
            run_plan(plan, tools, dest, on_event=pause, cancel=stop)
        except CoreError as error:
            assert error.code == "CANCELLED"
        else:
            raise AssertionError("Expected an interrupted checkpoint")
    with pressure(5):
        path, = run_plan(plan, tools, dest, on_event=events.append)
    assert events[-1].resume["reused"] == 1
    outputs.append(path)
    expected = timeline(src, 240)
    source_aac = audio(src)
    stream = video_stream(outputs[0])
    for file in outputs:
        assert timeline(file, 240) == expected and audio(file) == source_aac
        assert video_stream(file) == stream
    print(f"240 frames, confirmed PTS, AAC, one resumed part. AVC SHA256 {stream}", flush=True)
    print("Decoded YUV SHA256", decode(outputs[0], 240)[1])


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="fixed171-", dir="releases") as temp:
        with patch.object(segments, "serial_units", return_value=2):
            benchmark(Path(temp).resolve())
