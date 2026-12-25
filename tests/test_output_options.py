"""Output and replacement safety. All Shell operations are isolated test doubles."""
import io
import os
import tempfile
import threading
import unittest
from contextlib import redirect_stderr
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image
from pydantic import ValidationError

from format_core import cli, workbench
from format_core.execute import run_plan
from format_core.model import CoreError, MediaInfo, OutputSpec, Plan, Request, SourceStamp, Stream, Tools, TrackAction
from format_core.output import SourceReplacement


class OutputTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="easyformat-output-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.trash = self.root / "test-trash"
        self.trash.mkdir()
        self.src = self.root / "源 片.MKV"
        self.src.write_bytes(b"original")
        st = self.src.stat()
        self.media = MediaInfo(self.src, ("matroska",), (Stream(0, "video", "h264"),),
                               duration=5, stamp=SourceStamp(st.st_size, st.st_mtime_ns))
        spec = OutputSpec("mp4", "mp4", (TrackAction(0, "video", "h264", "h264"),), True)
        self.plan = Plan(self.media, Request("remux", "mp4"), (spec,))
        self.output = self.src.with_suffix(".mp4")
        self.events = []
        self.shell = self.enterContext(patch("format_core.output.recycle_file", side_effect=self.recycle))
        self.enterContext(patch("format_core.execute._run_ffmpeg", side_effect=self.encode))
        self.probe = self.enterContext(patch("format_core.execute.probe", side_effect=self.inspect))

    def recycle(self, path, expected):
        if not os.path.samestat(expected, path.stat()):
            raise AssertionError("identity changed")
        path.rename(self.trash / path.name)
        return True

    def encode(self, argv, cancel, progress, **kwargs):
        if argv[-2:] == ["null", "-"]:
            return
        Path(argv[-1]).write_bytes(b"product")

    def inspect(self, path, tools):
        info = path.stat()
        return replace(self.media, source=path, stamp=SourceStamp(info.st_size, info.st_mtime_ns),
                       format_names=("mp4",) if path.suffix == ".mp4" else ("matroska",))

    def convert(self, plan=None, **options):
        return run_plan(plan or self.plan, Tools(), self.root, overwrite_source=True, on_event=self.events.append,
                        **options)[0]

    def check_original(self):
        self.assertEqual(self.src.read_bytes(), b"original")
        self.assertFalse(list(self.root.glob(".easyformat-original-*")))

    def test_source_folder_alone_and_default_are_non_destructive(self):
        self.output.write_bytes(b"unrelated")
        self.assertEqual(run_plan(self.plan, Tools(), self.root)[0].name, "源 片 (2).mp4")
        self.assertEqual(run_plan(self.plan, Tools())[0].parent, self.root / "已转换")
        self.assertEqual(self.output.read_bytes(), b"unrelated")
        self.shell.assert_not_called()
        self.check_original()

    def test_other_suffix_never_replaces_existing_product(self):
        self.output.write_bytes(b"unrelated")
        out = self.convert()
        self.assertEqual(out.name, "源 片 (2).mp4")
        self.assertEqual(out.read_bytes(), b"product")
        self.assertEqual(self.output.read_bytes(), b"unrelated")
        self.assertFalse(self.src.exists())
        self.assertEqual((self.trash / self.src.name).read_bytes(), b"original")
        self.assertEqual(self.events[-1].path, out)
        self.assertIn("回收站找回", self.events[-1].source_notice)
        self.assertFalse(list(self.root.glob(".easyformat-original-*")))

    def test_same_suffix_preserves_filename_and_case(self):
        other = self.root / "源 片 (2).mkv"
        other.write_bytes(b"other")
        spec = replace(self.plan.outputs[0], format="mkv", muxer="matroska")
        out = self.convert(replace(self.plan, outputs=(spec,), request=Request("remux", "mkv")))
        self.assertEqual(out.name, self.src.name)
        self.assertEqual(self.src.read_bytes(), b"product")
        self.assertEqual((self.trash / self.src.name).read_bytes(), b"original")
        self.assertEqual(other.read_bytes(), b"other")
        self.assertEqual(self.events[-1].path, self.src)
        self.assertFalse(list(self.root.glob(".easyformat-original-*")))

    def test_recycle_unavailable(self):
        self.shell.side_effect = None
        self.shell.return_value = False
        self.assertEqual(self.convert().read_bytes(), b"product")
        self.assertIn("保留原文件", self.events[-1].source_notice)
        self.check_original()

    def test_ambiguous_recycle_restores_from_link(self):
        def fail(path, expected):
            self.recycle(path, expected)
            raise OSError("ambiguous")
        self.shell.side_effect = fail
        self.assertEqual(self.convert().read_bytes(), b"product")
        self.check_original()

    def test_unrelated_file_created_during_move_is_never_replaced(self):
        def conflict(path, expected):
            self.recycle(path, expected)
            path.write_bytes(b"new owner")
            return True
        self.shell.side_effect = conflict
        spec = replace(self.plan.outputs[0], format="mkv", muxer="matroska")
        out = self.convert(replace(self.plan, outputs=(spec,), request=Request("remux", "mkv")))
        self.assertEqual(self.src.read_bytes(), b"new owner")
        self.assertNotEqual(out, self.src)
        self.assertEqual(out.read_bytes(), b"product")
        self.assertIn("另存", self.events[-1].source_notice)

    def test_unknown_duration_saves_separately_without_recycling(self):
        self.probe.side_effect = lambda path, tools: replace(self.inspect(path, tools), duration=None)
        self.assertEqual(self.convert().read_bytes(), b"product")
        self.assertIn("时长", self.events[-1].source_notice)
        self.shell.assert_not_called()
        self.check_original()

    def test_unexpected_frame_drops_preserve_original(self):
        def dropped(argv, cancel, progress):
            self.encode(argv, cancel, progress)
            progress({"drop_frames": "3", "progress": "end"})

        with patch("format_core.execute._run_ffmpeg", dropped):
            self.assertEqual(self.convert().read_bytes(), b"product")
        self.assertIn("丢帧", self.events[-1].source_notice)
        self.shell.assert_not_called()
        self.check_original()

    def test_tail_decode_failure_preserves_source_and_reports_reason(self):
        attempts = []

        def fail_tail(argv, cancel, progress, **kwargs):
            attempts.append(argv)
            if "-ss" in argv:
                raise CoreError("FFMPEG_FAILED", "tail error")
            self.encode(argv, cancel, progress, **kwargs)

        with patch("format_core.execute._run_ffmpeg", fail_tail):
            self.assertEqual(self.convert().read_bytes(), b"product")
        self.assertEqual(len(attempts), 3)
        self.assertIn("empty_output_stream", attempts[-1])
        self.assertIn("首尾", self.events[-1].source_notice)
        self.shell.assert_not_called()
        self.check_original()

    def test_cancel_during_sample_does_not_publish_or_recycle(self):
        stop = threading.Event()

        def cancel_tail(argv, cancel, progress, **kwargs):
            if "-ss" in argv:
                stop.set()
                raise CoreError("CANCELLED", "cancelled")
            self.encode(argv, cancel, progress, **kwargs)

        with patch("format_core.execute._run_ffmpeg", cancel_tail), self.assertRaises(CoreError) as error:
            self.convert(cancel=stop)
        self.assertEqual(error.exception.code, "CANCELLED")
        self.assertFalse(self.output.exists())
        self.shell.assert_not_called()
        self.check_original()

    def test_unmistakable_truncation_rejects_output_before_replacement(self):
        self.probe.side_effect = lambda path, tools: replace(self.inspect(path, tools), duration=1)
        with self.assertRaises(CoreError) as error:
            self.convert()
        self.assertEqual(error.exception.code, "VERIFY_FAILED")
        self.assertFalse(self.output.exists())
        self.shell.assert_not_called()
        self.check_original()

    def test_no_backup_available_preserves_both(self):
        guard = SourceReplacement(self.plan, self.root)
        self.output.write_bytes(b"valid")
        with patch("format_core.output.os.link", side_effect=OSError("unsupported")):
            out, notice = guard.commit(self.output, None, verified=self.output.stat())
        self.assertIn("保留原文件", notice)
        self.assertEqual(out.read_bytes(), b"valid")
        self.shell.assert_not_called()
        self.check_original()

    def test_cancel_and_failure_never_move_source(self):
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(CoreError):
            self.convert(cancel=cancel)
        self.probe.side_effect = CoreError("VERIFY_FAILED", "invalid media")
        with self.assertRaises(CoreError):
            self.convert()
        self.assertFalse(self.output.exists())
        self.shell.assert_not_called()
        self.check_original()

    def test_identity_change_even_with_same_stamp_and_late_cancel(self):
        guard = SourceReplacement(self.plan, self.root)
        self.output.write_bytes(b"valid")
        cancel = threading.Event()
        cancel.set()
        guard.commit(self.output, cancel, verified=self.output.stat())
        self.shell.assert_not_called()
        st = self.src.stat()
        self.src.rename(self.root / "changed.mkv")
        self.src.write_bytes(b"changed!")
        os.utime(self.src, ns=(st.st_atime_ns, st.st_mtime_ns))
        guard.commit(self.output, None, verified=self.output.stat())
        self.shell.assert_not_called()
        self.assertEqual(self.src.read_bytes(), b"changed!")

    def test_partial_and_split_jobs_blocked_before_conversion(self):
        for plan in (replace(self.plan, excluded=(0,)), replace(self.plan, outputs=self.plan.outputs * 2),
                     replace(self.plan, request=Request("extract")),
                     replace(self.plan, media=replace(self.media, streams=(Stream(0, "document", "pdf"),))),
                     replace(self.plan, media=replace(self.media, streams=(
                         Stream(0, "image", "gif", dispositions=("animated",)),)))):
            with self.subTest(plan=plan), self.assertRaises(CoreError) as err:
                self.convert(plan)
            self.assertEqual(err.exception.code, "OVERWRITE_UNSAFE")
        with self.assertRaises(CoreError):
            run_plan(self.plan, Tools(), self.trash, overwrite_source=True)
        self.shell.assert_not_called()
        self.check_original()

    def test_explicit_boolean_and_destination_required(self):
        item = dict(item_id="1", path=str(self.src), request={"mode": "remux", "target": "mp4"})
        with self.assertRaises(ValidationError):
            workbench.StartJobPayload(items=[item], source_folder=True, overwrite_source="true")
        service = workbench.create_workbench()
        for payload, message in (
            (dict(items=[item], source_folder=True, out_dir=str(self.root)), "自定义目录"),
            (dict(items=[item], overwrite_source=True), "原文件夹"),
            (dict(items=[item, dict(item, item_id="2")], source_folder=True, overwrite_source=True), "重复"),
        ):
            with self.subTest(payload=payload), self.assertRaisesRegex(workbench.WorkbenchError, message):
                service.start_job(workbench.StartJobPayload(**payload))
        with redirect_stderr(io.StringIO()):
            for args in (["--overwrite-source"], ["--source-folder", "--out-dir", str(self.root)]):
                self.assertEqual(cli.main(["run", "--mode", "remux", "--target", "mp4", *args, str(self.src)]), 2)

    def batch(self, files, target, overwrite=False):
        service = workbench.create_workbench()
        with patch.object(service, "_resolve_tools", return_value=(Mock(), None, None)):
            items = []
            for i, path in enumerate(files):
                preview = workbench.PlanPayload(path=str(path), request={"mode": "transcode", "target": target})
                token = service.build_plan(preview)["plan"]["plan_id"]
                items.append(dict(item_id=str(i), **preview.model_dump(), expect_plan=token))
            payload = workbench.StartJobPayload(items=items, source_folder=True, overwrite_source=overwrite)
            job_id = service.start_job(payload)["job_id"]
            self.assertTrue(service.find_job(job_id).finished.wait(10))
            events, _ = service.snapshot_job(job_id)
            results = [e for _, e in events if e["type"] == "result"]
            self.assertEqual(len(results), len(files))
            self.assertTrue(all(r["ok"] for r in results), results)
            return [e["event"] for _, e in events if e.get("event", {}).get("kind") == "published"]

    def test_batch_uses_separate_source_directories(self):
        sources = [self.root / d / "图片.png" for d in ("a", "b")]
        for path in sources:
            path.parent.mkdir()
            Image.new("RGB", (10, 15), "blue").save(path)
        events = self.batch(sources, "jpg")
        self.assertEqual({Path(e["path"]) for e in events}, {p.with_suffix(".jpg") for p in sources})
        self.assertTrue(all("source_notice" not in e for e in events))
        self.assertTrue(all(p.exists() for p in sources))
        self.shell.assert_not_called()

    def test_image_and_spreadsheet_publish_and_notify(self):
        photo = self.root / "照片.png"
        Image.new("RGB", (30, 20), "red").save(photo)
        table = self.root / "表格.csv"
        table.write_text("A,B\n1,2\n", encoding="utf-8")
        for path, target in ((photo, "jpg"), (table, "xlsx")):
            old = path.read_bytes()
            event, = self.batch([path], target, True)
            self.assertIn("回收站找回", event["source_notice"])
            self.assertTrue(Path(event["path"]).is_file())
            self.assertEqual((self.trash / path.name).read_bytes(), old)
            self.assertFalse(path.exists())
        self.assertFalse(list(self.root.glob(".easyformat-original-*")))

    def test_unreadable_generated_document_keeps_source(self):
        table = self.root / "表格.csv"
        table.write_text("A,B\n1,2\n", encoding="utf-8")
        out = table.with_suffix(".xlsx")
        out.write_bytes(b"invalid zip")
        with patch.object(workbench, "convert_doc", return_value=(out,)):
            event, = self.batch([table], "xlsx", True)
        self.assertIn("保留原文件", event["source_notice"])
        self.assertTrue(table.exists())
        self.shell.assert_not_called()
