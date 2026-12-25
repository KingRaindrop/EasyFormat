"""Video controls remain output-scoped, verified and safe across size retries."""
from __future__ import annotations

import subprocess
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from format_core import (CoreError, MediaInfo, Plan, Request, Tools, build_argv, capabilities,
                         discover_tools, make_plan, probe, run_plan)
from format_core.execute import verify_output
from format_core.hardware import HARDWARE_ENCODERS, VIDEO_ENCODERS
from format_core.model import OutputSpec, SourceStamp, Stream, TrackAction
from format_core.video_execute import smaller_output, video_args


class VideoArguments(unittest.TestCase):
    @patch("format_core.execute.os.process_cpu_count", create=True)
    def test_limit_is_scoped_to_high_resolution_h264_input_before_nvenc(self, cores):
        source = Stream(7, "video", "h264", width=3840, height=2160)
        other = Stream(2, "video", "h264", width=640, height=360)
        target = TrackAction(7, "video", "h264", "hevc", "hevc_nvenc")

        def args(stream=source, encoder=target.encoder):
            media = MediaInfo(Path("in.mp4"), ("mp4",), (other, stream))
            tracks = (replace(target, index=2), replace(target, encoder=encoder, input_codec=stream.codec))
            spec = OutputSpec("mp4", "mp4", tracks, False)
            return build_argv(Tools(), media, spec, Path("out.mp4"))

        cores.return_value = 14
        for stream in (source, replace(source, width=1080, height=1920)):
            argv = args(stream)
            self.assertEqual([a for a in argv if a.startswith("-threads")], ["-threads:7"])
            pos = argv.index("-threads:7")
            self.assertLess(pos, argv.index("-i"))
            self.assertEqual(argv[pos + 1], "8")
        for stream in (replace(source, codec="hevc"), replace(source, width=None),
                       replace(source, width=1280, height=720)):
            self.assertNotIn("-threads:7", args(stream))
        for encoder in (None, "libx265", "hevc_qsv", "hevc_amf"):
            self.assertNotIn("-threads:7", args(encoder=encoder))
        for count in (None, 4, 8):
            cores.return_value = count
            self.assertNotIn("-threads:7", args())

    def test_stream_indices_and_verification(self):
        media = MediaInfo(Path("input.mp4"), ("mp4",), (Stream(3, "audio", "aac"), Stream(5, "video", "vp9")))
        video = TrackAction(5, "video", "vp9", "hevc", "hevc_nvenc", video_rate_mode="source",
                            video_bitrate_kbps=1800, video_width=640, video_height=480, video_fps=23.976)
        spec = OutputSpec("mp4", "mp4", (TrackAction(3, "audio", "aac", "aac"), video), False)
        args = build_argv(Tools(), media, spec, Path("output.mp4"))
        self.assertEqual(args[args.index("-c:0") + 1], "copy")
        self.assertNotIn("-b:0", args)
        self.assertNotIn("-filter:0", args)
        self.assertEqual(args[args.index("-b:1") + 1], "1800k")
        self.assertEqual(args[args.index("-tag:1") + 1], "hvc1")
        filters = args[args.index("-filter:1") + 1]
        self.assertIn("fps=23.976", filters)
        self.assertIn("setsar=1,pad=640:480:", filters)
        stream = Stream(1, "video", "hevc", width=640, height=480, avg_frame_rate=24000 / 1001)
        actual = replace(media, streams=(Stream(0, "audio", "aac"), stream))
        verify_output(media, spec, actual)
        for bad in (replace(stream, height=360), replace(stream, avg_frame_rate=30)):
            with self.assertRaises(CoreError) as err:
                verify_output(media, spec, replace(actual, streams=(actual.streams[0], bad)))
            self.assertEqual(err.exception.code, "VERIFY_FAILED")

    def test_rate_control_and_speed_for_all_encoders(self):
        for vendor, codecs in {"cpu": VIDEO_ENCODERS, **HARDWARE_ENCODERS}.items():
            for codec, encoder in codecs.items():
                track = TrackAction(7, "video", "h264", codec, encoder, video_preset="quality")
                for mode in ("smart", "source", "vbr", "cbr", "size", "quality"):
                    with self.subTest(encoder=encoder, mode=mode):
                        quality = mode == "quality"
                        video = replace(track, video_rate_mode=mode, video_bitrate_kbps=None if quality else 2400,
                                        video_quality=51 if quality else None)
                        args = video_args(video, 2)
                        self.assertTrue(all(opt.endswith(":2") for opt in args[::2]))
                        opts = dict(zip(args[::2], args[1::2]))
                        if vendor == "amf":
                            self.assertEqual(opts["-quality:2"], "quality")
                        elif encoder in ("libaom-av1", "libvpx-vp9"):
                            self.assertIn("-cpu-used:2", opts)
                        else:
                            self.assertEqual(opts["-preset:2"], "p6" if vendor == "nvenc" else "slow")
                        if quality:
                            self.assertNotIn("-maxrate:2", opts)
                            key = {"nvenc": "-cq:2", "cpu": "-crf:2", "amf": "-qp_i:2", "qsv": "-global_quality:2"}
                            self.assertEqual(opts[key[vendor]], "208" if encoder == "av1_amf" else "51")
                            if vendor == "amf":
                                self.assertEqual(opts["-qp_p:2"], "216" if codec == "av1" else "51")
                            continue
                        self.assertTrue(set(opts).isdisjoint(("-cq:2", "-crf:2", "-qp_i:2", "-global_quality:2")))
                        self.assertEqual(opts["-b:2"], "2400k")
                        self.assertEqual(opts["-maxrate:2"], "2400k" if mode == "cbr" else "3600k")
                        self.assertEqual(opts.get("-minrate:2"), "2400k" if mode == "cbr" else None)
                        if vendor in ("nvenc", "amf"):
                            vbr = "vbr" if vendor == "nvenc" else "vbr_peak"
                            self.assertEqual(opts["-rc:2"], "cbr" if mode == "cbr" else vbr)


class SizeRetries(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        source = Path(temp.name) / "source.mp4"
        self.output = source.parent / "out"
        source.write_bytes(bytes(50000))
        stamp = SourceStamp(50000, source.stat().st_mtime_ns)
        self.media = MediaInfo(source, ("mp4",), (Stream(0, "audio", "aac", bit_rate=64000),
                                                  Stream(1, "video", "h264", bit_rate=320000)), 1, stamp=stamp)
        self.audio = TrackAction(0, "audio", "aac", "aac")
        self.video = TrackAction(1, "video", "h264", "h264", "libx264",
                                 video_rate_mode="smart", video_bitrate_kbps=320)
        self.spec = OutputSpec("mp4", "mp4", (self.audio, self.video), False, video_target_bytes=50000)
        self.events = []
        self.rates = []

    def _run(self, mode, sizes, cancel_on_retry=False):
        spec = replace(self.spec, tracks=(self.audio, replace(self.video, video_rate_mode=mode)))
        request = Request("transcode", "mp4", video_rate_mode=mode, video_target_bytes=50000 if mode == "size" else None)
        plan = Plan(self.media, request, (spec,))
        cancel = threading.Event()

        def listen(event):
            self.events.append(event)
            if cancel_on_retry and event.kind == "progress" and event.message:
                cancel.set()

        def encode(args, _cancel, progress):
            self.assertNotIn("-fs", args)
            self.assertNotIn("-t", args)
            if mode == "size":
                self.assertEqual(list(Path(args[-1]).parent.iterdir()), [])
            self.assertEqual(args[args.index("-c:0") + 1], "copy")
            self.rates.append(int(args[args.index("-b:1") + 1][:-1]))
            progress({"out_time_us": "990000"})
            Path(args[-1]).write_bytes(bytes(sizes[len(self.rates) - 1]))

        with patch("format_core.execute._run_ffmpeg", encode), patch("format_core.execute.probe", return_value=self.media):
            return run_plan(plan, Tools(), self.output, on_event=listen, cancel=cancel)

    def test_size_reduces_video_only_and_publishes_once(self):
        path, = self._run("size", [60000, 49000])
        # First output has 40k video bytes plus 20k fixed bytes; 30k remain.
        self.assertEqual(self.rates, [320, int(320 * 30 / 40 * .94)])
        self.assertEqual(path.stat().st_size, 49000)
        self.assertEqual([e.output_bytes for e in self.events if e.kind == "published"], [49000])
        self.assertTrue(any(e.kind == "progress" and e.message for e in self.events))
        self.assertEqual(list(self.output.iterdir()), [path])

    def test_smart_keeps_smallest_complete_attempt(self):
        path, = self._run("smart", [60000, 52000, 55000])
        self.assertEqual(len(self.rates), 3)
        self.assertEqual(self.events[-1].output_bytes, 52000)
        self.assertEqual(path.stat().st_size, 52000)
        self.assertEqual(list(self.output.iterdir()), [path])

    def test_hard_limit_never_publishes_oversize(self):
        with self.assertRaises(CoreError) as err:
            self._run("size", [66000, 54000, 51000])
        self.assertEqual(err.exception.code, "SIZE_TARGET_UNREACHABLE")
        self.assertEqual(err.exception.published, ())
        self.assertEqual(len(self.rates), 3)
        self.assertEqual(list(self.output.iterdir()), [])

    def test_cancel_between_passes_cleans_stage(self):
        with self.assertRaises(CoreError) as err:
            self._run("size", [60000], cancel_on_retry=True)
        self.assertEqual(err.exception.code, "CANCELLED")
        self.assertEqual(len(self.rates), 1)
        self.assertEqual(self.events[-1].kind, "cancelled")
        self.assertEqual(list(self.output.iterdir()), [])

    def test_smart_uses_measured_rate_after_unknown_source(self):
        spec = replace(self.spec, tracks=(self.audio, replace(self.video, video_bitrate_kbps=None)))
        self.assertIn("-crf:1", video_args(spec.tracks[1], 1))
        self.assertIsNone(smaller_output(spec, self.media, 50000))
        attempt = smaller_output(spec, self.media, 60000)
        self.assertEqual(attempt.tracks[1].video_bitrate_kbps, 225)


class VideoSample(unittest.TestCase):
    def test_size_fps_and_letterbox_preserve_copied_audio(self):
        try:
            tools = discover_tools()
            caps = capabilities(tools, probe_hardware=False)
        except CoreError as exc:
            self.skipTest(str(exc))
        if not {"aac", "libx264"} <= caps.encoders:
            self.skipTest("requires AAC and x264")

        def ff(*args):
            return subprocess.run([tools.ffmpeg, "-nostdin", "-loglevel", "error", "-xerror", *map(str, args)],
                                  capture_output=True, check=True, timeout=20).stdout

        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "source.mp4"
            ff("-f", "lavfi", "-i", "color=white:s=320x240:r=30:d=1", "-f", "lavfi", "-i", "sine=d=1",
               "-map", "1:a", "-map", "0:v", "-c:v", "libx264", "-c:a", "aac", source)
            request = Request("transcode", "mp4", video_rate_mode="size", video_target_bytes=50000,
                              video_width=480, video_height=270, video_fps=24)
            plan = make_plan(probe(source, tools), request, caps)
            self.assertTrue(plan.ready, plan.issues)
            output, = run_plan(plan, tools)
            self.assertLessEqual(output.stat().st_size, 50000)
            audio, video = probe(output, tools).streams
            self.assertEqual((audio.kind, video.width, video.height, video.nb_frames), ("audio", 480, 270, 24))
            self.assertEqual(video.avg_frame_rate, 24)
            frame = ff("-i", output, "-frames:v", 1, "-pix_fmt", "gray", "-f", "rawvideo", "pipe:1")
            row = frame[135 * 480:136 * 480]
            self.assertLess(max(row[30], row[450]), 25)
            self.assertGreater(min(row[90], row[390]), 225)
            copy = ("-map", "0:a", "-c:a", "copy", "-f", "adts", "pipe:1")
            self.assertEqual(ff("-i", source, *copy), ff("-i", output, *copy))
