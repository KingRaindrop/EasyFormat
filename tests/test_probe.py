"""离线契约测试：不依赖媒体、系统 PATH 或 FFmpeg 安装。"""
import json
import os
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from format_core.model import Chapter, CoreError, SourceStamp, Tools
from format_core.probe import capabilities, discover_tools, parse_probe, probe


SOURCE = Path(__file__).resolve()  # 仅用作存在且可 stat 的本地常规文件，工具调用使用夹具。
TOOLS = Tools("FFmpeg 工具/ffmpeg", "FFmpeg 工具/ffprobe")
FIXTURE = {
    "format": {"format_name": "mov,mp4,m4a,3gp,3g2,mj2,mp4", "duration": "12.250000"},
    "streams": [
        {"index": 3, "codec_type": "video", "codec_name": "h264", "codec_tag_string": "avc1",
         "width": 1920, "height": 1080, "disposition": {"attached_pic": 0, "default": 1}},
        {"index": "7", "codec_type": "audio", "codec_name": "aac", "channels": 6, "sample_rate": "48000",
         "channel_layout": "5.1(side)", "tags": {"LANGUAGE": "zho", "Title": "主音轨"}},
        {"index": 11, "codec_type": "video", "codec_name": "mjpeg",
         "disposition": {"attached_pic": "1", "default": "0"}},
        {"index": 15, "codec_type": "data"},
    ],
    "chapters": [
        {"start_time": "0.000000", "end_time": "4.5", "tags": {"TITLE": "第一章"}},
        {"start": 4500, "end": 12250, "time_base": "1/1000"},
    ],
}


def result(stdout=b"", stderr=b"", returncode=0):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


class ParseTests(unittest.TestCase):
    def test_uses_real_indices_attached_picture_and_chapters(self):
        stamp = SourceStamp(5, 48)
        nonexistent = Path("不应读取此路径")
        media = parse_probe(FIXTURE, nonexistent, stamp)
        self.assertEqual(media.source, nonexistent)
        self.assertEqual(media.stamp, stamp)
        self.assertEqual(media.format_names, ("mov", "mp4", "m4a", "3gp", "3g2", "mj2"))
        self.assertEqual(media.duration, 12.25)
        self.assertEqual([t.index for t in media.streams], [3, 7, 11, 15])
        main, audio, cover, data = media.streams
        self.assertEqual((main.width, main.height, main.codec_tag), (1920, 1080, "avc1"))
        self.assertFalse(main.attached_pic)
        self.assertEqual(main.dispositions, ("default",))
        self.assertEqual((audio.language, audio.title, audio.channels, audio.channel_layout, audio.sample_rate),
                         ("zho", "主音轨", 6, "5.1(side)", 48000))
        self.assertEqual((cover.kind, cover.attached_pic, cover.dispositions), ("video", True, ("attached_pic",)))
        self.assertEqual((data.kind, data.codec), ("data", "unknown"))
        self.assertEqual(media.chapters, (Chapter(0.0, 4.5, "第一章"), Chapter(4.5, 12.25)))

    def test_source_encoding_details_are_optional_and_not_guessed(self):
        media = parse_probe({
            "format": {"format_long_name": "Matroska / WebM", "bit_rate": "1134000"},
            "streams": [
                {"index": 0, "codec_type": "video", "codec_name": "hevc", "codec_long_name": "H.265",
                 "profile": "Main 10", "pix_fmt": "yuv420p10le", "avg_frame_rate": "30000/1001",
                 "r_frame_rate": "60/1", "bit_rate": "950000"},
                {"index": 1, "codec_type": "audio", "bits_per_raw_sample": "24", "bits_per_sample": 32},
                {"index": 2, "codec_type": "audio", "bits_per_sample": 16, "bit_rate": 768000},
                {"index": 3, "codec_type": "audio", "sample_fmt": "fltp", "bits_per_sample": 0},
                {"index": 4, "codec_type": "video", "avg_frame_rate": "0/0", "r_frame_rate": "25/1", "bit_rate": "N/A"},
            ],
        }, SOURCE)
        self.assertEqual((media.format_long_name, media.bit_rate), ("Matroska / WebM", 1134000))
        main, flac, pcm, lossy, vfr = media.streams
        self.assertEqual((main.codec_long_name, main.profile, main.pix_fmt, main.bit_rate),
                         ("H.265", "Main 10", "yuv420p10le", 950000))
        self.assertAlmostEqual(main.avg_frame_rate, 30000 / 1001)
        self.assertEqual((flac.bits_per_sample, pcm.bits_per_sample), (24, 16))
        self.assertIsNone(lossy.bits_per_sample)
        self.assertIsNone(vfr.bit_rate)
        self.assertIsNone(vfr.avg_frame_rate)

    def test_optional_unknowns_not_guessed(self):
        for value in ("N/A", "Infinity", "NaN", "-inf", "garbage", None, -0.01, False, []):
            with self.subTest(duration=value):
                media = parse_probe({"format": {"duration": value}, "streams": [
                    {"index": 4, "codec_type": "N/A", "sample_rate": "N/A", "channels": "0"}
                ]}, SOURCE)
                self.assertIsNone(media.duration)
                self.assertIsNone(media.streams[0].channels)
                self.assertIsNone(media.streams[0].sample_rate)
                self.assertEqual(media.streams[0].kind, "unknown")
                self.assertEqual(media.format_names, ())
        media = parse_probe({"format": {"duration": 0}, "streams": [], "chapters": [
            {"start_time": "NaN", "end": 2, "time_base": "1/0"}
        ]}, SOURCE)
        self.assertEqual(media.duration, 0)
        self.assertEqual(media.chapters, (Chapter(None, None),))

    def test_index_errors_are_blocking_and_are_not_filled_from_position(self):
        for tracks in ([{}], [{"index": -1}], [{"index": True}], [{"index": 1.1}],
                       [{"index": "N/A"}], [{"index": 5}, {"index": "5"}]):
            with self.subTest(tracks=tracks), self.assertRaises(CoreError) as cm:
                parse_probe({"streams": tracks}, SOURCE)
            self.assertEqual(cm.exception.code, "PROBE_FAILED")

    def test_malformed_structures_are_not_treated_as_trackless_media(self):
        for doc in ({}, [], {"streams": {}}, {"streams": [None]}, {"streams": [], "format": []},
                    {"streams": [], "chapters": [None]}, {"streams": [], "error": {}}):
            with self.subTest(doc=doc), self.assertRaises(CoreError) as cm:
                parse_probe(doc, SOURCE)
            self.assertEqual(cm.exception.code, "PROBE_FAILED")


class DiscoveryTests(unittest.TestCase):
    def test_explicit_directory_ignores_path_and_preserves_spaces(self):
        root = SOURCE.parent / "带 空格的工具目录"
        ext = ".exe" if os.name == "nt" else ""
        with patch("format_core.probe.os.get_exec_path", side_effect=AssertionError("不应搜索 PATH")), \
             patch("format_core.probe.shutil.which", side_effect=lambda filename: filename):
            found = discover_tools(root)
        self.assertEqual(found, Tools(str(root / ("ffmpeg" + ext)), str(root / ("ffprobe" + ext))))

    def test_explicit_directory_does_not_fall_back_if_second_tool_missing(self):
        with patch("format_core.probe.os.get_exec_path", side_effect=AssertionError("不应搜索 PATH")), \
             patch("format_core.probe.shutil.which", side_effect=lambda filename: filename if "ffmpeg" in Path(filename).stem else None), \
             self.assertRaises(CoreError) as cm:
            discover_tools(SOURCE.parent)
        self.assertEqual(cm.exception.code, "TOOLS_MISSING")
        self.assertIn("ffprobe", str(cm.exception))

    def test_path_search_uses_only_named_binary_and_nonempty_entries(self):
        root = SOURCE.parent / "my-tools"
        with patch("format_core.probe.os.get_exec_path", return_value=["", str(SOURCE.parent), str(root)]), \
             patch("format_core.probe.shutil.which", side_effect=lambda path: path if Path(path).parent == root else None):
            found = discover_tools()
        self.assertEqual((Path(found.ffmpeg).parent, Path(found.ffprobe).parent), (root, root))


class CapabilitiesTests(unittest.TestCase):
    def test_marks_real_muxers_aliases_and_encoders_not_legend_or_decoders(self):
        muxers = b"File formats:\n D.. = Demuxing supported\n .E. = Muxing supported\n ..d = Is a device\n ---\n D.  inputonly  decoder\n  E  mov,mp4,m4a  MOV\n DE  matroska  Matroska\n  E  webm WebM\n  Ed sndio audio out\n"
        encoders = b"Encoders:\n V..... = Video\n A..... = Audio\n .F.... = Frame-level multithreading\n ------\n V....D libx264 H.264 (codec h264)\n A..X.. libopus Opus\n S..... mov_text MOV text\n"
        with patch("format_core.probe.subprocess.run", side_effect=[result(muxers), result(encoders)]) as run:
            caps = capabilities(TOOLS)
        self.assertEqual(caps.muxers, {"mov", "mp4", "m4a", "matroska", "webm", "sndio"})
        self.assertEqual(caps.encoders, {"libx264", "libopus", "mov_text"})
        self.assertEqual([call.args[0] for call in run.call_args_list],
                         [[TOOLS.ffmpeg, "-hide_banner", "-muxers"], [TOOLS.ffmpeg, "-hide_banner", "-encoders"]])

    def test_copy_only_build_may_have_empty_encoder_table(self):
        with patch("format_core.probe.subprocess.run", side_effect=[result(b"  E mp4 MP4\n"), result(b"Encoders:\n V..... = Video\n------\n")]):
            self.assertFalse(capabilities(TOOLS).encoders)

    def test_unrecognized_listing_and_exit_status_are_errors(self):
        for bad in (result(b"unrecognized listing"), result(stderr=b"unknown option", returncode=1)):
            with self.subTest(bad=bad), patch("format_core.probe.subprocess.run", return_value=bad), self.assertRaises(CoreError) as cm:
                capabilities(TOOLS)
            self.assertEqual(cm.exception.code, "CAPABILITIES_FAILED")
            self.assertTrue(cm.exception.detail)


class ProbeProcessTests(unittest.TestCase):
    def test_absolute_arg_protocol_whitelist_no_shell_and_file_stamp(self):
        payload = json.dumps(FIXTURE, ensure_ascii=False).encode("utf-8")
        with patch("format_core.probe._capture_probe", return_value=result(payload)) as run:
            media = probe(os.path.relpath(SOURCE), TOOLS, timeout=7.5)
        argv = run.call_args.args[0]
        self.assertEqual(argv[0], TOOLS.ffprobe)
        self.assertEqual(argv[-2:], ["-i", str(SOURCE)])
        self.assertEqual(argv[argv.index("-protocol_whitelist") + 1], "file")
        self.assertEqual(argv[argv.index("-of") + 1], "json")
        self.assertEqual(run.call_args.args[1], 7.5)
        entries = argv[argv.index("-show_entries") + 1]
        self.assertIn("stream_disposition", entries)
        # Only request display transform metadata. Never request arbitrarily
        # large side data payloads (e.g. matrices, ICC profiles or Dolby data).
        self.assertEqual([s for s in entries.split(":") if "side_data" in s],
                         ["stream_side_data=side_data_type,rotation"])
        self.assertNotIn("-count_frames", argv)
        self.assertEqual(media.source, SOURCE)
        self.assertEqual(media.stamp, SourceStamp(SOURCE.stat().st_size, SOURCE.stat().st_mtime_ns))

    def test_invalid_local_inputs_rejected_before_spawning(self):
        with patch("format_core.probe._capture_probe") as run:
            for bad in (SOURCE.parent, SOURCE.parent / "missing-media.invalid", "", "https://example.invalid/a.mkv",
                        "file:///fake.mp4", r"\\server\share\a.mp4", r"\\?\UNC\server\share\a.mp4"):
                with self.subTest(bad=bad), self.assertRaises(CoreError) as cm:
                    probe(bad, TOOLS)
                self.assertEqual(cm.exception.code, "INVALID_INPUT")
            run.assert_not_called()

    def test_nonpositive_unknown_or_nonfinite_timeout_is_invalid(self):
        with patch("format_core.probe._capture_probe") as run:
            for timeout in (0.0, -3, 10**400, None, True, float("inf"), float("nan")):
                with self.subTest(timeout=timeout), self.assertRaises(CoreError) as cm:
                    probe(SOURCE, TOOLS, timeout=timeout)
                self.assertEqual(cm.exception.code, "INVALID_INPUT")
            run.assert_not_called()

    def test_nonzero_exit_is_not_partial_success_and_truncates_diagnostics(self):
        with patch("format_core.probe._capture_probe", return_value=result(b'{}', b"omitted-prefix:" + b"x" * 5000 + b":end", 17)), \
             self.assertRaises(CoreError) as cm:
            probe(SOURCE, TOOLS)
        self.assertEqual(cm.exception.code, "PROBE_FAILED")
        self.assertIn("17", str(cm.exception))
        self.assertTrue(cm.exception.detail.endswith(":end"))
        self.assertNotIn("omitted-prefix", cm.exception.detail)
        self.assertLessEqual(len(cm.exception.detail), 2400)

    def test_timeout_missing_executable_and_invalid_json_are_distinct(self):
        err = subprocess.TimeoutExpired([TOOLS.ffprobe], 3, stderr=b"read blocked")
        with patch("format_core.probe._capture_probe", side_effect=err), self.assertRaises(CoreError) as cm:
            probe(SOURCE, TOOLS, timeout=3)
        self.assertEqual((cm.exception.code, cm.exception.detail), ("PROBE_TIMEOUT", "read blocked"))
        with patch("format_core.probe._capture_probe", side_effect=FileNotFoundError()), self.assertRaises(CoreError) as cm:
            probe(SOURCE, TOOLS)
        self.assertEqual(cm.exception.code, "TOOLS_MISSING")
        with patch("format_core.probe._capture_probe", return_value=result(b"{not JSON}")), self.assertRaises(CoreError) as cm:
            probe(SOURCE, TOOLS)
        self.assertEqual(cm.exception.code, "PROBE_FAILED")
        self.assertIn("JSON", str(cm.exception))

    def test_input_disappears_during_failed_probe(self):
        with patch("format_core.probe._stamp", side_effect=[SourceStamp(5, 2), FileNotFoundError()]), \
             patch("format_core.probe._capture_probe", return_value=result(stderr=b"read failed", returncode=1)), \
             self.assertRaises(CoreError) as cm:
            probe(SOURCE, TOOLS)
        self.assertEqual(cm.exception.code, "SOURCE_CHANGED")

    def test_source_size_mtime_or_disappearance_detected(self):
        for after in (SourceStamp(6, 2), SourceStamp(5, 3), FileNotFoundError()):
            with self.subTest(after=after), patch("format_core.probe._stamp", side_effect=[SourceStamp(5, 2), after]), \
                 patch("format_core.probe._capture_probe", return_value=result(b'{"streams": []}')), \
                 self.assertRaises(CoreError) as cm:
                probe(SOURCE, TOOLS)
            self.assertEqual(cm.exception.code, "SOURCE_CHANGED")


if __name__ == "__main__":
    unittest.main()
