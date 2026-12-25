"""CPU stream thread budgets, segmentation preflight and shared adapters."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from pydantic import ValidationError

from format_core import (Capabilities, CoreError, MediaInfo, Request, Tools, build_argv, capabilities,
                         cli, discover_tools, make_plan, probe, run_plan)
from format_core.hardware import VIDEO_ENCODERS
from format_core.model import SourceStamp, Stream
from format_core.scheduler import workload
from format_core.workbench import RequestPayload, WorkbenchService, serialize_plan
from format_core.video_execute import smaller_output


CAPS = Capabilities(frozenset({"mp4", "matroska", "mov", "webm", "gif", "mp3"}),
                    frozenset({"libmp3lame", "gif", "aac", "libopus", *VIDEO_ENCODERS.values()}))
VIDEO = Stream(5, "video", "h264", width=1280, height=720, avg_frame_rate=30, bit_rate=1_200_000)
AUDIO = Stream(2, "audio", "aac", sample_rate=48000, channels=2)
MEDIA = MediaInfo(Path("clip.mp4"), ("mp4",), (AUDIO, VIDEO), duration=10, stamp=SourceStamp(2_000_000, 5))
CPU = Request("transcode", "mp4", video_acceleration="cpu", video_rate_mode="smart")


class CpuOptionsTests(unittest.TestCase):
    def test_bounds_including_strict_json(self):
        for name, lo, hi in (("video_threads", 1, 64), ("video_segments", 2, 8)):
            for n in (lo, hi):
                payload = RequestPayload(mode="transcode", target="mp4", **{name: n})
                plan = make_plan(MEDIA, WorkbenchService._to_request(payload), CAPS)
                self.assertTrue(plan.ready, plan.issues)
                self.assertEqual(getattr(plan.outputs[0].tracks[1], name), n)
                self.assertIsNone(getattr(plan.outputs[0].tracks[0], name))
            for n in (lo - 1, hi + 1, True, "4", 4.0):
                with self.subTest(name=name, n=n):
                    with self.assertRaises(ValidationError):
                        RequestPayload(mode="transcode", target="mp4", **{name: n})
                    plan = make_plan(MEDIA, replace(CPU, **{name: n}), CAPS)
                    self.assertFalse(plan.outputs)
                    self.assertIn("INVALID_" + name.upper(), [i.code for i in plan.issues])

    def test_cpu_video_only(self):
        for req in (Request("remux", "mp4"), Request("extract"), Request("transcode", "mp3"),
                    Request("transcode", "gif"), *(replace(CPU, video_acceleration=b)
                                                  for b in ("auto", "nvenc", "qsv", "amf"))):
            for key in ("video_threads", "video_segments"):
                plan = make_plan(MEDIA, replace(req, **{key: 2}), CAPS)
                self.assertIn("INVALID_OPTION", [i.code for i in plan.issues])
                self.assertFalse(plan.outputs)

    def test_segment_preflight(self):
        request = replace(CPU, video_segments=4)
        multi = replace(MEDIA, streams=(VIDEO, replace(VIDEO, index=6)))
        for media, req, code in (
            (MEDIA, replace(request, video_threads=3), "INVALID_VIDEO_THREADS"),
            (MEDIA, replace(request, video_fps=24), "INVALID_VIDEO_FPS"),
            (replace(MEDIA, duration=None), request, "UNKNOWN_VIDEO_DURATION"),
            (multi, request, "INVALID_VIDEO_SEGMENTS"),
            (replace(MEDIA, streams=(replace(VIDEO, nb_frames=3),)), request, "INVALID_VIDEO_SEGMENTS"),
        ):
            with self.subTest(code=code):
                plan = make_plan(media, req, CAPS)
                self.assertFalse(plan.outputs)
                self.assertIn(code, [i.code for i in plan.issues])
        self.assertTrue(make_plan(multi, replace(request, indices=(6,), video_threads=4), CAPS).ready)
        self.assertTrue(make_plan(multi, replace(CPU, video_threads=4, video_fps=24), CAPS).ready)
        mkv = replace(request, target="mkv")
        limited = replace(CAPS, muxers=frozenset({"matroska"}))
        self.assertIn("MISSING_MUXER", [i.code for i in make_plan(MEDIA, mkv, limited).issues])
        self.assertTrue(make_plan(MEDIA, replace(mkv, video_segments=None), limited).ready)

    def test_cli_and_workbench_confirm_the_same_plan(self):
        fingerprints = set()
        for threads, segments in ((None, None), (7, None), (7, 2), (8, 2)):
            argv = ["plan", "clip.mp4", "--mode", "transcode", "--target", "mp4", "--video-acceleration", "cpu"]
            fields = {}
            for name, value in (("video_threads", threads), ("video_segments", segments)):
                if value is not None:
                    argv.extend(["--" + name.replace("_", "-"), str(value)])
                    fields[name] = value
            req = replace(CPU, video_threads=threads, video_segments=segments)
            result = serialize_plan(make_plan(MEDIA, req, CAPS))
            with (patch.object(cli, "discover_tools", return_value=Tools()),
                  patch.object(cli, "capabilities", return_value=CAPS),
                  patch.object(cli, "probe", return_value=MEDIA),
                  patch.object(cli, "_emit") as emit):
                self.assertEqual(cli.main(argv), 0)
            self.assertEqual(result["plan_id"], emit.call_args.args[0]["plan_id"])
            fingerprints.add(result["plan_id"])
            audio, video = result["outputs"][0]["tracks"]
            for data in (result["request"], video, audio):
                options = {k: data[k] for k in ("video_threads", "video_segments") if k in data}
                self.assertEqual(options, {} if data is audio else fields)
        self.assertEqual(len(fingerprints), 4)

    def test_thread_flag_targets_output_video_only(self):
        for codec in ("h264", "av1", "vp9"):
            for budget in (None, 1, 16, 64):
                req = replace(CPU, video_codec=codec, video_threads=budget)
                spec, = make_plan(MEDIA, req, CAPS).outputs
                args = build_argv(Tools(), MEDIA, spec, Path("out.mp4"))
                self.assertEqual([a for a in args if a.startswith("-threads")],
                                 ["-threads:1"] if budget else [])
                if budget:
                    pos = args.index("-threads:1")
                    self.assertGreater(pos, args.index("-i"))
                    self.assertEqual(args[pos + 1], str(budget))

    def test_x265_caps_both_frame_threads_and_worker_pool_without_overwriting_cbr(self):
        for budget in (None, 1, 2, 4, 14, 64):
            req = replace(CPU, video_codec="hevc", video_threads=budget, video_rate_mode="cbr",
                          video_bitrate_kbps=1200)
            spec, = make_plan(MEDIA, req, CAPS).outputs
            args = build_argv(Tools(), MEDIA, spec, Path("out.mp4"))
            self.assertEqual(args.count("-x265-params:1"), 1)
            opts = dict(s.split("=") for s in args[args.index("-x265-params:1") + 1].split(":"))
            self.assertEqual(opts["strict-cbr"], "1")
            if budget is None:
                self.assertNotIn("pools", opts)
                self.assertNotIn("-threads:1", args)
            else:
                frames = int(args[args.index("-threads:1") + 1])
                pool = 0 if opts["pools"] == "none" else int(opts["pools"])
                self.assertEqual(frames + pool, budget)
                self.assertTrue(1 <= frames < 16)

    def test_retries_retain_segment_budget_and_admission_is_exclusive(self):
        request = replace(CPU, video_segments=3, video_threads=8)
        self.assertEqual(workload("clip.mp4", request, CAPS).kind, "exclusive")
        self.assertEqual(workload("clip.mp4", replace(request, video_segments=None), CAPS).kind, "video")
        spec, = make_plan(MEDIA, request, CAPS).outputs
        retry = smaller_output(spec, MEDIA, 2_500_000)
        self.assertLess(retry.tracks[1].video_bitrate_kbps, spec.tracks[1].video_bitrate_kbps)
        self.assertEqual((retry.tracks[1].video_threads, retry.tracks[1].video_segments), (8, 3))


class CpuEncodingSample(unittest.TestCase):
    def test_uneven_hevc_budget_keeps_every_segment_decodable(self):
        # A 3/2 thread split can toggle x265 wavefront coding between segments.
        # A packet count alone would miss the incompatible picture headers.
        try:
            tools = discover_tools()
            caps = capabilities(tools, probe_hardware=False)
        except CoreError as exc:
            self.skipTest(str(exc))
        if not {"libx264", "libx265"} <= caps.encoders or not {"mp4", "framemd5"} <= caps.muxers:
            self.skipTest("requires x264, x265, MP4 and framemd5")

        def ff(*args):
            result = subprocess.run([tools.ffmpeg, "-nostdin", "-v", "error", "-xerror", *map(str, args)],
                                    capture_output=True, check=True, timeout=30)
            # Some decoders log invalid picture headers but return zero.
            self.assertFalse(result.stderr.strip(), result.stderr[-512:])
            return result.stdout

        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "input.mp4"
            ff("-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30:duration=1.1", "-c:v", "libx264", src)
            req = replace(CPU, video_threads=5, video_segments=2, video_codec="hevc",
                          video_rate_mode="quality", video_preset="fast")
            output, = run_plan(make_plan(probe(src, tools), req, caps), tools)
            decoded = ff("-i", output, "-map", "0:v", "-fps_mode:v", "passthrough", "-f", "framemd5", "-")
            self.assertEqual(sum(not line.startswith(b"#") for line in decoded.splitlines()), 33)
