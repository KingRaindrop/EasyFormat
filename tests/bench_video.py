"""Benchmark a single long video on Windows, using an isolated output directory.

Run from the current tree with -m tests.bench_video. --source is a trusted
checkout containing format_core, not a path to the input video. No previous
outputs are accepted. Use a new --output folder for every repetition.

CPU percentages use all logical CPUs and the same run_plan interval for the
parent, children and role breakdown. Windows I/O includes files, pipes and
progress messages during run_plan, excluding setup and the run.json report.
The parent working set peak is since process start. FFmpeg and role peaks
are the largest individual process peaks, never sums of overlapping peaks.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from time import perf_counter

from tests.bench_queue import process_metrics
from tests.video_metrics import VideoMetrics, cpu_percent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--source", type=Path, default=Path.cwd())
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--engine", choices=("cpu", "nvenc", "qsv", "amf"), required=True)
    parser.add_argument("--threads", type=int, default=14)
    parser.add_argument("--adaptive", action="store_true", help="Use live CPU scheduling")
    parser.add_argument("--smart", action="store_true", help="Use desktop smart size control")
    args = parser.parse_args()
    if args.adaptive and args.engine != "cpu":
        parser.error("--adaptive requires --engine cpu")
    root = args.source.resolve(strict=True)
    sys.path.insert(0, str(root))
    import format_core as core

    assert Path(core.__file__).resolve().parent == root / "format_core"
    tools = core.discover_tools()
    gpu = args.engine != "cpu"
    caps = core.capabilities(tools, probe_hardware=gpu)
    media = core.probe(args.input, tools)
    req = core.Request("transcode", "mp4", video_acceleration=args.engine, video_codec="h264",
                       video_threads=None if gpu or args.adaptive else args.threads,
                       video_cpu_auto=True if args.adaptive else None,
                       video_rate_mode="smart" if args.smart else "quality",
                       video_quality=None if args.smart else 23, video_preset="balanced")
    plan = core.make_plan(media, req, caps)
    assert plan.ready, plan.issues
    video, audio = plan.outputs[0].tracks
    assert video.encoder == ("h264_" + args.engine if gpu else "libx264")
    assert audio.kind == "audio" and not audio.encoder
    dest = args.output.resolve()
    dest.mkdir(parents=True, exist_ok=False)
    final = None
    changes = []
    last = -1

    def update(event):
        nonlocal last, final
        final = event
        choice = event.cpu_choice
        if choice:
            state = {k: choice.get(k) for k in ("threads", "segments", "adjustments", "measured_fps",
                                                 "fps_trials", "fps_rollbacks", "fps_trial_active")}
            if not changes or state != changes[-1]["choice"]:
                changes.append({"at_seconds": round(perf_counter() - started, 3), "choice": state})
        pct = int(100 * (event.fraction or 0))
        if pct // 10 > last:
            last = pct // 10
            print(f"{pct}% {perf_counter()-started:.2f}s", flush=True)

    print(video.encoder, media.streams[0].width, media.streams[0].height, media.duration, flush=True)
    with VideoMetrics() as monitor:
        before = process_metrics()
        started = perf_counter()
        product, = core.run_plan(plan, tools, dest, on_event=update)
        elapsed = perf_counter() - started
        after = process_metrics()
    logical_cpus = os.cpu_count() or 1
    elapsed_ms = round(elapsed * 1000, 4)
    children = monitor.report(elapsed_ms=elapsed_ms, logical_cpus=logical_cpus)
    assert final is not None and final.kind == "published" and final.path == product
    if gpu:
        assert final.gpu_pipeline["mode"] == "gpu", final.gpu_pipeline
    assert all(row["returncode"] == 0 for row in children["processes"])
    assert not (final.resume or {}).get("reused")
    parent = {key: round(after[key] - before[key], 3) for key in before if key != "peak_working_set_bytes"}
    total = {key: round(value + children["total"][key], 3) for key, value in parent.items()}
    parent["peak_working_set_bytes"] = after["peak_working_set_bytes"]
    for group in (parent, total):
        group["cpu_percent"] = cpu_percent(group["cpu_ms"], elapsed_ms, logical_cpus)
    ffmpeg_peak = max((group["peak_working_set_bytes"] for name, group in children["by_executable"].items()
                       if name.removesuffix(".exe") == "ffmpeg"), default=0)
    row = dict(seconds=round(elapsed, 4), elapsed_ms=elapsed_ms, logical_cpus=logical_cpus,
               ffmpeg_peak_working_set_bytes=ffmpeg_peak,
               duration=media.duration, width=media.streams[0].width,
               height=media.streams[0].height, source_bytes=args.input.stat().st_size,
               output_bytes=product.stat().st_size, encoder=video.encoder,
               threads=req.video_threads, pipeline=final.gpu_pipeline, resume=final.resume,
               mode=req.video_rate_mode, adaptive=args.adaptive, cpu_decisions=changes,
               parent=parent, children=children, total=total)
    (dest / "run.json").write_text(json.dumps(row, ensure_ascii=False, indent=2), encoding="utf-8")
    print(row["seconds"], total, row["resume"], flush=True)


if __name__ == "__main__":
    main()
