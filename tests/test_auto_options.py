"""Adaptive CPU opt-in stays deterministic in plans and carries live data only in events."""
from __future__ import annotations

import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from pydantic import ValidationError

from format_core import Capabilities, Event, MediaInfo, Request, Tools, cli, make_plan
from format_core.model import SourceStamp, Stream
from format_core.scheduler import workload
from format_core.serialize import event_fields
from format_core.workbench import RequestPayload, WorkbenchService, serialize_plan


CAPS = Capabilities(frozenset({"mp4", "matroska", "mp3", "gif"}),
                    frozenset({"libx264", "aac", "libmp3lame", "gif"}))
VIDEO = Stream(1, "video", "h264", width=1920, height=1080, avg_frame_rate=30, bit_rate=2_000_000)
AUDIO = Stream(0, "audio", "aac", channels=2, sample_rate=48000)
MEDIA = MediaInfo(Path("sample.mp4"), ("mp4",), (AUDIO, VIDEO), duration=120, stamp=SourceStamp(40_000_000, 1))
AUTO = Request("transcode", "mp4", video_acceleration="cpu", video_rate_mode="smart", video_cpu_auto=True)


class AdaptiveOptions(unittest.TestCase):
    def test_auto_is_strictly_boolean(self):
        for invalid in (1, 0, "0", "true", "auto", [], {}):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValidationError):
                    RequestPayload(mode="transcode", target="mp4", video_cpu_auto=invalid)
                plan = make_plan(MEDIA, replace(AUTO, video_cpu_auto=invalid), CAPS)
                self.assertFalse(plan.outputs)
                self.assertIn("INVALID_VIDEO_CPU_AUTO", [i.code for i in plan.issues])

    def test_only_cpu_video_without_manual_controls(self):
        rejected = [Request("remux", "mp4", video_cpu_auto=True), Request("extract", video_cpu_auto=True),
                    Request("transcode", "mp3", video_cpu_auto=True), Request("transcode", "gif", video_cpu_auto=True),
                    replace(AUTO, video_threads=4), replace(AUTO, video_segments=2)]
        rejected.extend(replace(AUTO, video_acceleration=backend) for backend in ("auto", "nvenc", "amf", "qsv"))
        for request in rejected:
            with self.subTest(request=request):
                plan = make_plan(MEDIA, request, CAPS)
                self.assertFalse(plan.outputs)
                self.assertIn("INVALID_OPTION", [i.code for i in plan.issues])
        self.assertTrue(make_plan(MEDIA, replace(AUTO, video_acceleration=None), CAPS).ready)

    def test_false_preserves_old_plans_including_non_video(self):
        for request in (Request("remux", "mp4"), Request("transcode", "mp4"),
                        replace(AUTO, video_cpu_auto=None, video_threads=4, video_segments=2)):
            with self.subTest(request=request):
                old = serialize_plan(make_plan(MEDIA, request, CAPS))
                off = serialize_plan(make_plan(MEDIA, replace(request, video_cpu_auto=False), CAPS))
                self.assertTrue(old["ready"])
                self.assertEqual(off, old)
                self.assertNotIn("video_cpu_auto", old["request"])
                self.assertNotIn("cpu_whole_only", old["outputs"][0])
                self.assertTrue(all("video_cpu_auto" not in t for t in old["outputs"][0]["tracks"]))
        self.assertNotIn("cpu_choice", event_fields(Event("progress", 0), {}))

    def test_ineligible_for_segmentation_can_still_transcode(self):
        multi = replace(MEDIA, streams=(*MEDIA.streams, replace(VIDEO, index=2)))
        for media, request in ((multi, AUTO), (replace(MEDIA, duration=None), AUTO),
                               (MEDIA, replace(AUTO, video_fps=24))):
            with self.subTest(media=media, request=request):
                plan = make_plan(media, request, CAPS)
                self.assertTrue(plan.ready, plan.issues)
                for track in plan.outputs[0].tracks:
                    self.assertIs(track.video_cpu_auto, True if track.kind == "video" else None)
                    self.assertIsNone(track.video_threads)
                    self.assertIsNone(track.video_segments)

    def test_missing_mp4_muxer_is_bound_to_auto_plan(self):
        request = replace(AUTO, target="mkv")
        full = serialize_plan(make_plan(MEDIA, request, CAPS))
        limited = replace(CAPS, muxers=frozenset({"matroska"}))
        plan = make_plan(MEDIA, request, limited)
        self.assertTrue(plan.ready, plan.issues)
        self.assertTrue(plan.outputs[0].cpu_whole_only)
        preview = serialize_plan(plan)
        self.assertTrue(preview["outputs"][0]["cpu_whole_only"])
        self.assertNotEqual(full["plan_id"], preview["plan_id"])
        self.assertEqual(preview["plan_id"], cli._plan(plan)["plan_id"])
        self.assertEqual(workload("sample.mp4", request, CAPS).kind, "exclusive")
        self.assertEqual(workload("sample.mp4", replace(request, video_cpu_auto=False), CAPS).kind, "video")

    def test_cli_and_service_share_preview_but_load_is_runtime_only(self):
        payload = RequestPayload(mode="transcode", target="mp4", video_rate_mode="smart",
                                 video_acceleration="cpu", video_cpu_auto=True)
        request = WorkbenchService._to_request(payload)
        self.assertEqual(request, AUTO)
        preview = serialize_plan(WorkbenchService._plan_for(MEDIA, request, CAPS))
        legacy = serialize_plan(make_plan(MEDIA, replace(AUTO, video_cpu_auto=None), CAPS))
        self.assertNotEqual(preview["plan_id"], legacy["plan_id"])
        self.assertIs(preview["request"]["video_cpu_auto"], True)
        audio, video = preview["outputs"][0]["tracks"]
        self.assertNotIn("video_cpu_auto", audio)
        self.assertIs(video["video_cpu_auto"], True)
        choice = {"threads": 6, "segments": 2, "load": 25, "reason": "长视频"}

        def run(plan, tools, out, *, on_event, cancel):
            on_event(Event("published", 0, path=Path("out.mp4"), fraction=1.0, cpu_choice=choice))
            return (Path("out.mp4"),)

        argv = ["run", "sample.mp4", "--mode", "transcode", "--target", "mp4", "--video-acceleration",
                "cpu", "--video-cpu-auto", "--expect-plan", preview["plan_id"]]
        with (patch.object(cli, "discover_tools", return_value=Tools()),
              patch.object(cli, "capabilities", return_value=CAPS),
              patch.object(cli, "probe", return_value=MEDIA), patch.object(cli, "run_plan", run),
              patch.object(cli, "_emit") as emit):
            self.assertEqual(cli.main(argv), 0)
        initial, event, result = (c.args[0] for c in emit.call_args_list)
        self.assertEqual(initial["plan_id"], preview["plan_id"])
        self.assertNotIn("cpu_choice", initial)
        self.assertEqual(event["cpu_choice"], choice)
        self.assertEqual(result["plan_id"], initial["plan_id"])
