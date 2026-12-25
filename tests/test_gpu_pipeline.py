"""GPU surfaces, device-specific filters and failure containment."""
from __future__ import annotations

import os
import subprocess
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from format_core import (CoreError, MediaInfo, Plan, Request, Tools, build_argv, capabilities,
                         discover_tools, make_plan, probe, run_plan)
from format_core.gpu_pipeline import select_pipeline
from format_core.model import Event, OutputSpec, SourceStamp, Stream, TrackAction
from format_core.probe import parse_probe
from format_core.serialize import event_fields, stream_fields


SOURCE = Stream(5, "video", "h264", width=1920, height=1080, pix_fmt="yuv420p")
AUDIO = Stream(2, "audio", "aac", sample_rate=48000, channels=2)
MEDIA = MediaInfo(Path("source.mp4"), ("mp4",), (AUDIO, SOURCE), 10)
VIDEO = TrackAction(5, "video", "h264", "hevc", "hevc_nvenc", video_width=1280,
                    video_height=720, video_rate_mode="vbr", video_bitrate_kbps=2000)
SPEC = OutputSpec("mp4", "mp4", (TrackAction(2, "audio", "aac", "aac"), VIDEO), False)


def command(source=SOURCE, video=VIDEO):
    media = replace(MEDIA, streams=(AUDIO, source))
    spec = replace(SPEC, tracks=(SPEC.tracks[0], video))
    return build_argv(Tools(), media, spec, Path("output.mp4"))


class GpuRoutes(unittest.TestCase):
    def test_scoped_input_and_output_with_original_audio_for_all_backends(self):
        for backend, surface, scaler in (("nvenc", "cuda", "scale_cuda"),
                                         ("qsv", "qsv", "scale_qsv"), ("amf", "amf", "vpp_amf")):
            with self.subTest(backend=backend):
                video = replace(VIDEO, encoder="hevc_" + backend, video_fps=24)
                args = command(video=video)
                i = args.index("-i")
                inputs, outputs = args[:i], args[i+2:]
                self.assertEqual(inputs[inputs.index("-hwaccel:5")+1], surface)
                self.assertEqual(inputs[inputs.index("-hwaccel_output_format:5")+1], surface)
                self.assertIn("-protocol_whitelist", inputs)
                if backend == "qsv":
                    self.assertIn("qsv=hw:hw", inputs)
                    self.assertEqual(inputs[inputs.index("-hwaccel_device:5")+1], "hw")
                self.assertEqual(outputs[outputs.index("-pix_fmt:1")+1], surface)
                self.assertNotIn("-threads:5", inputs)
                self.assertEqual(outputs[outputs.index("-c:1")+1], video.encoder)
                self.assertEqual(outputs[outputs.index("-c:0")+1], "copy")
                self.assertEqual(outputs[outputs.index("-b:1")+1], "2000k")
                self.assertEqual(outputs[outputs.index("-tag:1")+1], "hvc1")
                chain = outputs[outputs.index("-filter:1")+1]
                self.assertTrue(chain.startswith("fps=24:eof_action=pass," + scaler))
                self.assertTrue(chain.endswith("setsar=1"))
                self.assertNotIn("hwdownload", chain)
                self.assertNotIn("pad", chain)

    def test_original_dimensions_need_no_filter_or_frame_transfer(self):
        args = command(video=replace(VIDEO, video_width=None, video_height=None))
        self.assertIn("-hwaccel:5", args)
        self.assertIn("-pix_fmt:1", args)
        self.assertNotIn("-filter:1", args)

    def test_explicit_square_pixel_match_preserves_gpu_and_optional_fps(self):
        for backend in ("nvenc", "qsv", "amf"):
            for width, height in ((1920, 1080), (3840, 2160)):
                with self.subTest(backend=backend, height=height):
                    src = replace(SOURCE, width=width, height=height, sample_aspect_ratio="1:1")
                    video = replace(VIDEO, encoder="hevc_" + backend, video_width=width, video_height=height)
                    args = command(src, video)
                    self.assertEqual(args, command(src, replace(video, video_width=None, video_height=None)))
                    self.assertIn("-hwaccel:5", args)
                    self.assertNotIn("-filter:1", args)
                    args = command(src, replace(video, video_fps=24))
                    self.assertEqual(args[args.index("-filter:1") + 1], "fps=24:eof_action=pass")

    def test_matching_size_still_requires_orientation_and_pixel_checks(self):
        for backend in ("nvenc", "qsv", "amf"):
            video = replace(VIDEO, encoder="hevc_" + backend, video_width=1920, video_height=1080)
            for sar in (None, "8:9"):
                with self.subTest(backend=backend, sar=sar):
                    args = command(replace(SOURCE, sample_aspect_ratio=sar), video)
                    self.assertIn("setsar=1", args[args.index("-filter:1") + 1])
            for change in (dict(display_transform=True), dict(width=1919), dict(height=1079)):
                with self.subTest(backend=backend, change=change):
                    src = replace(SOURCE, sample_aspect_ratio="1:1", **change)
                    args = command(src, replace(video, video_width=src.width, video_height=src.height))
                    self.assertNotIn("-hwaccel:5", args)
                    self.assertIn("setsar=1,pad=", args[args.index("-filter:1") + 1])

    def test_matching_size_keeps_verification_and_reports_fallback_filters(self):
        src = replace(SOURCE, sample_aspect_ratio="1:1")
        media = replace(MEDIA, streams=(AUDIO, src))
        video = replace(VIDEO, video_width=1920, video_height=1080)
        pipeline = select_pipeline(media, replace(SPEC, tracks=(SPEC.tracks[0], video)))
        self.assertEqual(pipeline.snapshot()["filters"], "无需滤镜")
        with self.assertRaises(CoreError) as err:
            pipeline.verify(video, replace(src, sample_aspect_ratio="4:3"))
        self.assertTrue(pipeline.can_retry(err.exception))
        self.assertEqual(pipeline.hybrid("test").snapshot()["filters"], "CPU 滤镜")

    def test_anamorphic_cuda_pad_has_even_offsets_and_final_square_sar(self):
        args = command(replace(SOURCE, width=720, height=480, sample_aspect_ratio="8:9"))
        chain = args[args.index("-filter:1")+1]
        self.assertEqual(chain, "scale_cuda=w=960:h=720:interp_algo=lanczos,"
                         "pad_cuda=1280:720:trunc((ow-iw)/4)*2:trunc((oh-ih)/4)*2:black,setsar=1")

    def test_unsupported_input_keeps_encoder_and_original_software_filters(self):
        cases = (dict(pix_fmt="yuv444p"), dict(codec="ffv1"), dict(field_order="tt"),
                 dict(display_transform=True), dict(width=None), dict(width=641),
                 dict(width=1440, color_range="pc"), dict(width=1440, pix_fmt="yuv420p10le"))
        for opts in cases:
            with self.subTest(opts=opts):
                args = command(replace(SOURCE, **opts))
                self.assertNotIn("-hwaccel:5", args)
                self.assertEqual(args[args.index("-c:1")+1], "hevc_nvenc")
                self.assertIn("setsar=1,pad=", args[args.index("-filter:1")+1])
        for backend in ("qsv", "amf"):
            args = command(replace(SOURCE, width=1440), replace(VIDEO, encoder="hevc_"+backend))
            self.assertNotIn("-hwaccel:5", args)
            self.assertIn("pad=", args[args.index("-filter:1")+1])

    def test_no_implicit_gpu_for_cpu_stream_copy_or_multiple_videos(self):
        for enc in ("libx265", None):
            args = command(video=replace(VIDEO, encoder=enc))
            self.assertNotIn("-hwaccel:5", args)
            self.assertNotIn("-pix_fmt:1", args)
        both = replace(SPEC, tracks=(VIDEO, replace(VIDEO, index=6)))
        self.assertEqual(select_pipeline(MEDIA, both).snapshot()["mode"], "hybrid")
        self.assertNotIn("gpu_pipeline", event_fields(Event("started", 0), {}))

    def test_probe_transforms_from_tag_and_matrix_even_without_rotation(self):
        for extra in ({"side_data_list": [{"side_data_type": "Display Matrix", "rotation": 0}]},
                      {"tags": {"ROTATE": "90"}}, {"side_data_list": [{"rotation": -90}]}):
            doc = {"streams": [{"index": 0, "codec_type": "video", **extra}]}
            self.assertTrue(parse_probe(doc, MEDIA.source).streams[0].display_transform)
        self.assertNotIn("display_transform", stream_fields(SOURCE))

    def test_bit_depth_and_aspect_ratio_guards(self):
        ten = replace(SOURCE, pix_fmt="yuv420p10le", codec="hevc")
        pipeline = select_pipeline(replace(MEDIA, streams=(AUDIO, ten)), SPEC)
        self.assertFalse(pipeline.reason)
        for depth, sar in (("yuv420p", "1:1"), ("yuv420p10le", "4:3")):
            result = replace(ten, pix_fmt=depth, sample_aspect_ratio=sar, width=1280, height=720)
            with self.assertRaises(CoreError) as cm:
                pipeline.verify(VIDEO, result)
            self.assertTrue(pipeline.can_retry(cm.exception))


class Recovery(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        src = self.root / "movie.mp4"
        src.write_bytes(b"input")
        self.media = replace(MEDIA, source=src, stamp=SourceStamp(5, src.stat().st_mtime_ns))
        self.actual = replace(MEDIA, streams=(AUDIO, replace(SOURCE, codec="hevc", width=1280, height=720)))
        self.plan = Plan(self.media, Request("transcode", "mp4", video_acceleration="nvenc"), (SPEC,))
        self.events, self.calls = [], []
        self.cancel = threading.Event()

    def run_fake(self, run):
        with patch("format_core.execute._run_ffmpeg", side_effect=run), patch("format_core.execute.probe", return_value=self.actual):
            return run_plan(self.plan, Tools(), self.root, on_event=self.events.append, cancel=self.cancel)

    def test_retry_once_then_keep_software_decode_across_bitrate_retries(self):
        spec = replace(SPEC, video_target_bytes=50000, tracks=(SPEC.tracks[0], replace(VIDEO, video_rate_mode="size")))
        self.plan = replace(self.plan, outputs=(spec,))

        def fake(args, cancel, progress):
            self.calls.append(args)
            path = Path(args[-1])
            self.assertFalse(path.exists())
            progress({"out_time_us": "100000"})
            if len(self.calls) == 1:
                path.write_bytes(b"incomplete")
                raise CoreError("FFMPEG_FAILED", "test", detail="No such filter: scale_cuda\nError opening output file movie.mp4")
            path.write_bytes(bytes(65000 if len(self.calls) == 2 else 48000))

        output, = self.run_fake(fake)
        self.assertEqual(output.stat().st_size, 48000)
        self.assertEqual(["-hwaccel:5" in a for a in self.calls], [True, False, False])
        self.assertTrue(all("hevc_nvenc" in a for a in self.calls))
        self.assertEqual(self.events[0].gpu_pipeline["mode"], "gpu")
        final = event_fields(self.events[-1], {})["gpu_pipeline"]
        self.assertEqual(final["mode"], "hybrid")
        self.assertIn("回退", final["reason"])
        self.assertEqual(sum(e.kind == "published" for e in self.events), 1)
        self.assertFalse(list(self.root.glob(".format-core-*")))

    def test_failure_in_software_retry_is_final_and_nothing_published(self):
        def fail(args, cancel, progress):
            self.calls.append(args)
            raise CoreError("FFMPEG_FAILED", "error", detail="CUDA error")

        with self.assertRaises(CoreError):
            self.run_fake(fail)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(list(self.root.iterdir()), [self.media.source])

    def test_mismatched_scale_retries_with_the_reviewed_encoder(self):
        def encode(args, cancel, progress):
            self.calls.append(args)
            Path(args[-1]).write_bytes(b"output")
        wrong = replace(self.actual, streams=(AUDIO, replace(self.actual.streams[1], width=1260)))
        with (patch("format_core.execute._run_ffmpeg", side_effect=encode),
              patch("format_core.execute.probe", side_effect=[wrong, self.actual])):
            run_plan(self.plan, Tools(), self.root, on_event=self.events.append)
        self.assertEqual(len(self.calls), 2)
        self.assertNotIn("-hwaccel:5", self.calls[1])
        self.assertIn("hevc_nvenc", self.calls[1])
        self.assertEqual(self.events[-1].gpu_pipeline["mode"], "hybrid")

    def test_mixed_video_encoders_are_reported_per_track(self):
        cpu = replace(VIDEO, encoder="libx265", index=3)
        spec = replace(SPEC, tracks=(cpu, VIDEO))
        route = select_pipeline(MEDIA, spec)
        self.assertEqual(route.snapshot()["mode"], "hybrid")
        self.assertIn("逐轨", route.snapshot()["summary"])

    def test_disk_errors_are_not_retried(self):
        def disk(args, cancel, progress):
            self.calls.append(args)
            raise CoreError("FFMPEG_FAILED", "disk", detail="CUDA: No space left on device")

        with self.assertRaises(CoreError):
            self.run_fake(disk)
        self.assertEqual(len(self.calls), 1)

    def test_cancellation_and_source_stamp_before_retry(self):
        for code in ("CANCELLED", "SOURCE_CHANGED"):
            self.calls.clear()
            self.cancel.clear()
            def fail(args, cancel, progress):
                self.calls.append(args)
                if code == "CANCELLED":
                    cancel.set()
                else:
                    self.media.source.write_bytes(b"changed")
                raise CoreError("FFMPEG_FAILED", "error", detail="CUDA failure")

            with self.assertRaises(CoreError) as cm:
                self.run_fake(fail)
            self.assertEqual(cm.exception.code, code)
            self.assertEqual(len(self.calls), 1)


class RealGpu(unittest.TestCase):
    def test_cuda_scaling_cadence_borders_and_copied_audio(self):
        try:
            tools = discover_tools(os.getenv("FORMAT_FACTORY_FFMPEG_DIR"))
        except CoreError as exc:
            self.skipTest(str(exc))
        caps = capabilities(tools)
        if "hevc_nvenc" not in caps.hardware_encoders or not {"libx264", "aac"} <= caps.encoders:
            self.skipTest("Requires NVENC, libx264 and AAC")

        def ff(*args):
            return subprocess.check_output([tools.ffmpeg, "-nostdin", "-v", "error", "-xerror",
                                            *map(str, args)], timeout=45)

        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "source.mp4"
            ff("-f", "lavfi", "-i", "color=white:s=640x360:r=30:d=1", "-f", "lavfi", "-i",
               "sine=sample_rate=48000:duration=1", "-c:v", "libx264", "-c:a", "aac", src)
            req = Request("transcode", "mp4", video_codec="hevc", video_acceleration="nvenc",
                          video_width=320, video_height=242, video_fps=24, video_rate_mode="quality")
            plan = make_plan(probe(src, tools), req, caps)
            seen = []
            output, = run_plan(plan, tools, on_event=seen.append)
            video = probe(output, tools).streams[0]
            self.assertEqual((video.width, video.height, video.nb_frames, video.sample_aspect_ratio),
                             (320, 242, 24, "1:1"))
            self.assertEqual(ff("-i", src, "-map", "0:a", "-c", "copy", "-f", "hash", "-"),
                             ff("-i", output, "-map", "0:a", "-c", "copy", "-f", "hash", "-"))
            frames = ff("-i", output, "-map", "0:v", "-pix_fmt", "gray", "-f", "rawvideo", "-")
            self.assertEqual(len(frames), 320 * 242 * 24)
            self.assertLess(frames[29 * 320 + 160], 30)
            self.assertGreater(frames[30 * 320 + 160], 220)
            self.assertGreater(frames[209 * 320 + 160], 220)
            self.assertLess(frames[210 * 320 + 160], 30)
            if seen[-1].gpu_pipeline["mode"] == "hybrid":
                self.skipTest("NVENC available but driver or filters lack the full CUDA path")
            self.assertEqual(seen[-1].gpu_pipeline["decoder"], "NVDEC")
            self.assertIn("补边", seen[-1].gpu_pipeline["summary"])
