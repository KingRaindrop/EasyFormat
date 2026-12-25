"""Encoding preferences must survive the workbench, CLI and preview boundaries."""
from dataclasses import replace
from pathlib import Path
import unittest
from unittest.mock import patch

from pydantic import ValidationError

from format_core import cli, workbench
from format_core.model import Capabilities, Event, MediaInfo, SourceStamp, Stream
from format_core.serialize import event_fields


SOURCE = MediaInfo(Path("sample.mp4"), ("mp4",), (
    Stream(0, "video", "h264", width=1920, height=1080),
    Stream(1, "audio", "aac", sample_rate=48000, channels=2),
), stamp=SourceStamp(22, 17))
CAPS = Capabilities(frozenset({"mp4"}), frozenset({"libx264", "h264_nvenc", "aac"}),
                    frozenset({"h264_nvenc"}))


class EncodingTransportTests(unittest.TestCase):
    def preview(self, caps=CAPS, **settings):
        payload = workbench.RequestPayload(mode="transcode", target="mp4", **settings)
        req = workbench.WorkbenchService._to_request(payload)
        plan = workbench.WorkbenchService._plan_for(SOURCE, req, caps)
        self.assertTrue(plan.ready, plan.issues)
        data = workbench.serialize_plan(plan)
        self.assertEqual(cli._plan(plan)["plan_id"], data["plan_id"])
        return data

    def test_workbench_parameters_are_bound_to_audio_and_to_preview(self):
        choices = dict(audio_sample_rate=44100, audio_channels=1, audio_bitrate_kbps=192)
        params = dict(video_acceleration="auto", encode_audio=True, **choices)
        preview = self.preview(**params)
        video, audio = preview["outputs"][0]["tracks"]
        self.assertEqual(video["encoder"], "h264_nvenc")
        for name, value in choices.items():
            self.assertEqual(preview["request"][name], value)
            self.assertEqual(audio[name], value)
            self.assertNotIn(name, video)
        changed = self.preview(**{**params, "audio_sample_rate": 48000})
        self.assertNotEqual(changed["plan_id"], preview["plan_id"])

    def test_auto_is_bound_to_detected_encoder_and_legacy_requests_stay_sparse(self):
        detected = self.preview(video_acceleration="auto")
        cpu = self.preview(replace(CAPS, hardware_encoders=frozenset()), video_acceleration="auto")
        self.assertEqual(detected["request"], cpu["request"])
        self.assertNotEqual(detected["plan_id"], cpu["plan_id"])
        legacy = self.preview()
        self.assertEqual(cpu["outputs"], legacy["outputs"])
        self.assertNotIn("video_acceleration", legacy["request"])
        for track in legacy["outputs"][0]["tracks"]:
            self.assertFalse(any(key.startswith("audio_") for key in track))

    def test_video_budget_fingerprint_and_advisory_estimates(self):
        media = replace(SOURCE, duration=10, stamp=SourceStamp(2_500_000, 71),
                        streams=(replace(SOURCE.streams[0], avg_frame_rate=30, bit_rate=1_800_000),
                                 SOURCE.streams[1]))
        settings = dict(video_rate_mode="size", video_target_bytes=1_000_000, video_acceleration="auto",
                        video_width=960, video_height=540, video_preset="fast", video_fps=23.976)
        payload = workbench.RequestPayload(mode="transcode", target="mp4", **settings)
        req = workbench.WorkbenchService._to_request(payload)
        plan = workbench.WorkbenchService._plan_for(media, req, CAPS)
        data = workbench.serialize_plan(plan)
        self.assertTrue(data["ready"], data["issues"])
        self.assertEqual(data["plan_id"], cli._plan(plan)["plan_id"])
        self.assertEqual(data["estimate"], cli._plan(plan)["estimate"])
        self.assertLessEqual(data["estimate"]["output_bytes"], settings["video_target_bytes"])
        self.assertGreaterEqual(data["estimate"]["savings_percent"], 60)
        self.assertEqual(data["outputs"][0]["video_target_bytes"], 1_000_000)
        first, second = data["outputs"][0]["tracks"]
        self.assertEqual(first["video_fps"], 23.976)
        self.assertNotIn("video_fps", second)
        self.assertNotIn("video_bitrate_kbps", second)
        for field, value in (("video_target_bytes", 1_100_000), ("video_width", 1280),
                             ("video_fps", 24.0), ("video_preset", "quality")):
            other = workbench.WorkbenchService._plan_for(media, replace(req, **{field: value}), CAPS)
            self.assertNotEqual(data["plan_id"], workbench.serialize_plan(other)["plan_id"])
        with patch("format_core.serialize.video_estimate", return_value={"seconds": 17}):
            now = workbench.serialize_plan(plan)
            self.assertEqual(data["plan_id"], now["plan_id"])
            self.assertNotEqual(data["estimate"], now["estimate"])

    def test_live_estimates_ignore_buffering_and_retry_without_carrying_stale_bytes(self):
        settings = {"estimate": {"output_bytes": 6_000_000}}
        event = Event("progress", 0, fraction=0.5, output_bytes=2_000_000)
        self.assertEqual(event_fields(event, settings)["estimated_output_bytes"], 5_000_000)
        for changed in (replace(event, fraction=0.01), replace(event, output_bytes=48),
                        Event("progress", 0, message="retry"), replace(event, kind="published")):
            self.assertNotIn("estimated_output_bytes", event_fields(changed, settings))
        self.assertNotIn("estimated_output_bytes", event_fields(event, {}))

    def test_workbench_rejects_invalid_types_and_unrelated_formats(self):
        for key, value in (("audio_sample_rate", "44100"), ("audio_channels", True),
                           ("audio_bitrate_kbps", -1), ("video_acceleration", "unknown"),
                           ("video_width", 10), ("video_fps", float("inf")), ("video_target_bytes", False),
                           ("video_bitrate_kbps", "2500"), ("video_preset", "slowest")):
            with self.subTest(key=key), self.assertRaises(ValidationError):
                workbench.RequestPayload(mode="transcode", target="mp4", **{key: value})
        for kind, target in (("document", "pdf"), ("image", "jpg")):
            source = replace(SOURCE, streams=(Stream(0, kind, "dummy"),))
            for override in ({"audio_sample_rate": 44000}, {"video_acceleration": "auto"}, {"video_rate_mode": "smart"}):
                payload = workbench.RequestPayload(mode="transcode", target=target, **override)
                req = workbench.WorkbenchService._to_request(payload)
                plan = workbench.WorkbenchService._plan_for(source, req, CAPS)
                self.assertFalse(plan.ready)
                self.assertEqual(plan.issues[0].code, "INVALID_OPTION")
