"""P1 static image probing, planning, and safe conversion (JPG/PNG/WebP/BMP + read-only HEIC/HEIF)."""
from __future__ import annotations

import os
import stat
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

from .model import CoreError, MediaInfo, OutputSpec, Plan, Request, SourceStamp, Stream, Tools, TrackAction
from .output import note_publication

IMAGE_INPUT_EXTENSIONS = frozenset({"jpg", "jpeg", "jfif", "png", "webp", "bmp", "dib", "gif", "heic", "heif", "hif"})
IMAGE_OUTPUT_FORMATS = frozenset({"jpg", "png", "webp", "bmp", "pdf"})
_HEIF_EXTENSIONS = frozenset({"heic", "heif", "hif"})
_WINDOWS_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_PIL_SAVE_FORMAT = {"jpg": "JPEG", "png": "PNG", "webp": "WEBP", "bmp": "BMP", "pdf": "PDF"}


@dataclass(frozen=True)
class ImageOptions:
    background: str = "#ffffff"
    quality: int = 90
    lossless: bool = False


def is_image_path(path: str | Path) -> bool:
    return Path(path).suffix.lower().lstrip(".") in IMAGE_INPUT_EXTENSIONS


def _parse_hex_rgb(color: str) -> tuple[int, int, int]:
    cleaned = color.strip().lstrip("#")
    if len(cleaned) != 6:
        raise CoreError("INVALID_OPTION", "透明铺底颜色须为 6 位十六进制色值（如 #ffffff）。")
    try:
        return int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16)
    except ValueError as exc:
        raise CoreError("INVALID_OPTION", "透明铺底颜色格式无效。") from exc


def _stamp(path: Path) -> SourceStamp:
    st = path.stat()
    if not stat.S_ISREG(st.st_mode):
        raise ValueError("不是常规文件")
    return SourceStamp(st.st_size, st.st_mtime_ns)


def _decode_heif_with_ffmpeg(source: Path, tools: Tools, dst_png: Path) -> None:
    proc = subprocess.run(
        [tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-n",
         "-protocol_whitelist", "file", "-i", str(source), "-frames:v", "1", "-f", "image2", "-c:v", "png", str(dst_png)],
        stdin=subprocess.DEVNULL, capture_output=True, timeout=30, shell=False, creationflags=_WINDOWS_FLAGS,
    )
    if proc.returncode != 0 or not dst_png.is_file() or dst_png.stat().st_size == 0:
        detail = proc.stderr.decode("utf-8", "replace").strip()[-2000:]
        raise CoreError("PROBE_FAILED", "无法解码此 HEIC/HEIF 图片（可能需要完整 HEVC 解码器或 pillow-heif）。",
                        detail=detail, returncode=proc.returncode)


def _open_pillow(source: Path, tools: Tools | None) -> tuple[Image.Image, str, tempfile.TemporaryDirectory | None]:
    """Return an open Pillow image, detected codec name, and optional temp dir to keep alive."""
    try:
        img = Image.open(source)
        img.load()
        fmt = (img.format or source.suffix.lstrip(".") or "unknown").lower()
        return img, fmt, None
    except (UnidentifiedImageError, OSError) as exc:
        if source.suffix.lower().lstrip(".") in _HEIF_EXTENSIONS and tools is not None:
            tmp = tempfile.TemporaryDirectory(prefix=".format-heif-")
            png_path = Path(tmp.name) / "decoded.png"
            try:
                _decode_heif_with_ffmpeg(source, tools, png_path)
                img = Image.open(png_path)
                img.load()
                return img, "heic", tmp
            except Exception:
                tmp.cleanup()
                raise
        raise CoreError("PROBE_FAILED", "无法识别或读取该图片文件。", detail=str(exc)) from exc


@dataclass(frozen=True)
class DecodedImage:
    media: MediaInfo
    pixels: Image.Image


def probe_image(path: str | Path, tools: Tools | None = None) -> MediaInfo:
    """Previews store metadata only, never the decoded pixels."""
    with open_image_source(path, tools) as image:
        return image.media


@lru_cache(maxsize=64)
def _image_stream(codec: str, title: str, width: int, height: int, dispositions: tuple[str, ...]) -> Stream:
    # Only the immutable format description is shared. Pixels, paths and
    # file identities remain specific to the current open_image_source call.
    return Stream(index=0, kind="image", codec=codec, title=title, width=width,
                  height=height, dispositions=dispositions)


@contextmanager
def open_image_source(path: str | Path, tools: Tools | None = None) -> Iterator[DecodedImage]:
    """Keep one fresh decode alive for the duration of an individual job."""
    try:
        source = Path(os.fspath(path)).expanduser().resolve(strict=True)
        before = _stamp(source)
    except (OSError, TypeError, ValueError) as exc:
        raise CoreError("INVALID_INPUT", "无法读取图片，请选择存在的本地常规文件。", detail=str(exc)) from exc

    img, fmt, tmp = _open_pillow(source, tools)
    try:
        width, height = img.size
        has_alpha = "A" in img.getbands() or "transparency" in img.info
        n_frames = int(getattr(img, "n_frames", 1) or 1)
        is_animated = bool(getattr(img, "is_animated", False) and n_frames > 1)
        dispositions = tuple(
            flag for flag, active in (
                ("alpha", has_alpha),
                ("animated", is_animated),
                ("icc", bool(img.info.get("icc_profile"))),
            ) if active
        )
        codec = "jpeg" if fmt == "jpg" else fmt
        title = f"{img.mode} · {n_frames} 帧" if is_animated else img.mode
        stream = _image_stream(codec, title, width, height, dispositions)
        _check_stamp(source, before)
        media = MediaInfo(source, (codec,), (stream,), stamp=before)
        yield DecodedImage(media, img)
    finally:
        img.close()
        if tmp is not None:
            tmp.cleanup()


def _check_stamp(source: Path, expected: SourceStamp | None) -> None:
    try:
        if expected is None or _stamp(source) == expected:
            return
    except (OSError, ValueError):
        pass
    raise CoreError("SOURCE_CHANGED", "源图片在处理期间发生变化，请重新预览。")


def plan_image(media: MediaInfo, request: Request) -> Plan:
    """Build a fail-closed Plan for P1 static image conversion."""
    from .model import Issue

    issues: list[Issue] = []
    target = (request.target or "").strip().lower()
    if target == "jpeg":
        target = "jpg"
    if not media.streams or media.streams[0].kind != "image":
        issues.append(Issue("NOT_IMAGE", "源文件不是受支持的静态图片。"))
    elif target not in IMAGE_OUTPUT_FORMATS:
        issues.append(Issue("INVALID_TARGET", "当前图片转换支持输出 JPG、PNG、WebP 或 BMP。"))
    if issues:
        return Plan(media, request, (), tuple(issues), ())

    src = media.streams[0]
    out_codec = "jpeg" if target == "jpg" else target
    action = TrackAction(0, "image", src.codec, out_codec, encoder=f"pillow-{target}")
    spec = OutputSpec(target, target, (action,), keep_chapters=False, name_suffix="")
    return Plan(media, request, (spec,), (), ())


def _publish(staged: Path, folder: Path, stem: str, ext: str) -> Path:
    for number in range(1, 10001):
        suffix = "" if number == 1 else f" ({number})"
        candidate = folder / f"{stem}{suffix}.{ext}"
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


def convert_image(
    plan: Plan,
    tools: Tools | None = None,
    out_dir: str | Path | None = None,
    *,
    options: ImageOptions | None = None,
) -> tuple[Path, ...]:
    """Convert a planned static image via staging directory, verify readability, and publish atomically."""
    if not plan.ready:
        raise CoreError("PLAN_BLOCKED", "图片转换计划未通过检查。", detail="; ".join(i.message for i in plan.issues))
    with open_image_source(plan.media.source, tools) as decoded:
        return convert_decoded_image(plan, decoded, out_dir, options=options)


def convert_decoded_image(
    plan: Plan,
    decoded: DecodedImage,
    out_dir: str | Path | None = None,
    *,
    options: ImageOptions | None = None,
) -> tuple[Path, ...]:
    """Consume job-local pixels only after the fresh plan matches the user's preview."""
    if not plan.ready:
        raise CoreError("PLAN_BLOCKED", "图片转换计划未通过检查。")
    if decoded.media != plan.media:
        raise CoreError("SOURCE_CHANGED", "源图片已变化，请重新预览。")
    opts = options or ImageOptions()
    bg_rgb = _parse_hex_rgb(opts.background)
    spec = plan.outputs[0]
    directory = (Path(out_dir) if out_dir is not None else plan.media.source.parent / "已转换").resolve()
    directory.mkdir(parents=True, exist_ok=True)

    img = decoded.pixels
    try:
        # Pillow otherwise copies the full image even for a no-op transpose
        # or a conversion to its current mode. This decode belongs to this job.
        ImageOps.exif_transpose(img, in_place=True)
        icc = img.info.get("icc_profile")
        has_alpha = "A" in img.getbands() or "transparency" in img.info
        mode = "RGBA" if has_alpha else "RGB"
        out_img = img if img.mode == mode else img.convert(mode)
        if has_alpha and spec.format in ("jpg", "bmp", "pdf"):
            canvas = Image.new("RGB", out_img.size, bg_rgb)
            canvas.paste(out_img, mask=out_img)  # An RGBA mask uses the alpha band directly.
            out_img = canvas

        with tempfile.TemporaryDirectory(prefix=".format-img-", dir=directory) as stage:
            staged = Path(stage) / f"output.{spec.format}"
            save_kwargs: dict = {}
            if icc and spec.format in ("jpg", "png", "webp"):
                save_kwargs["icc_profile"] = icc
            if spec.format == "jpg":
                save_kwargs["quality"] = max(1, min(100, int(opts.quality)))
                save_kwargs["optimize"] = True
            elif spec.format == "webp":
                save_kwargs["quality"] = max(1, min(100, int(opts.quality)))
                save_kwargs["lossless"] = bool(opts.lossless)
            out_img.save(staged, format=_PIL_SAVE_FORMAT[spec.format], **save_kwargs)
            if not staged.is_file() or staged.stat().st_size == 0:
                raise CoreError("VERIFY_FAILED", "图片转换未生成非空文件。")
            if spec.format != "pdf":
                with Image.open(staged) as check:
                    check.verify()
            _check_stamp(plan.media.source, plan.media.stamp)
            final = _publish(staged, directory, plan.media.source.stem, spec.format)
            return (final,)
    except CoreError:
        raise
    except Exception as exc:
        raise CoreError("IMAGE_FAILED", "图片转换失败。", detail=str(exc)) from exc
