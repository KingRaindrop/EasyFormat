"""Pure video budget tests use nonsequential source indices and no local files."""
from dataclasses import replace
from pathlib import Path
import unittest

from format_core.model import Capabilities, MediaInfo, Request, SourceStamp, Stream
from format_core.planner import make_plan
from format_core.video import video_estimate


CAPS = Capabilities(frozenset({"mp4", "matroska", "webm", "mp3", "gif"}),
                    frozenset({"libx264", "libx265", "libaom-av1", "libvpx-vp9", "h264_nvenc",
                               "aac", "libopus", "libmp3lame", "gif"}), frozenset({"h264_nvenc"}))
VIDEO = Stream(7, "video", "h264", width=1920, height=1080, avg_frame_rate=30, bit_rate=4_000_000)
AUDIO = Stream(2, "audio", "aac", bit_rate=128_000, sample_rate=48000, channels=2)
MEDIA = MediaInfo(Path("clip.mp4"), ("mp4",), (VIDEO, AUDIO), duration=60, stamp=SourceStamp(31_500_000, 10))


def plan(mode, media=MEDIA, **kwargs):
    return make_plan(media, Request("transcode", "mp4", video_rate_mode=mode, **kwargs), CAPS)


class VideoBudgetTests(unittest.TestCase):
    def test_legacy_requests_leave_actions_and_preview_unchanged(self):
        legacy = plan(None, video_codec="hevc", video_acceleration="auto")
        self.assertTrue(legacy.ready)
        self.assertIsNone(legacy.outputs[0].video_target_bytes)
        self.assertIsNone(legacy.outputs[0].tracks[0].video_bitrate_kbps)
        self.assertIsNone(video_estimate(legacy))
        for mode, target in (("transcode", "gif"), ("transcode", "mp3"), ("extract", "auto"), ("remux", "mp4")):
            invalid = make_plan(MEDIA, Request(mode, target, video_rate_mode="smart"), CAPS)
            self.assertIn("INVALID_OPTION", [i.code for i in invalid.issues])
            self.assertIsNone(video_estimate(invalid))

    def test_validation_rejects_invalid_values_and_unused_options(self):
        cases = [
            ("unknown", {}), ([], {}), (None, {"video_bitrate_kbps": 1000}), ("vbr", {}),
            ("cbr", {"video_bitrate_kbps": 9}), ("vbr", {"video_bitrate_kbps": 1_000_001}),
            ("cbr", {"video_bitrate_kbps": 200.0}), ("smart", {"video_target_bytes": 100_000}),
            ("size", {}), ("size", {"video_target_bytes": 2**63}), ("size", {"video_target_bytes": True}),
            ("source", {"video_quality": 23}), ("quality", {"video_quality": 0}),
            ("quality", {"video_quality": 52}), ("quality", {"video_quality": True}),
            ("quality", {"video_preset": []}), ("smart", {"video_width": 1280}),
            ("smart", {"video_width": "1080", "video_height": 720}),
            ("smart", {"video_width": 63, "video_height": 128}),
            ("smart", {"video_width": 8192, "video_height": 127}),
            ("smart", {"video_width": 8194, "video_height": 640}),
            *(("smart", {"video_fps": f}) for f in (True, 0.5, 241, float("nan"), float("inf"), "60")),
        ]
        for mode, kwargs in cases:
            with self.subTest(mode=mode, options=kwargs):
                invalid = plan(mode, video_acceleration="auto", **kwargs)
                self.assertFalse(invalid.outputs)
                self.assertTrue(invalid.issues)

    def test_custom_rates_are_per_video_and_never_touch_covers_or_audio(self):
        cover = Stream(9, "video", "mjpeg", dispositions=("attached_pic",))
        media = replace(MEDIA, streams=(AUDIO, VIDEO, cover, replace(VIDEO, index=4)))
        for mode in ("vbr", "cbr"):
            p = plan(mode, media, video_bitrate_kbps=1500, video_width=1280, video_height=720,
                     video_fps=23.976, video_preset="quality")
            audio, first, picture, second = p.outputs[0].tracks
            for a in (audio, picture):
                self.assertEqual(a.action, "copy")
                self.assertIsNone(a.video_rate_mode)
                self.assertIsNone(a.video_width)
            for a in (first, second):
                self.assertEqual((a.video_rate_mode, a.video_bitrate_kbps, a.video_fps), (mode, 1500, 23.976))
                self.assertEqual((a.video_width, a.video_height, a.video_preset), (1280, 720, "quality"))
            self.assertEqual(video_estimate(p)["video_kbps"], 3000)

    def test_size_includes_all_audio_muxing_and_each_video_duration(self):
        short = replace(VIDEO, index=8, bit_rate=2_000_000, duration=30)
        media = replace(MEDIA, streams=(VIDEO, AUDIO, short, replace(AUDIO, index=1)))
        target = 12_000_000
        p = plan("size", media, video_target_bytes=target)
        spec, = p.outputs
        self.assertEqual(spec.video_target_bytes, target)
        first, _, second, _ = spec.tracks
        payload = 125 * (60 * first.video_bitrate_kbps + 30 * second.video_bitrate_kbps + 2 * 60 * 128)
        self.assertGreater(first.video_bitrate_kbps, second.video_bitrate_kbps)
        preview = video_estimate(p)
        self.assertGreater(preview["output_bytes"], payload)
        self.assertLessEqual(preview["output_bytes"], target)
        self.assertGreater(preview["output_bytes"], target * 0.99)
        self.assertGreater(preview["savings_percent"], 0)
        cheaper = plan("size", media, video_target_bytes=target, encode_audio=True, audio_bitrate_kbps=64)
        default = plan("size", media, video_target_bytes=target, encode_audio=True)
        self.assertGreater(video_estimate(cheaper)["video_kbps"], preview["video_kbps"])
        self.assertLess(video_estimate(default)["video_kbps"], preview["video_kbps"])

    def test_block_unattainable_size_and_unknown_duration(self):
        for size in (1, 960_000, 2**63 - 1):
            self.assertFalse(plan("size", video_target_bytes=size).ready)
        unknown = replace(MEDIA, duration=None)
        self.assertFalse(plan("size", unknown, video_target_bytes=2_000_000).ready)
        estimate = video_estimate(plan("source", unknown))
        self.assertEqual(estimate, {"output_bytes": None, "savings_percent": None,
                                    "seconds": None, "video_kbps": 4000})
        by_frames = replace(unknown, streams=(replace(VIDEO, nb_frames=1800), AUDIO))
        self.assertTrue(plan("size", by_frames, video_target_bytes=2_000_000).ready)
        for duration in (float("inf"), float("nan"), 1e-323, 0):
            bad = replace(unknown, duration=duration, streams=(replace(VIDEO, bit_rate=10),))
            self.assertFalse(plan("size", bad, video_target_bytes=5000).ready)
            self.assertIsNone(video_estimate(plan("smart", bad))["output_bytes"])

    def test_source_uses_input_tracks_before_exclusions_and_transcoding(self):
        self.assertEqual(video_estimate(plan("source"))["video_kbps"], 4000)
        media = replace(MEDIA, streams=(replace(VIDEO, bit_rate=None), AUDIO))
        normal = video_estimate(plan("source", media))["video_kbps"]
        selected = video_estimate(plan("source", media, indices=(7,)))["video_kbps"]
        self.assertEqual(selected, normal)
        self.assertTrue(3900 < normal < 4000)
        self.assertFalse(plan("source", replace(media, stamp=None)).ready)
        tiny = replace(media, streams=(replace(VIDEO, bit_rate=5000),))
        self.assertFalse(plan("source", tiny).ready)
        self.assertEqual(video_estimate(plan("smart", tiny))["video_kbps"], 10)

    def test_smart_respects_total_budget_and_caps_high_rate_inputs(self):
        smart = plan("smart")
        self.assertEqual(smart.outputs[0].video_target_bytes, MEDIA.stamp.size)
        self.assertLess(video_estimate(smart)["output_bytes"], MEDIA.stamp.size)
        self.assertLess(video_estimate(smart)["video_kbps"], 4000)
        large = replace(MEDIA, streams=(replace(VIDEO, bit_rate=100_000_000),), stamp=SourceStamp(800_000_000, 2))
        full = video_estimate(plan("smart", large))
        small = video_estimate(plan("smart", large, video_width=1280, video_height=720, video_fps=24))
        self.assertLess(full["video_kbps"], 20_000)
        self.assertLess(small["video_kbps"], full["video_kbps"])
        unknown = replace(MEDIA, streams=(replace(VIDEO, bit_rate=None),), stamp=None)
        partial = video_estimate(plan("smart", unknown))
        self.assertIsNone(partial["video_kbps"])
        self.assertIsNone(partial["output_bytes"])
        self.assertIsNotNone(partial["seconds"])

    def test_smart_discloses_increase_when_audio_alone_exceeds_original(self):
        tiny = replace(MEDIA, stamp=SourceStamp(1_000_000, 1))
        p = plan("smart", tiny, encode_audio=True, audio_bitrate_kbps=256)
        estimate = video_estimate(p)
        self.assertEqual(p.outputs[0].video_target_bytes, tiny.stamp.size)
        self.assertEqual(estimate["video_kbps"], 10)
        self.assertGreater(estimate["output_bytes"], tiny.stamp.size)
        self.assertLess(estimate["savings_percent"], 0)

    def test_quality_estimates_are_advisory_and_scale_with_pixels_fps_and_quality(self):
        default = plan("quality")
        track = default.outputs[0].tracks[0]
        self.assertEqual(track.video_quality, 23)
        self.assertIsNone(track.video_bitrate_kbps)
        base = video_estimate(default)
        larger = video_estimate(plan("quality", video_quality=17))
        self.assertGreater(larger["output_bytes"], base["output_bytes"])
        self.assertLess(larger["savings_percent"], 0)
        for kwargs in ({"video_quality": 34}, {"video_fps": 15}, {"video_width": 1280, "video_height": 720}):
            self.assertLess(video_estimate(plan("quality", **kwargs))["output_bytes"], base["output_bytes"])
        unknown = replace(MEDIA, streams=(replace(VIDEO, avg_frame_rate=None),))
        self.assertIsNone(video_estimate(plan("quality", unknown))["output_bytes"])
        self.assertIsNone(video_estimate(plan("quality", unknown))["seconds"])

    def test_output_dimensions_drive_auto_encoder_and_timing(self):
        p = plan("smart", video_acceleration="auto", video_width=128, video_height=96)
        self.assertEqual(p.outputs[0].tracks[0].encoder, "libx264")
        tiny = replace(MEDIA, streams=(replace(VIDEO, width=128, height=96),))
        upscaled = plan("smart", tiny, video_acceleration="auto", video_width=1920, video_height=1080)
        self.assertEqual(upscaled.outputs[0].tracks[0].encoder, "h264_nvenc")
        normal = video_estimate(plan("smart"))["seconds"]
        self.assertGreater(video_estimate(plan("smart", video_preset="quality"))["seconds"], normal)
        self.assertGreater(video_estimate(plan("smart", video_codec="av1"))["seconds"], normal)
        self.assertLess(video_estimate(plan("smart", video_preset="fast"))["seconds"], normal)
        self.assertLess(video_estimate(plan("smart", video_acceleration="auto"))["seconds"], normal)
        self.assertLess(video_estimate(plan("smart", video_fps=15))["seconds"], normal)


if __name__ == "__main__":
    unittest.main()
