"""Built-in document & spreadsheet conversion (base layer) plus optional LibreOffice bridge.

Base layer (always available via bundled Python packages):
  - PDF  -> PNG / JPG (page rendering via PyMuPDF)
  - DOCX -> TXT / MD  (structured text extraction via python-docx)
  - XLSX -> CSV       (active sheet export via openpyxl)
  - CSV  -> XLSX      (tabular import via openpyxl)

Optional full Office layer (enabled automatically when engines/libreoffice/program/soffice.exe is present):
  - DOC / DOCX / ODT / RTF -> DOCX / PDF / ODT / RTF
"""
from __future__ import annotations

import csv
import os
import stat
import subprocess
import tempfile
from pathlib import Path

from .engines import find_libreoffice
from .model import CoreError, Issue, MediaInfo, OutputSpec, Plan, Request, SourceStamp, Stream, TrackAction
from .output import note_publication

DOC_INPUT_EXTENSIONS = frozenset({"pdf", "docx", "doc", "odt", "rtf", "xlsx", "csv"})
DOC_OUTPUT_FORMATS = frozenset({"png", "jpg", "txt", "md", "csv", "xlsx", "docx", "pdf", "odt", "rtf"})
_OFFICE_TARGETS = frozenset({"docx", "pdf", "odt", "rtf"})
_WINDOWS_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def is_doc_path(path: str | Path) -> bool:
    return Path(path).suffix.lower().lstrip(".") in DOC_INPUT_EXTENSIONS


def _stamp(path: Path) -> SourceStamp:
    st = path.stat()
    if not stat.S_ISREG(st.st_mode):
        raise ValueError("不是常规文件")
    return SourceStamp(st.st_size, st.st_mtime_ns)


def probe_doc(path: str | Path) -> MediaInfo:
    try:
        source = Path(os.fspath(path)).expanduser().resolve(strict=True)
        before = _stamp(source)
    except (OSError, TypeError, ValueError) as exc:
        raise CoreError("INVALID_INPUT", "无法读取文档，请选择存在的本地常规文件。", detail=str(exc)) from exc

    ext = source.suffix.lower().lstrip(".")
    title = ext.upper()
    if ext == "pdf":
        import fitz

        try:
            with fitz.open(source) as doc:
                title = f"{len(doc)} 页 PDF"
        except Exception as exc:
            raise CoreError("PROBE_FAILED", "无法解析该 PDF 文件。", detail=str(exc)) from exc
    elif ext == "docx":
        import docx

        try:
            d = docx.Document(str(source))
            title = f"{len(d.paragraphs)} 段落 · {len(d.tables)} 表格"
        except Exception as exc:
            raise CoreError("PROBE_FAILED", "无法解析该 DOCX 文档。", detail=str(exc)) from exc
    elif ext == "xlsx":
        import openpyxl

        try:
            wb = openpyxl.load_workbook(source, read_only=True, data_only=True)
            try:
                title = f"{len(wb.sheetnames)} 个工作表（默认导出：{wb.sheetnames[0]}）"
            finally:
                wb.close()
        except Exception as exc:
            raise CoreError("PROBE_FAILED", "无法解析该 XLSX 工作簿。", detail=str(exc)) from exc
    elif ext == "csv":
        title = "CSV 表格文本"
    elif ext in ("doc", "odt", "rtf"):
        title = f"{ext.upper()} 办公文档（需 LibreOffice 扩展层）"

    stream = Stream(index=0, kind="document", codec=ext, title=title)
    return MediaInfo(source=source, format_names=(ext,), streams=(stream,), duration=None, chapters=(), stamp=before)


def plan_doc(media: MediaInfo, request: Request) -> Plan:
    issues: list[Issue] = []
    if not media.streams or media.streams[0].kind != "document":
        return Plan(media, request, (), (Issue("NOT_DOCUMENT", "源文件不是受支持的文档或表格。"),), ())

    src_ext = media.streams[0].codec
    target = (request.target or "").strip().lower()
    if target == "jpeg":
        target = "jpg"

    allowed_builtin: dict[str, set[str]] = {
        "pdf": {"png", "jpg"},
        "docx": {"txt", "md"},
        "xlsx": {"csv"},
        "csv": {"xlsx"},
    }
    office_sources = {"doc", "docx", "odt", "rtf"}

    if target in allowed_builtin.get(src_ext, set()):
        action = TrackAction(0, "document", src_ext, target, encoder=f"builtin-{src_ext}-to-{target}")
        return Plan(media, request, (OutputSpec(target, target, (action,), keep_chapters=False),), (), ())

    if src_ext in office_sources and target in _OFFICE_TARGETS and target != src_ext:
        soffice = find_libreoffice()
        if soffice is None:
            issues.append(Issue(
                "ENGINE_MISSING",
                f"{src_ext.upper()} 转 {target.upper()} 需要 LibreOffice 办公扩展层；请将便携版放入 engines\\libreoffice\\program\\soffice.exe 或安装 LibreOffice。",
                0,
            ))
            return Plan(media, request, (), tuple(issues), ())
        action = TrackAction(0, "document", src_ext, target, encoder="libreoffice")
        return Plan(media, request, (OutputSpec(target, target, (action,), keep_chapters=False),), (), ())

    issues.append(Issue("INVALID_TARGET", f"当前不支持将 {src_ext.upper()} 转换为 {target.upper() or '该格式'}。", 0))
    return Plan(media, request, (), tuple(issues), ())


def _publish(staged: Path, folder: Path, stem: str, ext: str, suffix: str = "") -> Path:
    for number in range(1, 10001):
        dup = "" if number == 1 else f" ({number})"
        candidate = folder / f"{stem}{suffix}{dup}.{ext}"
        try:
            if os.name == "nt":
                os.rename(staged, candidate)
            else:
                os.link(staged, candidate)
        except FileExistsError:
            continue
        note_publication(candidate)
        return candidate
    raise CoreError("NAME_CONFLICT", "同名文件过多，请选择其他输出目录。")


def convert_doc(plan: Plan, out_dir: str | Path | None = None) -> tuple[Path, ...]:
    if not plan.ready:
        raise CoreError("PLAN_BLOCKED", "文档转换计划未通过检查。", detail="; ".join(i.message for i in plan.issues))
    spec = plan.outputs[0]
    action = spec.tracks[0]
    src = plan.media.source
    directory = (Path(out_dir) if out_dir is not None else src.parent / "已转换").resolve()
    directory.mkdir(parents=True, exist_ok=True)
    published: list[Path] = []

    with tempfile.TemporaryDirectory(prefix=".format-doc-", dir=directory) as stage:
        stage_dir = Path(stage)
        if action.encoder == "libreoffice":
            soffice = find_libreoffice()
            if soffice is None:
                raise CoreError("ENGINE_MISSING", "找不到 LibreOffice（soffice.exe）。")
            profile = stage_dir / "lo-profile"
            proc = subprocess.run(
                [str(soffice), f"-env:UserInstallation={profile.as_uri()}", "--headless", "--norestore",
                 "--convert-to", spec.format, "--outdir", str(stage_dir), str(src)],
                stdin=subprocess.DEVNULL, capture_output=True, timeout=120, shell=False, creationflags=_WINDOWS_FLAGS,
            )
            produced = stage_dir / f"{src.stem}.{spec.format}"
            if proc.returncode != 0 or not produced.is_file() or produced.stat().st_size == 0:
                detail = proc.stderr.decode("utf-8", "replace").strip()[-2000:]
                raise CoreError("DOC_FAILED", "LibreOffice 文档转换失败。", detail=detail, returncode=proc.returncode)
            published.append(_publish(produced, directory, src.stem, spec.format))

        elif action.input_codec == "pdf" and spec.format in ("png", "jpg"):
            import fitz

            with fitz.open(src) as doc:
                total = len(doc)
                if total == 0:
                    raise CoreError("VERIFY_FAILED", "PDF 不包含任何页面。")
                for idx, page in enumerate(doc, 1):
                    pix = page.get_pixmap(dpi=200, alpha=False)
                    staged = stage_dir / f"page-{idx}.{spec.format}"
                    if spec.format == "jpg":
                        pix.save(str(staged), output="jpeg", jpg_quality=92)
                    else:
                        pix.save(str(staged))
                    suffix = "" if total == 1 else f".p{idx}"
                    published.append(_publish(staged, directory, src.stem, spec.format, suffix))

        elif action.input_codec == "docx" and spec.format in ("txt", "md"):
            import docx

            d = docx.Document(str(src))
            lines: list[str] = []
            for p in d.paragraphs:
                text = p.text.strip()
                if not text:
                    continue
                if spec.format == "md" and p.style and p.style.name.startswith("Heading"):
                    level = "".join(ch for ch in p.style.name if ch.isdigit()) or "1"
                    lines.append(f"{'#' * min(6, max(1, int(level)))} {text}")
                else:
                    lines.append(text)
            for table in d.tables:
                for r_idx, row in enumerate(table.rows):
                    cells = [c.text.strip().replace("\n", " ") for c in row.cells]
                    if spec.format == "md":
                        lines.append("| " + " | ".join(cells) + " |")
                        if r_idx == 0:
                            lines.append("| " + " | ".join(["---"] * len(cells)) + " |")
                    else:
                        lines.append("\t".join(cells))
            staged = stage_dir / f"output.{spec.format}"
            staged.write_text("\n\n".join(lines) + "\n", encoding="utf-8")
            published.append(_publish(staged, directory, src.stem, spec.format))

        elif action.input_codec == "xlsx" and spec.format == "csv":
            import openpyxl

            wb = openpyxl.load_workbook(src, read_only=True, data_only=True)
            try:
                sheet = wb.active
                staged = stage_dir / "output.csv"
                with staged.open("w", encoding="utf-8-sig", newline="") as f:
                    writer = csv.writer(f)
                    for row in sheet.iter_rows(values_only=True):
                        writer.writerow(["" if v is None else v for v in row])
            finally:
                wb.close()
            published.append(_publish(staged, directory, src.stem, "csv"))

        elif action.input_codec == "csv" and spec.format == "xlsx":
            import openpyxl

            wb = openpyxl.Workbook()
            ws = wb.active
            with src.open("r", encoding="utf-8-sig", newline="") as f:
                for row in csv.reader(f):
                    ws.append(row)
            staged = stage_dir / "output.xlsx"
            wb.save(staged)
            published.append(_publish(staged, directory, src.stem, "xlsx"))

        else:
            raise CoreError("DOC_FAILED", f"未实现的文档转换路径：{action.input_codec} -> {spec.format}")

    return tuple(published)
