"""UTF-8 JSON Lines adapter for the headless core. Only the core builds tool arguments.

Wire version 1: every stdout record has v and type; file commands (probe/plan/run)
also include input_index (zero-based) and input (original argument). Fields are flat;
tools/media/plan/event/result/error are record types. Paths are strings.
stamp.mtime_ns is a decimal string to avoid loss in JS consumers. Command help and
argument errors are on stderr. Exit: 0 success, 1 failed/blocked, 2 usage error,
130 interrupted. No result path is final until the core publishes it.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import signal
import sys
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from typing import TextIO

from . import CoreError, Event, MediaInfo, Plan, Request, capabilities, discover_tools, make_plan, probe, run_plan
from .model import VIDEO_REQUEST_FIELDS, request_fields
from .planner import VIDEO_DEFAULT_CODEC, VIDEO_ENCODERS
from .serialize import container_details_fields, estimate_fields, event_fields, output_fields, stream_fields


def _utf8(stream: TextIO, text: str) -> None:
    # Bypass a redirected Windows TextIOWrapper's legacy code page and CRLF translation.
    # backslashreplace preserves a lone surrogate as a valid JSON escape if encountered.
    binary = getattr(stream, "buffer", None)
    if binary is not None:
        binary.write(text.encode("utf-8", "backslashreplace"))
        binary.flush()
    else:  # embedded callers and StringIO test streams
        stream.write(text)
        stream.flush()


class _Parser(argparse.ArgumentParser):
    def _print_message(self, message: str | None, file: TextIO | None = None) -> None:
        if message:
            _utf8(sys.stderr, message)  # even --help must not mix human text with JSON Lines


def _fps(value: str) -> float:
    fps = float(value)
    if not 1 <= fps <= 240:
        raise argparse.ArgumentTypeError("帧率应在 1 到 240 之间")
    return fps


def _stream_index(value: str) -> int:
    if not re.fullmatch(r"[0-9]+", value):
        raise argparse.ArgumentTypeError("轨道索引须为非负整数")
    return int(value)


def _token(value: str) -> str:
    if not re.fullmatch(r"[a-fA-F0-9]{64}", value):
        raise argparse.ArgumentTypeError("计划 ID 须为 64 位十六进制 SHA-256")
    return value.lower()


def _parser() -> _Parser:
    parser = _Parser(prog="python -m format_core", allow_abbrev=False,
                     description="本地媒体内核：按顺序处理输入；stdout 为 UTF-8 JSON Lines。")
    commands = parser.add_subparsers(dest="command", required=True)
    tools_sub = commands.add_parser("tools", help="检查配套 FFmpeg/ffprobe 与能力列表", allow_abbrev=False)
    tools_sub.add_argument("--tools-dir", metavar="DIR",
                           help="包含两项工具的目录；默认查环境变量 FORMAT_FACTORY_FFMPEG_DIR，再查 PATH")
    for command, help_text in (("probe", "读取媒体与轨道"), ("plan", "仅生成逐轨计划"), ("run", "重新规划并执行")):
        sub = commands.add_parser(command, help=help_text, allow_abbrev=False)
        sub.add_argument("inputs", metavar="INPUT", nargs="+", help="一个或多个连续列出的本地文件路径")
        sub.add_argument("--tools-dir", metavar="DIR", help="包含两项工具的目录；默认查环境变量 FORMAT_FACTORY_FFMPEG_DIR，再查 PATH")
        if command in ("plan", "run"):
            sub.add_argument("--mode", required=True, choices=("remux", "extract", "transcode"))
            sub.add_argument("--target", default="auto", metavar="FMT", help="目标逻辑格式；默认 auto 只适用于原样提取")
            sub.add_argument("--stream", dest="indices", type=_stream_index, action="append", metavar="N",
                             help="绝对输入轨道索引，可重复指定；不写则选所有相关轨道")
            sub.add_argument("--encode-audio", action="store_true", help="视频转码时显式允许重编码音轨")
            sub.add_argument("--video-codec", type=str.lower, choices=tuple(VIDEO_ENCODERS),
                             help="视频转码编码；不指定则使用目标容器的默认编码")
            sub.add_argument("--video-acceleration", type=str.lower, choices=("auto", "cpu", "nvenc", "qsv", "amf"),
                             help="视频编码实现，auto 优先使用实测可用的硬件，省略时使用软件")
            sub.add_argument("--video-rate-mode", choices=("smart", "source", "vbr", "cbr", "size", "quality"),
                             help="智能控制体积、跟随源码率、自定可变或恒定码率、目标大小、恒定质量")
            sub.add_argument("--video-bitrate-kbps", type=int, help="vbr / cbr 每条视频轨道的目标码率，单位 kbps")
            sub.add_argument("--video-target-bytes", type=int, help="size 模式的整个文件大小上限，单位字节")
            sub.add_argument("--video-quality", type=int, help="quality 模式的质量参数 1 到 51，越小质量越高")
            sub.add_argument("--video-preset", choices=("fast", "balanced", "quality"), help="速度优先、均衡或画质优先")
            sub.add_argument("--video-width", type=int, help="目标宽度，与高度成对指定")
            sub.add_argument("--video-height", type=int, help="目标高度，与宽度成对指定")
            sub.add_argument("--video-fps", type=_fps, help="目标帧率，例如 29.97")
            sub.add_argument("--video-cpu-auto", action="store_true", default=None,
                             help="按视频参数和实时 CPU 负载调节线程预算及并行段数，仅限软件编码，与手动设置互斥")
            sub.add_argument("--video-threads", type=int, metavar="N",
                             help="手动指定 1 到 64 个 CPU 视频编码线程，分段时由各段分摊")
            sub.add_argument("--video-segments", type=int, metavar="N",
                             help="手动指定 2 到 8 段并行转码，仅限保留源帧率的单视频轨")
            sub.add_argument("--audio-sample-rate", type=int, metavar="HZ", help="重编码时的音频采样率，例如 44100")
            sub.add_argument("--audio-bitrate-kbps", type=int, metavar="KBPS", help="有损音频目标码率，例如 192")
            sub.add_argument("--audio-channels", type=int, choices=(1, 2), help="输出单声道或立体声")
        if command == "run":
            location = sub.add_mutually_exclusive_group()
            location.add_argument("--out-dir", metavar="DIR", help="输出目录，省略时默认使用「已转换」子目录")
            location.add_argument("--source-folder", action="store_true", help="输出到每个输入文件所在的原文件夹")
            sub.add_argument("--overwrite-source", action="store_true",
                             help="与 --source-folder 一起使用，确认校验后将原文件移入 Windows 回收站")
            sub.add_argument("--expect-plan", type=_token, metavar="ID", help="只允许执行与此预览 ID 相同的单输入计划")
    return parser


def _source(media: MediaInfo) -> dict:
    stamp = media.stamp
    return {"source": str(media.source),  # probe already resolved the canonical local path
            "stamp": None if stamp is None else {"size": stamp.size, "mtime_ns": str(stamp.mtime_ns)}}


def _media(media: MediaInfo) -> dict:
    return {**_source(media), "format_names": media.format_names, "duration": media.duration,
            "chapters": [asdict(c) for c in media.chapters],
            "streams": [stream_fields(s) for s in media.streams], **container_details_fields(media)}


def _plan(plan: Plan) -> dict:
    fields = {**_source(plan.media), "request": request_fields(plan.request), "ready": plan.ready,
              "excluded": plan.excluded, "issues": [asdict(i) for i in plan.issues], "outputs": output_fields(plan)}
    # Versioned canonical preview fingerprint; neither a signature nor a content hash.
    encoded = json.dumps({"v": 1, **fields}, ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(",", ":"))
    return {**fields, "plan_id": hashlib.sha256(encoded.encode("ascii")).hexdigest(), **estimate_fields(plan)}


def _emit(row: dict) -> None:
    _utf8(sys.stdout, json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n")


def _record(record_type: str, index: int, source_arg: str, /, **fields) -> None:
    _emit({"v": 1, "type": record_type, "input_index": index, "input": source_arg, **fields})


def _failure(command: str, index: int, source_arg: str, err: CoreError,
             plan_id: str | None = None, published: Sequence[str] = ()) -> None:
    info = {"code": err.code, "message": str(err), "detail": err.detail}
    if command == "run":
        _record("result", index, source_arg, ok=False, plan_id=plan_id, published=published, error=info)
    else:
        _record("error", index, source_arg, **info)


@contextmanager
def _interrupts(cancel: threading.Event) -> Iterator[None]:
    # Don't throw asynchronously between an atomic publish and delivery of its path.
    # run_plan polls the flag, terminates/reaps the child and returns confirmed outputs.
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    signals = [sig for sig in (signal.SIGINT, getattr(signal, "SIGBREAK", None), signal.SIGTERM) if sig is not None]
    previous = {sig: signal.signal(sig, lambda *_: cancel.set()) for sig in signals}
    try:
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def _cancelled() -> CoreError:
    return CoreError("CANCELLED", "批处理已取消；已发布的文件会保留。")


def _check(cancel: threading.Event) -> None:
    if cancel.is_set():
        raise _cancelled()


def _tools_check(args: argparse.Namespace, cancel: threading.Event) -> int:
    folder = args.tools_dir if args.tools_dir is not None else (os.environ.get("FORMAT_FACTORY_FFMPEG_DIR") or None)
    try:
        _check(cancel)
        tools = discover_tools(folder)
        _check(cancel)
        caps = capabilities(tools)
        _check(cancel)
        _emit({"v": 1, "type": "tools", "ffmpeg": tools.ffmpeg, "ffprobe": tools.ffprobe,
               "muxers": sorted(caps.muxers), "encoders": sorted(caps.encoders),
               **({"hardware_encoders": sorted(caps.hardware_encoders)} if caps.hardware_encoders else {})})
        return 0
    except (CoreError, KeyboardInterrupt) as exc:
        if isinstance(exc, KeyboardInterrupt) or cancel.is_set() or exc.code == "CANCELLED":
            err = _cancelled()
            _emit({"v": 1, "type": "error", "code": err.code, "message": str(err), "detail": err.detail})
            return 130
        _emit({"v": 1, "type": "error", "code": exc.code, "message": str(exc), "detail": exc.detail})
        return 1


def _batch(args: argparse.Namespace, cancel: threading.Event) -> int:
    command = args.command
    if command == "tools":
        return _tools_check(args, cancel)
    if (command != "probe" and args.mode == "transcode" and args.target.strip().lower() in VIDEO_DEFAULT_CODEC
            and args.video_rate_mode is None):
        args.video_rate_mode = ("size" if args.video_target_bytes is not None else
                                "vbr" if args.video_bitrate_kbps is not None else
                                "quality" if args.video_quality is not None else "smart")
    request = None if command == "probe" else Request(
        args.mode, args.target.strip().lower(), None if args.indices is None else tuple(args.indices),
        encode_audio=args.encode_audio, video_codec=args.video_codec,
        video_acceleration=args.video_acceleration, audio_sample_rate=args.audio_sample_rate,
        audio_bitrate_kbps=args.audio_bitrate_kbps, audio_channels=args.audio_channels,
        **{key: getattr(args, key) for key in VIDEO_REQUEST_FIELDS},
    )
    folder = args.tools_dir if args.tools_dir is not None else (os.environ.get("FORMAT_FACTORY_FFMPEG_DIR") or None)
    try:
        tools = discover_tools(folder)
        _check(cancel)
        caps = None
        if request is not None:
            caps = capabilities(tools, probe_hardware=request.video_acceleration not in (None, "cpu"))
    except (CoreError, KeyboardInterrupt) as exc:
        for i, name in enumerate(args.inputs):
            if cancel.is_set() or isinstance(exc, KeyboardInterrupt) or exc.code == "CANCELLED":
                _failure(command, i, name, _cancelled())
                return 130
            _failure(command, i, name, exc)
        return 1

    status = 0
    for index, name in enumerate(args.inputs):
        if index and cancel.is_set():
            return 130  # never report later inputs as started
        token = None
        published: dict[str, None] = {}  # ordered union of event paths and authoritative run/error paths
        try:
            _check(cancel)
            media = probe(name, tools)
            _check(cancel)
            if request is None:
                _record("media", index, name, **_media(media))
                continue
            assert caps is not None
            plan = make_plan(media, request, caps)
            preview = _plan(plan)
            token = preview["plan_id"]
            _record("plan", index, name, **preview)
            if command == "plan":
                if not plan.ready:
                    status = 1
                continue
            _check(cancel)
            if args.expect_plan is not None and token != args.expect_plan:
                raise CoreError("PLAN_CHANGED", "当前计划与指定预览不一致，请重新确认。")
            if not plan.ready:
                raise CoreError("PLAN_BLOCKED", "转换计划未通过检查，请查看 plan.issues。")

            def on_event(e: Event) -> None:
                path = str(e.path) if e.path is not None else None
                if e.kind == "published" and path is not None:
                    published[path] = None
                try:
                    _record("event", index, name, **event_fields(e, preview))
                except BrokenPipeError:
                    # The core isolates listener exceptions; explicitly stop further writes/conversion.
                    cancel.set()
                    raise

            destination = media.source.parent if args.source_folder else args.out_dir
            options = {}
            if args.overwrite_source:
                if Path(os.path.abspath(Path(name).expanduser())) != media.source:
                    raise CoreError("INVALID_PATH", "覆盖原文件时请直接指定实际文件路径，不支持链接。")
                options["overwrite_source"] = True
            files = run_plan(plan, tools, destination, on_event=on_event, cancel=cancel, **options)
            published.update(dict.fromkeys(map(str, files)))
            _record("result", index, name, ok=True, plan_id=token, published=list(published), error=None)
        except (CoreError, KeyboardInterrupt) as exc:
            if isinstance(exc, CoreError):
                published.update(dict.fromkeys(map(str, exc.published)))
            if isinstance(exc, KeyboardInterrupt) or cancel.is_set() or exc.code == "CANCELLED":
                cancel.set()
                _failure(command, index, name, _cancelled(), token, list(published))
                return 130
            _failure(command, index, name, exc, token, list(published))
            status = 1
    return status


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point; returns an exit code, including for help and syntax errors."""
    parser = _parser()
    try:
        args = parser.parse_args(argv)
        if args.command == "run" and args.expect_plan is not None and len(args.inputs) != 1:
            parser.error("--expect-plan 只能与一个 INPUT 使用")
        if args.command == "run" and args.overwrite_source:
            if not args.source_folder:
                parser.error("--overwrite-source 必须与 --source-folder 一起使用")
            if len({os.path.normcase(os.path.abspath(os.path.expanduser(p))) for p in args.inputs}) != len(args.inputs):
                parser.error("覆盖原文件时不能重复提交同一文件")
        cancel = threading.Event()
        with _interrupts(cancel):
            return _batch(args, cancel)
    except SystemExit as exc:  # standard argparse help / argument errors
        if isinstance(exc.code, int):
            return exc.code
        return 0 if exc.code is None else 1
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:
        return 1
