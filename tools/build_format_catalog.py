"""Build a UTF-8-BOM CSV planning inventory from docs/catalog-src.

Run from the project root: python -B -m tools.build_format_catalog
Use --check to verify the exported inventory without rewriting it.
Requires the project's desktop dependencies to import its input extension policy.
"""
from __future__ import annotations

import argparse
import csv
import io
import re
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import urlsplit

from format_core.image_core import IMAGE_INPUT_EXTENSIONS, IMAGE_OUTPUT_FORMATS
from format_core.planner import VIDEO_CODEC_OPTIONS, _ANIM_ENCODERS, _AUDIO_ENCODERS, _MUXERS, _VIDEO_FORMATS
from format_core.workbench import _MEDIA_EXTENSIONS

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
SOURCES = ("media.psv", "image.psv", "other.psv")
EXPORT = DOCS / "format-catalog.csv"
COLUMNS = ("ID", "分类", "子类", "格式", "常见后缀（不含点）", "对象类型", "压缩或结构特性",
           "建议优先级", "候选引擎（非已集成）", "转换注意事项", "参考来源",
           "当前桌面输入准入（按后缀）", "当前桌面输出模式（按轨道校验）")
ID = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)+")
SUFFIX = re.compile(r"[a-z0-9]+(?:[.+][a-z0-9]+)*\+?")


def output_mode(ext: str) -> str:
    if ext in _VIDEO_FORMATS:
        return "换封装／视频转码"
    if ext in _ANIM_ENCODERS:
        return "视频转动图"
    if ext in _AUDIO_ENCODERS:
        return "原样提取／音频转码"
    if ext in IMAGE_OUTPUT_FORMATS:
        return "图片转换"
    return "原样提取"


def compile_rows() -> tuple[list[list[str]], dict[str, set[str]]]:
    seen: set[str] = set()
    covered_inputs: set[str] = set()
    covered_outputs: set[str] = set()
    rows: list[list[str]] = []
    aliases: dict[str, set[str]] = defaultdict(set)
    for filename in SOURCES:
        path = DOCS / "catalog-src" / filename
        for number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
            if not line.strip():
                continue
            fields = [field.strip() for field in line.split("|")]
            location = f"{filename}:{number}"
            if len(fields) != 11 or not all(fields):
                raise ValueError(f"{location}: expected 11 nonempty fields")
            key, _, _, _, suffixes, _, _, priority, _, _, url = fields
            if not ID.fullmatch(key) or key in seen:
                raise ValueError(f"{location}: invalid or duplicate ID: {key}")
            if priority not in {"P0", "P1", "P2", "P3", "R"}:
                raise ValueError(f"{location}: unknown priority: {priority}")
            parsed = urlsplit(url)
            if parsed.scheme != "https" or not parsed.hostname or any(x.isspace() for x in url):
                raise ValueError(f"{location}: expected a single HTTPS source: {url}")
            seen.add(key)
            extensions = [] if suffixes == "-" else [s.strip() for s in suffixes.split(",")]
            if len(set(extensions)) != len(extensions) or any(not SUFFIX.fullmatch(s) for s in extensions):
                raise ValueError(f"{location}: check lowercase extensions: {suffixes}")
            for suffix in extensions:
                aliases[suffix].add(key)
            # Do not attach raw media capability to non-media categories based on a colliding suffix.
            if filename == "media.psv":
                matched_inputs = [s for s in extensions if s in _MEDIA_EXTENSIONS]
                matched_outputs = [s for s in extensions if s in _MUXERS]
            elif filename == "image.psv":
                matched_inputs = [s for s in extensions if s in IMAGE_INPUT_EXTENSIONS]
                matched_outputs = [s for s in extensions if s in IMAGE_OUTPUT_FORMATS or s in _ANIM_ENCODERS]
            else:
                matched_inputs, matched_outputs = [], []
            covered_inputs.update(matched_inputs)
            covered_outputs.update(matched_outputs)
            output = "；".join(f".{s}：{output_mode(s)}" for s in matched_outputs)
            # These catalog rows describe codecs inside containers. The H.264 row covers raw streams.
            if key in {"vcodec-hevc", "vcodec-vp9", "vcodec-av1"}:
                codec = key.removeprefix("vcodec-")
                formats = ["WebM" if fmt == "webm" else fmt.upper()
                           for fmt, codecs in VIDEO_CODEC_OPTIONS.items() if codec in codecs]
                if formats:
                    output = "／".join(formats) + "：视频转码"
            rows.append([*fields,
                         ", ".join("." + s for s in matched_inputs) if matched_inputs else "—",
                         output or "—"])
    missing_inputs = set(_MEDIA_EXTENSIONS) - covered_inputs
    missing_outputs = set(_MUXERS) - covered_outputs
    if missing_inputs or missing_outputs:
        raise ValueError(f"Missing desktop entries: inputs={sorted(missing_inputs)}, outputs={sorted(missing_outputs)}")
    # Open the CSV in spreadsheet software without interpreting text as formulas.
    for row in rows:
        for i, field in enumerate(row):
            if field != "-" and field[0] in "=+-@":
                row[i] = "'" + field
    return rows, aliases


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    rows, aliases = compile_rows()
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(COLUMNS)
    writer.writerows(rows)
    if args.check:
        # Earlier UTF-8 exports lack the optional Excel BOM. Compare the complete CSV text.
        if not EXPORT.exists() or EXPORT.read_bytes().decode("utf-8-sig") != stream.getvalue():
            print("Format catalog is missing or stale; rebuild without --check.")
            return 1
    else:
        EXPORT.write_bytes(stream.getvalue().encode("utf-8-sig"))
    groups = Counter(row[1] for row in rows)
    print(f"{len(rows)} entries / {len(groups)} categories / {len(aliases)} distinct suffix examples")
    print("; ".join(f"{group}: {count}" for group, count in groups.items()))
    print(f"Covered all {len(_MEDIA_EXTENSIONS)} desktop input extensions and {len(_MUXERS)} planned output extensions.")
    collisions = {ext: sorted(keys) for ext, keys in aliases.items() if len(keys) > 1}
    print(f"Extension collisions (not errors): {collisions}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
