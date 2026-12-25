"""Compare complete MP4 files and decoded 8-bit YUV420 frames outside timed runs.

The 30 fps fixture has one H.264 and one AAC stream. Compare pixels between
products of the same encoder and size, not against the lossy transcode input.
"""
from __future__ import annotations

import argparse
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import re
import subprocess


def sha(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def ffmpeg(path, *options):
    return subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-protocol_whitelist", "file",
         "-i", str(path), *options], stdin=subprocess.DEVNULL, capture_output=True, check=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=1800)


def audio(path):
    return ffmpeg(path, "-map", "0:a:0", "-c:a", "copy", "-f", "hash", "-hash", "sha256",
                  "pipe:1").stdout.decode().strip()


def timeline(path, frames):
    info = json.loads(subprocess.check_output(
        ["ffprobe", "-v", "error", "-protocol_whitelist", "file", "-show_entries",
         "stream=index,codec_name,width,height,avg_frame_rate,time_base,start_pts,duration_ts:"
         "packet=stream_index,pts,flags:packet_side_data=", "-of", "json", "-i", str(path)],
        stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=1800))
    video, sound = info["streams"]
    assert video["codec_name"] == "h264" and sound["codec_name"] == "aac"
    assert Fraction(video["avg_frame_rate"]) == 30
    # Packet order may differ from presentation order for B frames. Exact
    # integer ticks avoid rounding and allow different MP4 track timescales.
    packets = [p for p in info["packets"] if p["stream_index"] == video["index"]]
    assert len(packets) == frames and all(not set(p["flags"]) & {"D", "C"} for p in packets)
    tick = Fraction(video["time_base"])
    assert video["duration_ts"] * tick == Fraction(frames, 30)
    for i, pts in enumerate(sorted(p["pts"] for p in packets)):
        assert (pts - video["start_pts"]) * tick == Fraction(i, 30), f"Unexpected PTS at frame {i}"
    timing = {}
    for name, stream in (("video", video), ("audio", sound)):
        scale = Fraction(stream["time_base"])
        timing[name + "_start_time"] = stream["start_pts"] * scale
        timing[name + "_duration"] = stream["duration_ts"] * scale
    return (video["width"], video["height"]), timing


def video_stream(path):
    # The container carries per-job recovery headers. Normalize AVC to Annex B
    # with its parameter sets so identical bitstreams share one raw decode.
    # Packet timing, dimensions and audio are still checked on each file.
    digest = ffmpeg(path, "-map", "0:v:0", "-c:v", "copy", "-bsf:v", "h264_mp4toannexb",
                    "-f", "hash", "-hash", "sha256", "pipe:1").stdout.strip()
    assert re.fullmatch(rb"SHA256=[0-9a-f]{64}", digest)
    return digest.decode("ascii").split("=")[1]


def decode(path, frames):
    # The hash muxer consumes raw frames inside FFmpeg. Only a digest and
    # textual progress cross the pipes, regardless of resolution or duration.
    result = ffmpeg(path, "-map", "0:v:0", "-fps_mode", "passthrough", "-c:v", "rawvideo",
                    "-pix_fmt", "yuv420p", "-progress", "pipe:2", "-nostats",
                    "-f", "hash", "-hash", "sha256", "pipe:1")
    digest = re.fullmatch(rb"SHA256=([0-9a-f]{64})", result.stdout.strip())
    assert digest and b"progress=end" in result.stderr.splitlines(), "Incomplete FFmpeg hash or progress"
    count = [int(line[6:]) for line in result.stderr.splitlines() if line.startswith(b"frame=")][-1]
    assert count == frames, count
    return count, digest[1].decode("ascii")


def compare(source, runs, frames):
    source_size, source_timing = timeline(source, frames)
    aac = audio(source)
    assert re.fullmatch(r"SHA256=[0-9a-f]{64}", aac)
    result = dict(source_sha256=sha(source), audio=aac, runs={})
    decoded = {}
    verified = {}
    groups = {}
    for out in runs:
        row = json.loads((out / "run.json").read_text(encoding="utf-8"))
        file, = out.glob("*.mp4")
        assert source_size == (row["width"], row["height"])
        product = sha(file)
        if product not in verified:
            size, timing = timeline(file, frames)
            assert size == source_size
            for key, expected in source_timing.items():
                assert timing[key] == expected, (out.name, key, timing[key], expected)
            assert audio(file) == aac, f"{out.name}: AAC payload mismatch"
            avc = video_stream(file)
            if avc not in decoded:
                print(out.name, "decoding AVC", avc, flush=True)
                decoded[avc] = decode(file, frames)
            verified[product] = (avc, timing)
        avc, timing = verified[product]
        count, pixels = decoded[avc]
        row.update(sha256=product, annexb_sha256=avc, decoded_frames=count, decoded_sha256=pixels, audio_matches=True,
                   source={k: float(v) for k, v in source_timing.items()},
                   product={k: float(v) for k, v in timing.items()},
                   audio_timing_matches=True, video_timing_matches=True)
        groups.setdefault((row["encoder"], source_size), []).append(row)
        assert out.name not in result["runs"], "Use distinct benchmark directory names"
        result["runs"][out.name] = row
        print(out.name, product, "frames", count, "pixels", pixels, "audio and PTS OK", flush=True)
    for group in groups.values():
        matches = len({row["decoded_sha256"] for row in group}) == 1 if len(group) > 1 else None
        for row in group:
            row["decoded_group_matches"] = matches
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, help="source MP4, also accepted as the first positional path")
    parser.add_argument("runs", nargs="+", type=Path)
    parser.add_argument("--frames", type=int, default=9000)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    source = args.source or args.runs.pop(0)
    if not args.runs or args.frames <= 0:
        parser.error("supply at least one run directory and a positive frame count")
    data = compare(source, args.runs, args.frames)
    args.report.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
