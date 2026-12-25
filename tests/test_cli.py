"""Offline contract tests for the JSON Lines CLI adapter (`format_core.cli`)."""
import io
import json
import os
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from format_core import cli
from format_core.model import (Capabilities, Chapter, CoreError, Event, MediaInfo,
                               SourceStamp, Stream, Tools)


MUXERS = frozenset("mp4 mov matroska webm ipod mp3 flac wav opus ogg ac3 eac3 dts".split())
ENCODERS = frozenset("libx264 libvpx-vp9 libopus aac libmp3lame flac pcm_s16le".split())
CAPS = Capabilities(MUXERS, ENCODERS)
TOOLS = Tools("D:/tools/ffmpeg.exe", "D:/tools/ffprobe.exe")


def sample_media(name: str = "双语 样片.mkv", *, size: int = 4096, mtime_ns: int = 1_764_666_000_123_456_789) -> MediaInfo:
    return MediaInfo(
        source=Path("C:/media") / name,
        format_names=("matroska", "webm"),
        streams=(
            Stream(0, "video", "h264", width=1280, height=720, dispositions=("default",)),
            Stream(2, "audio", "aac", language="zho", title="中文", channels=2, sample_rate=48000),
            Stream(5, "audio", "aac", language="eng", title="英语", channels=2, sample_rate=48000),
            Stream(7, "subtitle", "ass", language="zho"),
            Stream(9, "video", "mjpeg", dispositions=("attached_pic",)),
        ),
        duration=12.5,
        chapters=(Chapter(0.0, 12.5, "正片"),),
        stamp=SourceStamp(size, mtime_ns),
    )


def run_cli(argv: list[str], *, env_dir: str | None = None) -> tuple[int, list[dict], str]:
    stdout = io.StringIO()
    stderr = io.StringIO()
    env = dict(os.environ)
    if env_dir is None:
        env.pop("FORMAT_FACTORY_FFMPEG_DIR", None)
    else:
        env["FORMAT_FACTORY_FFMPEG_DIR"] = env_dir
    with patch.dict(os.environ, env, clear=True), patch("sys.stdout", stdout), patch("sys.stderr", stderr):
        code = cli.main(argv)
    lines = [json.loads(line) for line in stdout.getvalue().splitlines() if line]
    return code, lines, stderr.getvalue()


class CliTests(unittest.TestCase):
    def test_probe_emits_flat_media_record_with_string_mtime_ns(self):
        media = sample_media()
        with patch("format_core.cli.discover_tools", return_value=TOOLS) as discover, \
             patch("format_core.cli.probe", return_value=media):
            code, rows, err = run_cli(["probe", "样片.mkv"])
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        discover.assert_called_once_with(None)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((row["v"], row["type"], row["input_index"], row["input"]), (1, "media", 0, "样片.mkv"))
        self.assertEqual(row["source"], str(media.source))
        self.assertEqual(row["stamp"], {"size": 4096, "mtime_ns": "1764666000123456789"})
        self.assertIsInstance(row["stamp"]["mtime_ns"], str)
        self.assertEqual([s["index"] for s in row["streams"]], [0, 2, 5, 7, 9])
        self.assertFalse(row["streams"][0]["attached_pic"])
        self.assertTrue(row["streams"][4]["attached_pic"])

    def test_plan_ready_and_blocked_status_and_fingerprint_changes_on_stamp(self):
        media = sample_media()
        with patch("format_core.cli.discover_tools", return_value=TOOLS), \
             patch("format_core.cli.capabilities", return_value=CAPS), \
             patch("format_core.cli.probe", return_value=media):
            ok_code, ok_rows, _ = run_cli(["plan", "--mode", "extract", "--stream", "5", "样片.mkv"])
            same_code, same_rows, _ = run_cli(["plan", "样片.mkv", "--mode", "extract", "--stream", "5"])
            bad_code, bad_rows, _ = run_cli(["plan", "--mode", "extract", "--target", "mp3", "--stream", "5", "样片.mkv"])
        self.assertEqual((ok_code, same_code, bad_code), (0, 0, 1))
        self.assertEqual(ok_rows[0]["plan_id"], same_rows[0]["plan_id"])
        self.assertRegex(ok_rows[0]["plan_id"], r"^[0-9a-f]{64}$")
        self.assertTrue(ok_rows[0]["ready"])
        self.assertEqual(ok_rows[0]["excluded"], [0, 2, 7, 9])
        self.assertEqual(ok_rows[0]["outputs"][0]["tracks"], [{
            "index": 5, "kind": "audio", "input_codec": "aac", "codec": "aac", "action": "copy", "encoder": None
        }])
        self.assertFalse(bad_rows[0]["ready"])
        self.assertEqual(bad_rows[0]["outputs"], [])
        self.assertEqual(bad_rows[0]["issues"][0]["code"], "TRANSCODE_REQUIRED")
        self.assertEqual(bad_rows[0]["issues"][0]["index"], 5)

        changed = sample_media(size=4097)
        with patch("format_core.cli.discover_tools", return_value=TOOLS), \
             patch("format_core.cli.capabilities", return_value=CAPS), \
             patch("format_core.cli.probe", return_value=changed):
            _, changed_rows, _ = run_cli(["plan", "--mode", "extract", "--stream", "5", "样片.mkv"])
        self.assertNotEqual(changed_rows[0]["plan_id"], ok_rows[0]["plan_id"])

    def test_run_expect_plan_match_mismatch_and_blocked(self):
        media = sample_media()
        with patch("format_core.cli.discover_tools", return_value=TOOLS), \
             patch("format_core.cli.capabilities", return_value=CAPS), \
             patch("format_core.cli.probe", return_value=media):
            _, plan_rows, _ = run_cli(["plan", "--mode", "extract", "--stream", "5", "a.mkv"])
        token = plan_rows[0]["plan_id"]
        out_path = Path("C:/out/双语 样片.a5.m4a")

        def fake_run(plan, tools, out_dir, *, on_event, cancel):
            self.assertEqual(out_dir, "C:/out")
            on_event(Event("started", 0))
            on_event(Event("progress", 0, seconds=6.25, fraction=0.5, output_bytes=512, speed="4x"))
            on_event(Event("published", 0, fraction=1.0, path=out_path))
            return (out_path,)

        with patch("format_core.cli.discover_tools", return_value=TOOLS), \
             patch("format_core.cli.capabilities", return_value=CAPS), \
             patch("format_core.cli.probe", return_value=media), \
             patch("format_core.cli.run_plan", side_effect=fake_run) as run_mock:
            code, rows, _ = run_cli(["run", "--mode", "extract", "--stream", "5", "--out-dir", "C:/out",
                                     "--expect-plan", token, "a.mkv"])
        self.assertEqual(code, 0)
        run_mock.assert_called_once()
        self.assertEqual([r["type"] for r in rows], ["plan", "event", "event", "event", "result"])
        self.assertEqual(rows[-1], {
            "v": 1, "type": "result", "input_index": 0, "input": "a.mkv",
            "ok": True, "plan_id": token, "published": [str(out_path)], "error": None,
        })

        # Source changes before run: PLAN_CHANGED, never launches run_plan.
        with patch("format_core.cli.discover_tools", return_value=TOOLS), \
             patch("format_core.cli.capabilities", return_value=CAPS), \
             patch("format_core.cli.probe", return_value=sample_media(size=9999)), \
             patch("format_core.cli.run_plan") as run_mock:
            code, rows, _ = run_cli(["run", "--mode", "extract", "--stream", "5", "--expect-plan", token, "a.mkv"])
        self.assertEqual(code, 1)
        run_mock.assert_not_called()
        self.assertEqual([r["type"] for r in rows], ["plan", "result"])
        self.assertEqual(rows[-1]["ok"], False)
        self.assertEqual(rows[-1]["error"]["code"], "PLAN_CHANGED")

        # Blocked plan on run: PLAN_BLOCKED, never launches run_plan.
        with patch("format_core.cli.discover_tools", return_value=TOOLS), \
             patch("format_core.cli.capabilities", return_value=CAPS), \
             patch("format_core.cli.probe", return_value=media), \
             patch("format_core.cli.run_plan") as run_mock:
            code, rows, _ = run_cli(["run", "--mode", "remux", "--target", "mp4", "a.mkv"])
        self.assertEqual(code, 1)
        run_mock.assert_not_called()
        self.assertEqual([r["type"] for r in rows], ["plan", "result"])
        self.assertEqual(rows[-1]["error"]["code"], "PLAN_BLOCKED")

    def test_batch_continues_after_item_error_and_blocked_plan(self):
        good = sample_media("good.mkv")
        good_no_sub = replace(good, streams=good.streams[:3])
        out_path = Path("C:/out/good.mp4")

        def fake_probe(arg, tools):
            if arg == "missing.mkv":
                raise CoreError("INVALID_INPUT", "文件不存在")
            if arg == "blocked.mkv":
                return good  # contains ASS subtitle -> blocked for mp4
            return good_no_sub

        with patch("format_core.cli.discover_tools", return_value=TOOLS), \
             patch("format_core.cli.capabilities", return_value=CAPS), \
             patch("format_core.cli.probe", side_effect=fake_probe), \
             patch("format_core.cli.run_plan", return_value=(out_path,)) as run_mock:
            code, rows, _ = run_cli(["run", "--mode", "remux", "--target", "mp4",
                                     "missing.mkv", "blocked.mkv", "good.mkv"])
        self.assertEqual(code, 1)
        run_mock.assert_called_once()
        results = [r for r in rows if r["type"] == "result"]
        self.assertEqual([(r["input_index"], r["input"], r["ok"]) for r in results],
                         [(0, "missing.mkv", False), (1, "blocked.mkv", False), (2, "good.mkv", True)])
        self.assertEqual(results[0]["error"]["code"], "INVALID_INPUT")
        self.assertEqual(results[1]["error"]["code"], "PLAN_BLOCKED")
        self.assertEqual(results[2]["published"], [str(out_path)])

    def test_tools_dir_precedence_and_missing_tools_reports_each_input(self):
        media = sample_media()
        with patch("format_core.cli.discover_tools", return_value=TOOLS) as discover, \
             patch("format_core.cli.probe", return_value=media):
            run_cli(["probe", "a.mkv"], env_dir="D:/env-ffmpeg")
            discover.assert_called_with("D:/env-ffmpeg")
            run_cli(["probe", "--tools-dir", "D:/arg-ffmpeg", "a.mkv"], env_dir="D:/env-ffmpeg")
            discover.assert_called_with("D:/arg-ffmpeg")

        with patch("format_core.cli.discover_tools", side_effect=CoreError("TOOLS_MISSING", "未找到工具")):
            code, rows, _ = run_cli(["probe", "a.mkv", "b.mkv"])
        self.assertEqual(code, 1)
        self.assertEqual([(r["type"], r["input_index"], r["code"]) for r in rows],
                         [("error", 0, "TOOLS_MISSING"), ("error", 1, "TOOLS_MISSING")])

    def test_cancel_stops_batch_preserves_published_and_exits_130(self):
        media = sample_media()
        first_file = Path("C:/out/a.a2.m4a")

        def cancel_midway(plan, tools, out_dir, *, on_event, cancel):
            on_event(Event("published", 0, fraction=1.0, path=first_file))
            err = CoreError("CANCELLED", "任务已取消。")
            err.published = (first_file,)
            raise err

        with patch("format_core.cli.discover_tools", return_value=TOOLS), \
             patch("format_core.cli.capabilities", return_value=CAPS), \
             patch("format_core.cli.probe", return_value=media) as probe_mock, \
             patch("format_core.cli.run_plan", side_effect=cancel_midway):
            code, rows, _ = run_cli(["run", "--mode", "extract", "a.mkv", "b.mkv"])
        self.assertEqual(code, 130)
        self.assertEqual(probe_mock.call_count, 1)  # b.mkv was never started
        last = rows[-1]
        self.assertEqual(last["type"], "result")
        self.assertFalse(last["ok"])
        self.assertEqual(last["error"]["code"], "CANCELLED")
        self.assertEqual(last["published"], [str(first_file)])

    def test_cancel_between_completed_first_item_and_second_item(self):
        media = sample_media()
        first_file = Path("C:/out/a.a5.m4a")

        def finish_and_interrupt(plan, tools, out_dir, *, on_event, cancel):
            on_event(Event("published", 0, fraction=1.0, path=first_file))
            cancel.set()
            return (first_file,)

        with patch("format_core.cli.discover_tools", return_value=TOOLS), \
             patch("format_core.cli.capabilities", return_value=CAPS), \
             patch("format_core.cli.probe", return_value=media) as probe_mock, \
             patch("format_core.cli.run_plan", side_effect=finish_and_interrupt):
            code, rows, _ = run_cli(["run", "--mode", "extract", "--stream", "5", "a.mkv", "b.mkv"])
        self.assertEqual(code, 130)
        self.assertEqual(probe_mock.call_count, 1)
        results = [r for r in rows if r["type"] == "result"]
        self.assertEqual(len(results), 1)
        self.assertTrue(results[0]["ok"])
        self.assertEqual(results[0]["published"], [str(first_file)])

    def test_help_and_usage_errors_keep_stdout_clean(self):
        for argv, expected in (
            (["--help"], 0),
            (["run", "--help"], 0),
            ([], 2),
            (["plan", "a.mkv"], 2),
            (["plan", "--mode", "extract", "--stream", "abc", "a.mkv"], 2),
            (["plan", "--mode", "extract", "--stream", "-1", "a.mkv"], 2),
            (["run", "--mode", "extract", "--expect-plan", "not-sha256", "a.mkv"], 2),
            (["run", "--mode", "extract", "--expect-plan", "0" * 64, "a.mkv", "b.mkv"], 2),
        ):
            with self.subTest(argv=argv):
                code, rows, err = run_cli(argv)
                self.assertEqual(code, expected)
                self.assertEqual(rows, [])
                self.assertTrue(err.strip())

    def test_tools_subcommand_reports_paths_capabilities_and_errors(self):
        with patch("format_core.cli.discover_tools", return_value=TOOLS) as discover, \
             patch("format_core.cli.capabilities", return_value=CAPS):
            code, rows, err = run_cli(["tools", "--tools-dir", "D:/ffmpeg/bin"])
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        discover.assert_called_once_with("D:/ffmpeg/bin")
        self.assertEqual(rows, [{
            "v": 1, "type": "tools",
            "ffmpeg": TOOLS.ffmpeg, "ffprobe": TOOLS.ffprobe,
            "muxers": sorted(CAPS.muxers), "encoders": sorted(CAPS.encoders),
        }])

        with patch("format_core.cli.discover_tools", side_effect=CoreError("TOOLS_MISSING", "找不到工具")):
            code, rows, _ = run_cli(["tools"])
        self.assertEqual(code, 1)
        self.assertEqual(rows, [{"v": 1, "type": "error", "code": "TOOLS_MISSING", "message": "找不到工具", "detail": ""}])

    def test_broken_pipe_in_event_listener_sets_cancel_and_exits_1(self):
        media = sample_media()
        saw_cancel = []

        def fake_run(plan, tools, out_dir, *, on_event, cancel):
            try:
                on_event(Event("started", 0))
            except BrokenPipeError:
                pass
            saw_cancel.append(cancel.is_set())
            raise CoreError("CANCELLED", "任务已取消。")

        with patch("format_core.cli.discover_tools", return_value=TOOLS), \
             patch("format_core.cli.capabilities", return_value=CAPS), \
             patch("format_core.cli.probe", return_value=media), \
             patch("format_core.cli.run_plan", side_effect=fake_run), \
             patch("format_core.cli._record", side_effect=[None, BrokenPipeError(), BrokenPipeError()]):
            code, _, _ = run_cli(["run", "--mode", "extract", "--stream", "5", "a.mkv"])
        self.assertEqual(code, 1)
        self.assertEqual(saw_cancel, [True])

    def test_utf8_binary_stdout_writes_raw_utf8_bytes(self):
        raw = io.BytesIO()
        wrapper = io.TextIOWrapper(raw, encoding="gbk")
        cli._utf8(wrapper, '{"text":"中文与🎵"}\n')
        self.assertEqual(raw.getvalue().decode("utf-8"), '{"text":"中文与🎵"}\n')


if __name__ == "__main__":
    unittest.main()
