"""本地 FFmpeg 工具发现、能力枚举与 ffprobe JSON 归一化。不依赖 UI。"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import stat
import subprocess
import threading
from fractions import Fraction
from pathlib import Path
from typing import Any

from .hardware import detect_hardware_encoders
from .model import Capabilities, Chapter, CoreError, MediaInfo, SourceStamp, Stream, Tools

_DIAGNOSTIC_LIMIT = 2400
_PROBE_OUTPUT_LIMIT = 4 * 1024 * 1024
_BINARY_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_NAME = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*")
_PROBE_ENTRIES = (
    "format=format_name,format_long_name,duration,start_time,bit_rate:"
    "stream=index,codec_type,codec_name,codec_long_name,profile,channels,sample_rate,channel_layout,width,height,"
    "codec_tag_string,codec_tag,bit_rate,avg_frame_rate,pix_fmt,bits_per_raw_sample,bits_per_sample,level,"
    "coded_width,coded_height,sample_aspect_ratio,display_aspect_ratio,r_frame_rate,field_order,color_range,"
    "color_space,color_transfer,color_primaries,chroma_location,sample_fmt,nb_frames,duration,start_time:"
    "stream_disposition:stream_tags=language,LANGUAGE,title,TITLE,rotate,ROTATE:stream_side_data=side_data_type,rotation:"
    "chapter=start_time,end_time,start,end,time_base:chapter_tags=title,TITLE"
)


def discover_tools(directory: Path | str | None = None) -> Tools:
    """显式目录是排他的；否则只搜索非空 PATH 项，不隐式搜索媒体文件目录。"""
    try:
        entries = [os.fspath(directory)] if directory is not None else os.get_exec_path()
        roots = [Path(p.strip('"') if os.name == "nt" else p).expanduser().absolute()
                 for p in entries if p]
        found: list[str] = []
        for name in ("ffmpeg", "ffprobe"):
            filename = name + (".exe" if os.name == "nt" else "")
            for root in roots:
                # 传完整路径，不让 Windows 自动搜索当前目录或同名 .bat/.cmd。
                hit = shutil.which(str(root / filename))
                if hit is not None and (os.name != "nt" or Path(hit).suffix.lower() == ".exe"):
                    found.append(str(Path(hit).absolute()))
                    break
            else:
                location = "指定目录" if directory is not None else "PATH"
                raise CoreError("TOOLS_MISSING", f"在{location}中找不到可执行的 {filename}。请指定包含两项工具的 FFmpeg 目录。")
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        raise CoreError("TOOLS_MISSING", "无法定位 FFmpeg 工具，请检查工具目录。", detail=_tail(str(exc))) from exc
    return Tools(*found)


def _text(data: bytes | str | None) -> str:
    return data.decode("utf-8", errors="replace") if isinstance(data, bytes) else data or ""


def _tail(data: bytes | str | None) -> str:
    if isinstance(data, bytes):
        data = data[-4 * _DIAGNOSTIC_LIMIT:]
    return _text(data).strip()[-_DIAGNOSTIC_LIMIT:]


def _capture_probe(args: list[str], timeout: float) -> subprocess.CompletedProcess[bytes]:
    """Read bounded media JSON; kill and reap ffprobe on overflow or timeout."""
    payload = bytearray()
    diagnostic = bytearray()
    overflow = False
    errors: list[OSError] = []
    with subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          shell=False, creationflags=_BINARY_FLAGS) as proc:
        assert proc.stdout is not None and proc.stderr is not None

        def stop() -> None:
            try:
                proc.kill()
            except OSError:
                # The process may already have exited while the pipe was drained.
                if proc.poll() is None:
                    raise

        def drain(pipe, is_stdout: bool) -> None:
            nonlocal overflow
            try:
                for chunk in iter(lambda: pipe.read1(64 * 1024), b""):
                    if is_stdout:
                        if len(payload) + len(chunk) > _PROBE_OUTPUT_LIMIT:
                            overflow = True
                            stop()
                            return
                        payload.extend(chunk)
                    else:
                        diagnostic.extend(chunk)
                        del diagnostic[:-4 * _DIAGNOSTIC_LIMIT]
            except OSError as exc:
                errors.append(exc)
                stop()

        readers = (threading.Thread(target=drain, args=(proc.stdout, True), daemon=True),
                   threading.Thread(target=drain, args=(proc.stderr, False), daemon=True))
        started = []
        timed_out = False
        try:
            for reader in readers:
                reader.start()
                started.append(reader)
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
        finally:
            if proc.poll() is None:
                stop()
                proc.wait()
            for reader in started:
                reader.join()
        if timed_out:
            raise subprocess.TimeoutExpired(args, timeout, stderr=bytes(diagnostic))
        if overflow:
            raise CoreError("PROBE_FAILED", "ffprobe 返回的媒体信息超过大小限制。", detail=_tail(bytes(diagnostic)))
        if errors:
            raise errors[0]
        return subprocess.CompletedProcess(args, proc.returncode, bytes(payload), bytes(diagnostic))


def _run(args: list[str], timeout: float, code: str, label: str) -> subprocess.CompletedProcess[bytes]:
    try:
        valid_timeout = type(timeout) in (float, int) and math.isfinite(timeout) and timeout > 0
    except OverflowError:  # int 超出浮点范围
        valid_timeout = False
    if not valid_timeout:
        raise CoreError("INVALID_INPUT", "超时时间必须是有限的正秒数。")
    try:
        if code == "PROBE":
            result = _capture_probe(args, timeout)
        else:
            result = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, shell=False, creationflags=_BINARY_FLAGS,
                                    timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        raise CoreError(f"{code}_TIMEOUT", f"{label}超时（{timeout:g} 秒）。", detail=_tail(exc.stderr)) from exc
    except FileNotFoundError as exc:
        raise CoreError("TOOLS_MISSING", f"找不到 {Path(args[0]).name}，请检查工具目录。", detail=_tail(str(exc))) from exc
    except (OSError, ValueError, OverflowError) as exc:
        raise CoreError(f"{code}_FAILED", f"无法启动工具以完成{label}。", detail=_tail(str(exc))) from exc
    if result.returncode:
        raise CoreError(f"{code}_FAILED", f"{label}失败（退出码 {result.returncode}）。",
                        detail=_tail(result.stderr), returncode=result.returncode)
    return result


def _capability_table(text: str, kind: str) -> frozenset[str]:
    """兼容不同 FFmpeg 版本的标志列；图例（如 'V..... = Video'）不是能力。"""
    names: set[str] = set()
    recognized_header = False
    for line in text.splitlines():
        if line.strip().lower() in (("muxers:", "file formats:") if kind == "muxers" else ("encoders:",)):
            recognized_header = True
        columns = line.split(None, 2)
        if len(columns) < 2:
            continue
        flags, aliases = columns[:2]
        if kind == "muxers":
            if "E" not in flags or not re.fullmatch(r"[DE.d]{1,3}", flags):
                continue
        elif not re.fullmatch(r"[VAS][.A-Z]{5}", flags):
            continue
        parts = aliases.split(",")
        if all(_NAME.fullmatch(p) for p in parts):
            names.update(p.lower() for p in parts)
    if not names and not recognized_header:
        raise CoreError("CAPABILITIES_FAILED", "无法识别 FFmpeg 的能力列表，请检查工具版本。", detail=_tail(text))
    return frozenset(names)


def capabilities(tools: Tools, *, probe_hardware: bool = True) -> Capabilities:
    """枚举 FFmpeg 的封装器和编码器，另行试编码确认本机可用的硬件编码器。"""
    def query(kind: str) -> frozenset[str]:
        proc = _run([tools.ffmpeg, "-hide_banner", "-" + kind], 15.0, "CAPABILITIES", "FFmpeg 能力探测")
        return _capability_table(_text(proc.stdout or proc.stderr), kind)

    muxers, encoders = query("muxers"), query("encoders")
    hardware = (detect_hardware_encoders(tools, encoders, framecrc="framecrc" in muxers)
                if probe_hardware else frozenset())
    return Capabilities(muxers, encoders, hardware)


def _optional_text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value if value and value.upper() != "N/A" else None


def _uint(value: Any) -> int | None:
    if type(value) is int:
        return value if value >= 0 else None
    if isinstance(value, str) and re.fullmatch(r"[0-9]+", value.strip()):
        try:
            return int(value.strip())
        except ValueError:  # Python limits the length of decimal input.
            pass
    return None


def _positive(value: Any) -> int | None:
    return _uint(value) or None


def _frame_rate(value: Any) -> float | None:
    # ffprobe reports rational frame rates such as 30000/1001, or 0/0 when unavailable.
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,10}/[0-9]{1,10}", value):
        return None
    numerator, denominator = map(int, value.split("/"))
    return numerator / denominator if numerator and denominator else None


def _seconds(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (str, float, int)):
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _duration(value: Any) -> float | None:
    seconds = _seconds(value)
    return seconds if seconds is not None and seconds >= 0 else None


def _bounded_uint(value: Any, maximum: int = 2**31 - 1) -> int | None:
    result = _uint(value)
    return result if result is not None and result <= maximum else None


def _reported_name(value: Any) -> str | None:
    name = _optional_text(value)
    if (name is not None and len(name) <= 64 and _NAME.fullmatch(name)
            and name.lower() not in {"unknown", "unspecified", "reserved", "none"}):
        return name
    return None


def _display_transform(item: dict, tags: dict) -> bool:
    # Even a zero rotation matrix can mirror a picture. Keep the native
    # autorotation path for all display transforms, including legacy tags.
    side_data = item.get("side_data_list")
    return bool(_seconds(tags.get("rotate")) or (isinstance(side_data, list) and any(
        isinstance(data, dict) and (data.get("side_data_type") == "Display Matrix" or "rotation" in data)
        for data in side_data)))


def _aspect_ratio(value: Any) -> str | None:
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,10}:[0-9]{1,10}", value):
        numerator, denominator = map(int, value.split(":"))
        if numerator and denominator:
            return f"{numerator}:{denominator}"
    return None


def _codec_tag_hex(value: Any) -> str | None:
    tag = _optional_text(value)
    if tag and re.fullmatch(r"0x[0-9a-f]{1,8}", tag, re.IGNORECASE) and int(tag, 16):
        return tag
    return None


def _chapter_time(item: dict, key: str) -> float | None:
    seconds = _seconds(item.get(key + "_time"))
    if seconds is not None:
        return seconds
    # 某些输入只给整数时间戳和 time_base，例如 5 × (1/1000) 秒。
    ticks = item.get(key)
    base = item.get("time_base")
    if isinstance(ticks, bool) or not isinstance(ticks, (str, int)) or not isinstance(base, str):
        return None
    try:
        scale = Fraction(base)
        return _seconds(float(int(ticks) * scale)) if scale > 0 else None
    except (ValueError, ZeroDivisionError, OverflowError):
        return None


def _tags(item: dict) -> dict:
    tags = item.get("tags")
    return {k.lower(): v for k, v in tags.items() if isinstance(k, str)} if isinstance(tags, dict) else {}


def parse_probe(document: dict, source: Path, stamp: SourceStamp | None = None) -> MediaInfo:
    """纯解析，无文件访问。结构或索引损坏则拒绝，非关键可选字段缺失则保留未知。"""
    if not isinstance(document, dict) or "error" in document or not isinstance(document.get("streams"), list):
        raise CoreError("PROBE_FAILED", "ffprobe 媒体信息不完整：缺少有效的轨道列表。")
    container = document.get("format", {})
    chapters_data = document.get("chapters", [])
    if not isinstance(container, dict) or not isinstance(chapters_data, list):
        raise CoreError("PROBE_FAILED", "ffprobe 媒体信息中的容器或章节结构无效。")
    tracks: list[Stream] = []
    seen: set[int] = set()
    for item in document["streams"]:
        if not isinstance(item, dict):
            raise CoreError("PROBE_FAILED", "ffprobe 返回了无效的轨道条目。")
        index = _uint(item.get("index"))
        if index is None or index in seen:
            raise CoreError("PROBE_FAILED", "ffprobe 轨道的绝对索引缺失、无效或重复，无法安全映射。")
        seen.add(index)
        tags = _tags(item)
        kind = (_optional_text(item.get("codec_type")) or "unknown").lower()
        video, audio = kind == "video", kind == "audio"
        flags = item.get("disposition")
        dispositions = tuple(sorted(k for k, v in flags.items() if isinstance(k, str)
                                    and (v is True or _uint(v) == 1))) if isinstance(flags, dict) else ()
        tracks.append(Stream(
            index=index,
            kind=kind,
            codec=(_optional_text(item.get("codec_name")) or "unknown").lower(),
            language=_optional_text(tags.get("language")), title=_optional_text(tags.get("title")),
            channels=_positive(item.get("channels")), sample_rate=_positive(item.get("sample_rate")),
            channel_layout=_optional_text(item.get("channel_layout")), width=_positive(item.get("width")),
            height=_positive(item.get("height")), dispositions=dispositions,
            codec_tag=_optional_text(item.get("codec_tag_string")) or _optional_text(item.get("codec_tag")),
            codec_long_name=_optional_text(item.get("codec_long_name")),
            profile=_optional_text(item.get("profile")), bit_rate=_positive(item.get("bit_rate")),
            avg_frame_rate=_frame_rate(item.get("avg_frame_rate")) if video else None,
            pix_fmt=_optional_text(item.get("pix_fmt")) if video else None,
            bits_per_sample=(_positive(item.get("bits_per_raw_sample")) or _positive(item.get("bits_per_sample")))
                if audio else None,
            level=_bounded_uint(item.get("level")) if video else None,
            coded_width=(_bounded_uint(item.get("coded_width")) or None) if video else None,
            coded_height=(_bounded_uint(item.get("coded_height")) or None) if video else None,
            sample_aspect_ratio=_aspect_ratio(item.get("sample_aspect_ratio")) if video else None,
            display_aspect_ratio=_aspect_ratio(item.get("display_aspect_ratio")) if video else None,
            r_frame_rate=_frame_rate(item.get("r_frame_rate")) if video else None,
            field_order=_reported_name(item.get("field_order")) if video else None,
            color_range=_reported_name(item.get("color_range")) if video else None,
            color_space=_reported_name(item.get("color_space")) if video else None,
            color_transfer=_reported_name(item.get("color_transfer")) if video else None,
            color_primaries=_reported_name(item.get("color_primaries")) if video else None,
            chroma_location=_reported_name(item.get("chroma_location")) if video else None,
            sample_fmt=_reported_name(item.get("sample_fmt")) if audio else None,
            bits_per_raw_sample=(_bounded_uint(item.get("bits_per_raw_sample")) or None) if video or audio else None,
            reported_bits_per_sample=(_bounded_uint(item.get("bits_per_sample")) or None) if audio else None,
            codec_tag_hex=_codec_tag_hex(item.get("codec_tag")),
            nb_frames=_bounded_uint(item.get("nb_frames"), 2**53 - 1),
            duration=_duration(item.get("duration")), start_time=_seconds(item.get("start_time")),
            display_transform=video and _display_transform(item, tags),
        ))
    chapters: list[Chapter] = []
    for chapter in chapters_data:
        if not isinstance(chapter, dict):
            raise CoreError("PROBE_FAILED", "ffprobe 返回了无效的章节条目。")
        chapters.append(Chapter(_chapter_time(chapter, "start"), _chapter_time(chapter, "end"),
                                _optional_text(_tags(chapter).get("title"))))
    format_name = _optional_text(container.get("format_name")) or ""
    formats = tuple(dict.fromkeys(n.strip().lower() for n in format_name.split(",") if n.strip()))
    return MediaInfo(source=source, format_names=formats, streams=tuple(tracks),
                     duration=_duration(container.get("duration")), chapters=tuple(chapters), stamp=stamp,
                     format_long_name=_optional_text(container.get("format_long_name")),
                     bit_rate=_positive(container.get("bit_rate")),
                     start_time=_seconds(container.get("start_time")))


def _is_local(text: str) -> bool:
    if not text or "\0" in text or re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", text):
        return False
    # 支持 Windows 长路径的本地盘写法，而非设备路径或 \\?\UNC\…。
    slashes = text.replace("\\", "/")
    return not slashes.startswith("//") or re.match(r"^//\?/[a-zA-Z]:/", slashes) is not None


def _stamp(path: Path) -> SourceStamp:
    st = path.stat()
    if not stat.S_ISREG(st.st_mode):
        raise ValueError("不是常规文件")
    return SourceStamp(st.st_size, st.st_mtime_ns)


def _check_stamp(source: Path, before: SourceStamp) -> None:
    try:
        after = _stamp(source)
    except (OSError, ValueError) as exc:
        raise CoreError("SOURCE_CHANGED", "探测期间源文件已消失或不再可读，请重新添加。", detail=_tail(str(exc))) from exc
    if after != before:
        raise CoreError("SOURCE_CHANGED", "探测期间源文件发生改变，请重新探测。")


def probe(path: str | Path, tools: Tools, *, timeout: float = 30) -> MediaInfo:
    """探测本地常规文件，拒绝 URL 与 UNC 路径；快照用于检测常见的外部改写。"""
    try:
        raw = os.fspath(path)
        if not isinstance(raw, str) or not _is_local(raw):
            raise ValueError("只支持本地常规文件路径")
        source = Path(raw).expanduser().resolve(strict=True)
        if not _is_local(str(source)):
            raise ValueError("解析后的路径不是本地文件")
        before = _stamp(source)
    except (OSError, TypeError, ValueError, RuntimeError) as exc:
        raise CoreError("INVALID_INPUT", "无法读取输入，请选择存在的本地常规文件。", detail=_tail(str(exc))) from exc
    try:
        proc = _run([tools.ffprobe, "-v", "error", "-protocol_whitelist", "file", "-show_entries", _PROBE_ENTRIES,
                     "-of", "json", "-i", str(source)], timeout, "PROBE", "媒体探测")
    except CoreError as exc:
        if exc.code == "PROBE_FAILED":
            # 输入被移除/改写也可能导致 ffprobe 非零退出，优先给出可操作的原因。
            _check_stamp(source, before)
        raise
    _check_stamp(source, before)
    try:
        doc = json.loads(proc.stdout)
    except (ValueError, TypeError, UnicodeError, RecursionError) as exc:
        raise CoreError("PROBE_FAILED", "无法解析 ffprobe 返回的 JSON。", detail=_tail(proc.stderr) or _tail(str(exc))) from exc
    return parse_probe(doc, source, stamp=before)
