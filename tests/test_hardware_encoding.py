"""Device probing, strict encoder selection and native FFmpeg hardware output."""
from dataclasses import replace
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from format_core import (Capabilities, CoreError, MediaInfo, Request, Tools, build_argv,
                         capabilities, discover_tools, make_plan, probe, run_plan)
from format_core.hardware import HARDWARE_ENCODERS, VIDEO_ENCODERS, detect_hardware_encoders, resolve_video_encoder
from format_core.model import Stream, request_fields


DEVICES = frozenset(name for group in HARDWARE_ENCODERS.values() for name in group.values())
CAPS = Capabilities(frozenset({"mp4", "matroska"}), DEVICES.union(VIDEO_ENCODERS.values()), DEVICES)
MEDIA = MediaInfo(Path("input.mkv"), ("matroska",), (Stream(2, "audio", "aac"),
                  Stream(5, "video", "h264", width=1280, height=720)))


class HardwareDetectionTests(unittest.TestCase):
    def test_framecrc_checks_each_mapped_encoder_in_one_process_per_vendor(self):
        def run(args, **kw):
            self.assertFalse(kw["shell"])
            self.assertLessEqual(kw["timeout"], 3)
            self.assertEqual(args[-3:], ["-f", "framecrc", "pipe:1"])
            self.assertIn("trim=end_frame=2", args[args.index("-i") + 1])
            vendor = args[args.index("-c:0") + 1].split("_")[-1]
            names = list(HARDWARE_ENCODERS[vendor].values())
            self.assertEqual(args.count("-map"), len(names))
            self.assertEqual("-init_hw_device" in args, vendor in ("nvenc", "qsv"))
            if vendor == "nvenc":
                self.assertEqual(args.count("-init_hw_device"), 1)
                self.assertEqual(args[args.index("-filter_complex")+1], "[0:v]hwupload,split=3[v0][v1][v2]")
                self.assertEqual([v for k, v in zip(args, args[1:]) if k == "-map"], ["[v0]", "[v1]", "[v2]"])
            else:
                self.assertNotIn("-filter_complex", args)
            option = {"nvenc": "-cq", "qsv": "-global_quality", "amf": "-qp_i"}[vendor]
            for index, name in enumerate(names):
                self.assertEqual(args[args.index(f"-c:{index}") + 1], name)
                self.assertIn(f"{option}:{index}", args)
            rows = [f"{index}, -1, {pts}, 1, 64, 0x01234567, F=0x0"
                    for pts in (0, 1) for index in range(len(names))]
            return subprocess.CompletedProcess(args, 0, ("#header\r\n" + "\r\n".join(rows)).encode(), b"")

        compiled = ("Encoders:\n" + "".join(f" V....D {name} test\n" for name in DEVICES)).encode()
        with patch("format_core.probe._run", side_effect=[
            subprocess.CompletedProcess([], 0, b"Muxers:\n E framecrc frame checksums"),
            subprocess.CompletedProcess([], 0, compiled)
        ]), patch("format_core.hardware.subprocess.run", side_effect=run) as proc:
            self.assertEqual(capabilities(Tools()).hardware_encoders, DEVICES)
            self.assertEqual(proc.call_count, 3)

    def test_group_failure_or_incomplete_packets_fall_back_to_individual_checks(self):
        names = frozenset({"h264_nvenc", "hevc_nvenc"})
        rows = [f"{i}, 0, {pts}, 1, 64, 0x01234567\n".encode() for pts in (0, 1) for i in (0, 1)]
        complete = b"".join(rows)
        for case in (subprocess.TimeoutExpired([], 3),
                     subprocess.CompletedProcess([], 1, complete, b"Session limit"),
                     subprocess.CompletedProcess([], 0, b"".join(rows[:-1])),
                     subprocess.CompletedProcess([], 0, b"".join(rows[:2] * 2)),
                     subprocess.CompletedProcess([], 0, complete.replace(b"64,", b"0,")),
                     subprocess.CompletedProcess([], 0, complete + b"bad record")):
            with self.subTest(case=case), patch("format_core.hardware.subprocess.run", side_effect=[
                case, subprocess.CompletedProcess([], 0, b"frame=2\n"), subprocess.CompletedProcess([], 1, b"", b"")
            ]) as proc:
                self.assertEqual(detect_hardware_encoders(Tools(), names, framecrc=True), {"h264_nvenc"})
                self.assertEqual(proc.call_count, 3)
                self.assertIn("framecrc", proc.call_args_list[0].args[0])
                self.assertTrue(all("null" in c.args[0] for c in proc.call_args_list[1:]))
                self.assertTrue(all("-init_hw_device" not in c.args[0] for c in proc.call_args_list[1:]))

    def test_group_skips_redundant_probes_only_for_shared_driver_errors(self):
        def run(args, **kw):
            vendor = args[args.index("-c:0") + 1].split("_")[-1]
            error = {"nvenc": b"Cannot load nvcuda.dll", "qsv": b"Failed for option 'init_hw_device'",
                     "amf": b"DLL amfrt64.dll failed to open"}[vendor]
            return subprocess.CompletedProcess(args, 1, b"", error)

        with patch("format_core.hardware.subprocess.run", side_effect=run) as proc:
            self.assertFalse(detect_hardware_encoders(Tools(), DEVICES, framecrc=True))
            self.assertEqual(proc.call_count, 3)

    def test_ignore_uncompiled_driver_failures_and_zero_frame_runs(self):
        compiled = frozenset({"h264_nvenc", "hevc_nvenc", "h264_qsv", "av1_qsv", "av1_amf", "libx264"})

        def run(args, **kw):
            self.assertFalse(kw["shell"])
            self.assertLessEqual(kw["timeout"], 3)
            name = args[args.index("-c:0") + 1]
            self.assertIn(name, compiled)
            if name == "h264_nvenc":
                raise subprocess.TimeoutExpired(args, 3)
            if name == "av1_amf":
                raise OSError("device removed")
            if name == "h264_qsv":
                return subprocess.CompletedProcess(args, 1, b"frame=2", b"encoder initialization failed")
            if name == "av1_qsv":
                return subprocess.CompletedProcess(args, 0, b"frame=0", b"")
            return subprocess.CompletedProcess(args, 0, b"frame=2\r\nprogress=end\r\n", b"")

        with patch("format_core.hardware.subprocess.run", side_effect=run) as proc:
            self.assertEqual(detect_hardware_encoders(Tools(), compiled), {"hevc_nvenc"})
            self.assertEqual(proc.call_count, 5)

    def test_missing_intel_device_skips_other_intel_codecs_only(self):
        def run(args, **kw):
            if "-init_hw_device" in args:
                self.assertIn("qsv=hw:hw", args)
                return subprocess.CompletedProcess(args, 1, b"", b"Failed to set value for option 'init_hw_device'")
            return subprocess.CompletedProcess(args, 0, b"frame=2\n", b"")

        with patch("format_core.hardware.subprocess.run", side_effect=run) as proc:
            self.assertEqual(detect_hardware_encoders(Tools(), DEVICES), DEVICES - set(HARDWARE_ENCODERS["qsv"].values()))
            self.assertEqual(sum("-init_hw_device" in call.args[0] for call in proc.call_args_list), 1)

    def test_skip_hardware_probe_does_not_advertise_driver_support(self):
        with patch("format_core.probe._run", side_effect=[
            subprocess.CompletedProcess([], 0, b"Muxers:\n E mp4 MPEG-4"),
            subprocess.CompletedProcess([], 0, b"Encoders:\n V....D h264_nvenc NVIDIA")
        ]), patch("format_core.probe.detect_hardware_encoders") as check:
            caps = capabilities(Tools(), probe_hardware=False)
            self.assertIn("h264_nvenc", caps.encoders)
            self.assertFalse(caps.hardware_encoders)
            check.assert_not_called()


class HardwarePlanTests(unittest.TestCase):
    def test_auto_prefers_verified_encoders_and_cpu_for_small_frames(self):
        self.assertEqual(resolve_video_encoder("h264", "auto", CAPS), "h264_nvenc")
        self.assertEqual(resolve_video_encoder("vp9", "auto", CAPS), "vp9_qsv")
        for width, height in [(128, 96), (640, 119), (641, 480)]:
            source = replace(MEDIA, streams=(replace(MEDIA.streams[1], width=width, height=height),))
            plan = make_plan(source, Request("transcode", "mp4", video_acceleration="auto"), CAPS)
            self.assertEqual(plan.outputs[0].tracks[0].encoder, "libx264")
        for hw in ("hevc_qsv", "hevc_amf"):
            caps = replace(CAPS, hardware_encoders=frozenset({hw}))
            self.assertEqual(resolve_video_encoder("hevc", "auto", caps), hw)
            self.assertIsNone(resolve_video_encoder("hevc", "nvenc", caps))
        caps = replace(CAPS, hardware_encoders=frozenset())
        self.assertEqual(resolve_video_encoder("hevc", "auto", caps), "libx265")
        self.assertNotIn("video_acceleration", request_fields(Request("transcode", "mp4")))
        for choice in (None, "cpu"):
            self.assertEqual(resolve_video_encoder("hevc", choice, CAPS), "libx265")

    def test_explicit_hardware_never_falls_back_or_bypasses_format_rules(self):
        req = Request("transcode", "mp4", video_acceleration="nvenc")
        for caps in (replace(CAPS, hardware_encoders=frozenset()), replace(CAPS, encoders=CAPS.encoders - DEVICES)):
            plan = make_plan(MEDIA, req, caps)
            self.assertFalse(plan.ready)
            self.assertEqual((plan.issues[0].code, plan.issues[0].index), ("MISSING_ENCODER", 5))
        for bad in (replace(req, mode="remux"), replace(req, target="mp3"), replace(req, target="gif"),
                    replace(req, video_acceleration=[]), replace(req, video_acceleration="h264_nvenc"),
                    replace(req, video_codec="vp9"), replace(req, target="mov", video_codec="av1")):
            self.assertFalse(make_plan(MEDIA, bad, CAPS).outputs)

    def test_native_flags_respect_absolute_output_indices_and_copy_audio(self):
        for backend, codecs in HARDWARE_ENCODERS.items():
            for codec, encoder in codecs.items():
                with self.subTest(encoder=encoder):
                    req = Request("transcode", "mp4", video_codec=codec, video_acceleration=backend)
                    plan = make_plan(MEDIA, req, CAPS)
                    self.assertTrue(plan.ready, plan.issues)
                    args = build_argv(Tools(), MEDIA, plan.outputs[0], Path("output.mp4"))
                    self.assertEqual(args[args.index("-c:0") + 1], "copy")
                    self.assertEqual(args[args.index("-c:1") + 1], encoder)
                    self.assertEqual("qsv=hw:hw" in args, backend == "qsv")
                    self.assertEqual("-tag:1" in args, codec == "hevc")
                    self.assertNotIn("-tag:0", args)
                    self.assertNotIn("-crf:1", args)
                    option = {"nvenc": "-cq", "qsv": "-global_quality", "amf": "-qp_i"}[backend]
                    self.assertIn(option + ":1", args)
                    self.assertNotIn(option + ":0", args)


class RealHardwareTests(unittest.TestCase):
    def test_verified_hardware_encoders_produce_playable_video(self):
        folder = os.environ.get("FORMAT_FACTORY_FFMPEG_DIR")
        try:
            tools = discover_tools(folder)
        except CoreError as exc:
            if folder is None and exc.code == "TOOLS_MISSING":
                self.skipTest(str(exc))
            raise
        caps = capabilities(tools)
        if not caps.hardware_encoders or not {"libx264", "aac"} <= caps.encoders or "mp4" not in caps.muxers:
            self.skipTest("Requires working hardware video encoding, libx264, AAC and MP4")
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "source.mp4"
            subprocess.run([tools.ffmpeg, "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                            "testsrc2=size=640x480:rate=30:duration=0.5", "-f", "lavfi", "-i",
                            "sine=sample_rate=48000:duration=0.5", "-map", "1:a", "-map", "0:v",
                            "-c:v", "libx264", "-c:a", "aac", str(src)], check=True, timeout=30)
            media = probe(src, tools)
            for backend, codecs in HARDWARE_ENCODERS.items():
                for codec, name in codecs.items():
                    if name not in caps.hardware_encoders:
                        continue
                    with self.subTest(encoder=name):
                        req = Request("transcode", "mp4", video_codec=codec, video_acceleration=backend)
                        plan = make_plan(media, req, caps)
                        self.assertTrue(plan.ready, plan.issues)
                        self.assertEqual(plan.outputs[0].tracks[1].encoder, name)
                        try:
                            output, = run_plan(plan, tools)
                        except CoreError as exc:
                            self.fail(f"{exc}: {exc.detail}")
                        audio, video = probe(output, tools).streams
                        self.assertEqual((audio.codec, video.codec, video.width, video.height), ("aac", codec, 640, 480))
                        if codec == "hevc":
                            self.assertEqual(video.codec_tag, "hvc1")
                        subprocess.run([tools.ffmpeg, "-v", "error", "-nostdin", "-xerror", "-i", str(output),
                                        "-f", "null", "-"], check=True, timeout=30)
