"""Tests for embedded engine auto-discovery and built-in document/spreadsheet conversion."""
from __future__ import annotations

import csv
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import docx
import fitz
import openpyxl
from PIL import Image

from format_core import Request
from format_core.doc_core import convert_doc, plan_doc, probe_doc
from format_core.engines import bundled_ffmpeg_dir, engine_summary
from format_core.image_core import convert_image, plan_image, probe_image


class EngineDiscoveryTests(unittest.TestCase):
    def test_bundled_ffmpeg_dir_finds_engines_ffmpeg_bin(self):
        with tempfile.TemporaryDirectory(prefix="format-eng-") as tmp:
            root = Path(tmp)
            self.assertIsNone(bundled_ffmpeg_dir(root))
            bin_dir = root / "engines" / "ffmpeg" / "bin"
            bin_dir.mkdir(parents=True)
            for name in ("ffmpeg.exe", "ffprobe.exe"):
                (bin_dir / name).write_bytes(b"stub")
            self.assertEqual(bundled_ffmpeg_dir(root), bin_dir)
            summary = engine_summary(root)
            self.assertTrue(summary["ffmpeg_bundled"]["available"])


class BuiltinDocTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="format-doc-test-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_pdf_to_png_and_image_to_pdf_round_trip(self):
        src_img = self.root / "图.png"
        Image.new("RGBA", (80, 60), (20, 120, 200, 180)).save(src_img, format="PNG")
        img_info = probe_image(src_img)
        img_plan = plan_image(img_info, Request("transcode", "pdf"))
        self.assertTrue(img_plan.ready, img_plan.issues)
        pdf_path, = convert_image(img_plan, out_dir=self.root / "out")
        self.assertEqual(pdf_path.suffix, ".pdf")
        self.assertTrue(pdf_path.is_file())

        pdf_info = probe_doc(pdf_path)
        self.assertEqual(pdf_info.streams[0].kind, "document")
        self.assertEqual(pdf_info.streams[0].codec, "pdf")
        pdf_plan = plan_doc(pdf_info, Request("transcode", "png"))
        self.assertTrue(pdf_plan.ready, pdf_plan.issues)
        png_path, = convert_doc(pdf_plan, out_dir=self.root / "out2")
        self.assertEqual(png_path.suffix, ".png")
        with Image.open(png_path) as rendered:
            self.assertEqual(rendered.format, "PNG")
            self.assertGreater(rendered.width, 0)

    def test_docx_to_txt_and_markdown(self):
        src = self.root / "报告.docx"
        d = docx.Document()
        d.add_heading("标题一", level=1)
        d.add_paragraph("正文内容。")
        t = d.add_table(rows=2, cols=2)
        t.cell(0, 0).text, t.cell(0, 1).text = "列A", "列B"
        t.cell(1, 0).text, t.cell(1, 1).text = "1", "2"
        d.save(str(src))

        info = probe_doc(src)
        for target, expect_text in (("txt", "正文内容。"), ("md", "# 标题一")):
            with self.subTest(target=target):
                plan = plan_doc(info, Request("transcode", target))
                self.assertTrue(plan.ready, plan.issues)
                out, = convert_doc(plan, out_dir=self.root / "out")
                content = out.read_text(encoding="utf-8")
                self.assertIn(expect_text, content)

    def test_xlsx_to_csv_and_csv_to_xlsx(self):
        src = self.root / "清单.xlsx"
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["名称", "数量"])
        ws.append(["样片", 3])
        wb.save(src)

        xlsx_info = probe_doc(src)
        csv_plan = plan_doc(xlsx_info, Request("transcode", "csv"))
        self.assertTrue(csv_plan.ready, csv_plan.issues)
        csv_path, = convert_doc(csv_plan, out_dir=self.root / "out")
        with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
            rows = list(csv.reader(f))
        self.assertEqual(rows, [["名称", "数量"], ["样片", "3"]])

        csv_info = probe_doc(csv_path)
        xlsx_plan = plan_doc(csv_info, Request("transcode", "xlsx"))
        self.assertTrue(xlsx_plan.ready, xlsx_plan.issues)
        xlsx_out, = convert_doc(xlsx_plan, out_dir=self.root / "out2")
        wb2 = openpyxl.load_workbook(xlsx_out, read_only=True)
        try:
            self.assertEqual(list(wb2.active.iter_rows(values_only=True)), [("名称", "数量"), ("样片", "3")])
        finally:
            wb2.close()

    def test_legacy_doc_without_libreoffice_blocks_cleanly(self):
        src = self.root / "旧文档.doc"
        src.write_bytes(b"stub")
        info = probe_doc(src)
        with patch("format_core.doc_core.find_libreoffice", return_value=None):
            plan = plan_doc(info, Request("transcode", "docx"))
        self.assertFalse(plan.ready)
        self.assertEqual(plan.issues[0].code, "ENGINE_MISSING")
        self.assertIn("LibreOffice", plan.issues[0].message)
