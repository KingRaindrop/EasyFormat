"""Exercise the bundled code and libraries of a trusted local PyInstaller build."""
import marshal
import os
import sys


def exercise_formats():
    # Imports here must resolve inside the package, including format_core itself.
    from pathlib import Path

    import json
    import docx
    import openpyxl
    from PIL import Image
    from PySide6.QtCore import QCoreApplication, QLibraryInfo, QTranslator
    from PySide6.QtGui import QImage
    from PySide6.QtSvg import QSvgRenderer
    from format_core import Request, doc_core, image_core
    from desktop_ui.i18n import message, set_language, tr
    from desktop_ui.session import QueueSession

    root = Path(sys._MEIPASS)
    assert all(Path(entry).resolve().is_relative_to(root) for entry in sys.path), sys.path
    app = QCoreApplication([])
    translator = QTranslator(app)
    assert translator.load("qtbase_zh_CN", QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath))
    assert not QImage(str(root / "desktop_ui/assets/easyformat.ico")).isNull()
    assert QSvgRenderer(b'<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"/>').isValid()
    set_language("en")
    assert tr("设置") == "Settings" and tr("界面语言") == "Interface language"
    assert tr("视频加速") == "Video acceleration"
    assert message("分段编码 · 已完成 2/8 段") == "Encoding segments · 2/8 complete"
    assert tr("主题色") == "Accent color"
    session = json.loads((root / "desktop_ui/locales/en/session.json").read_text(encoding="utf-8"))
    assert session and all(value and tr(key) == value for key, value in session.items())
    from desktop_ui.diagnostics import _describe, _explain
    from desktop_ui.failures import failure_hint
    from desktop_ui.theme import colors_for
    assert all(part.isascii() for part in _explain(_describe(PermissionError(), None, "ui")))
    assert "FFmpeg" in failure_hint({"code": "TOOLS_MISSING"})
    assert colors_for("light", "iris")["primary"] == "#8f9afa"
    assert QSvgRenderer(str(root / "desktop_ui/assets/easyformat.svg")).isValid()
    set_language("zh_CN")
    assert tr("设置") == "设置"
    print("OK  English and Chinese desktop catalogs, Qt translation, ICO and SVG")

    # The isolated process has its own temporary working directory. Never use
    # the signed-in user's actual EasyFormat profile for a recovery fixture.
    directory = Path.cwd() / "queue-test"
    directory.mkdir()
    queue = QueueSession(directory)
    sources = [str(Path.cwd() / f"样片{i}.mkv") for i in range(2)]
    rows = [{"id": f"{i:032x}", "path": source, "request": {"mode": "transcode", "target": "mp4"},
             "priority": i == 1, "state": "active", "plan": "a" * 64} for i, source in enumerate(sources)]
    try:
        assert queue.save(rows, rows[1]["id"], (None, True), begin=True)
        queue.checkpoint(rows[0]["id"], "done")
    finally:
        queue.end()
    restored = QueueSession(directory).load()
    assert restored and restored.source_folder and restored.rows[1].priority
    assert [row.state for row in restored.rows] == ["done", "active"]
    assert queue.clear() and not list(directory.iterdir())
    print("OK  Queue snapshot, pending work, priority and completed results")

    def convert(source, target, *, image=False):
        probe = image_core.probe_image if image else doc_core.probe_doc
        plan = image_core.plan_image if image else doc_core.plan_doc
        execute = image_core.convert_image if image else doc_core.convert_doc
        result, = execute(plan(probe(source), Request("transcode", target)))
        return result

    picture = Path("透明 样片.png")
    Image.new("RGBA", (80, 60), (20, 120, 200, 180)).save(picture)
    for target, expected in (("jpg", "JPEG"), ("webp", "WEBP"), ("bmp", "BMP")):
        with Image.open(convert(picture, target, image=True)) as converted:
            converted.load()
            assert (converted.format, converted.size) == (expected, (80, 60))
    pdf = convert(picture, "pdf", image=True)
    with Image.open(convert(pdf, "png")) as rendered:
        rendered.load()
        assert rendered.format == "PNG" and rendered.width > 0
    print("OK  PNG -> JPEG, WebP, BMP and PDF -> PNG")

    document = docx.Document()
    document.add_heading("测试标题", level=1)
    document.add_paragraph("正文内容")
    source = Path("报告.docx")
    document.save(source)
    for target in ("md", "txt"):
        text = convert(source, target).read_text(encoding="utf-8")
        assert "正文内容" in text and "测试标题" in text
    print("OK  DOCX -> Markdown and TXT")

    sheet = Path("清单.csv")
    sheet.write_text("名称,数量\n样片,3\n", encoding="utf-8-sig")
    workbook = convert(sheet, "xlsx")
    saved = openpyxl.load_workbook(workbook, read_only=True)
    try:
        assert list(saved.active.values) == [("名称", "数量"), ("样片", "3")]
    finally:
        saved.close()
    assert convert(workbook, "csv").read_text(encoding="utf-8-sig") == sheet.read_text(encoding="utf-8-sig")
    print("OK  CSV -> XLSX -> CSV")


def isolated_check():
    # Reproduce the bootloader's import environment without entering the UI.
    # The child starts with -I -S -B, without user or system site-packages.
    exe, internal, offset, entries = marshal.loads(sys.stdin.buffer.read())
    sys._MEIPASS = internal
    sys._pyinstaller_pyz = f"{exe}?{offset}"
    sys.executable = sys.argv[0] = exe
    sys.path[:] = [os.path.join(internal, "base_library.zip"), internal]
    with os.add_dll_directory(internal):
        for name, kind, payload in entries:
            if kind == "m":
                module = sys.modules[name] = type(sys)(name)
                namespace = module.__dict__
            else:
                namespace = {"__name__": "__main__", "__file__": os.path.join(internal, name + ".pyc")}
            exec(marshal.loads(payload), namespace)
        exercise_formats()


def main():
    import argparse
    from pathlib import Path
    import subprocess
    import tempfile

    from PyInstaller.archive.readers import CArchiveReader

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("exe", type=Path)
    exe = parser.parse_args().exe.resolve(strict=True)
    internal = exe.parent / "_internal"
    archive = CArchiveReader(str(exe))
    pyz = archive.open_embedded_archive("PYZ.pyz")
    entries = [(name, item[-1], archive.extract(name)) for name, item in archive.toc.items()
               if item[-1] == "m" or name == "pyiboot01_bootstrap" or name.startswith("pyi_rth_")]
    data = marshal.dumps((str(exe), str(internal), pyz._start_offset, entries))
    with tempfile.TemporaryDirectory(prefix="easyformat-formats-") as scratch:
        subprocess.run([sys.executable, "-I", "-S", "-B", "-X", "utf8", Path(__file__).resolve(), "--isolated"],
                       input=data, cwd=scratch, check=True, timeout=90)


if __name__ == "__main__":
    if sys.argv[1:] == ["--isolated"]:
        isolated_check()
    else:
        main()
