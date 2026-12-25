"""Hardware video frames stay on one device from decode to the selected encoder."""
from __future__ import annotations

from dataclasses import dataclass, replace

from .hardware import HARDWARE_ENCODERS
from .model import CoreError, MediaInfo, OutputSpec, Stream, TrackAction

# Backend, FFmpeg hardware surface, decoder label. Device selection stays
# consistent with the encoder that passed the real capability test.
_DEVICES = {
    "nvenc": ("cuda", "NVDEC"),
    "qsv": ("qsv", "QSV"),
    "amf": ("amf", "AMF"),
}
_INPUT_CODECS = {"h264", "hevc", "av1", "vp9"}
_TEN_BIT = {"yuv420p10le", "p010le"}


@dataclass(frozen=True)
class GpuPipeline:
    backend: str
    source: Stream
    filters: tuple[str, ...] = ()
    operations: tuple[str, ...] = ()
    reason: str = ""  # nonempty means CPU decode/filter + original hardware encoder
    mixed: bool = False
    software_filters: bool = False

    @property
    def surface(self) -> str:
        return _DEVICES[self.backend][0]

    def input_args(self) -> list[str]:
        if self.reason:
            return []
        i = self.source.index
        args = [f"-hwaccel:{i}", self.surface, f"-hwaccel_output_format:{i}", self.surface]
        if self.backend == "qsv":
            # Reuse the hardware-only device initialized by device_args().
            args.extend((f"-hwaccel_device:{i}", "hw"))
        if self.backend in ("qsv", "amf"):
            # FFmpeg's software and hardware decoders have different names.
            # Use only the fixed codec allowlist below, never raw probe text.
            args.extend((f"-c:{i}", f"{self.source.codec}_{self.backend}"))
        return args

    def hybrid(self, reason: str) -> GpuPipeline:
        return replace(self, filters=(), reason=reason)

    def snapshot(self) -> dict:
        decoder = "CPU" if self.reason else _DEVICES[self.backend][1]
        encoder = "逐轨" if self.mixed else self.backend.upper()
        filters = "、".join(self.operations)
        if self.reason and (filters or self.software_filters or self.source.display_transform):
            filters = "CPU 滤镜"
        summary = " → ".join(x for x in (f"{decoder} 解码", filters, f"{encoder} 编码") if x)
        return {"mode": "hybrid" if self.reason else "gpu", "decoder": decoder,
                "filters": filters or "无需滤镜", "encoder": encoder,
                "summary": summary, "reason": self.reason}

    def can_retry(self, exc: CoreError) -> bool:
        if self.reason:
            return False
        if exc.code == "GPU_VERIFY_FAILED":
            return True
        if exc.code != "FFMPEG_FAILED":
            return False
        # Avoid re-encoding for a disk, muxer, input or permission problem.
        error = exc.detail.lower()
        if any(s in error for s in ("no space left", "permission denied", "access is denied",
                                    "error writing", "error muxing", "no such file", "invalid data found",
                                    "unable to choose an output format", "error while opening encoder",
                                    "error opening encoder",
                                    "could not write header", "no capable devices found")):
            return False
        # FFmpeg also prints "Error opening output file <path>" after a
        # filter error. Ignore those trailing paths when matching device names.
        error = " ".join(line for line in error.splitlines()
                          if not line.startswith(("error opening input file", "error opening output file")))
        return any(s in error for s in (
            "cuda", "cuvid", "nvdec", "qsv", "amf", "hwaccel", "hwframe", "hw_frames",
            "hardware device", "device setup", "decoder", "failed to inject frame",
            "error reinitializing filters", "impossible to convert", "no such filter",
            "failed to configure output", "pixel format", "filtergraph", "auto_scale",
        ))

    def verify(self, track: TrackAction, result: Stream) -> None:
        if self.reason or track.index != self.source.index:
            return
        if track.video_width:
            if result.sample_aspect_ratio not in (None, "1:1"):
                raise CoreError("GPU_VERIFY_FAILED", "缩放后的像素宽高比异常。")
        elif (self.source.width, self.source.height) != (result.width, result.height):
            raise CoreError("GPU_VERIFY_FAILED", "硬件解码后的画面尺寸异常。")
        if self.source.pix_fmt in _TEN_BIT and result.pix_fmt not in _TEN_BIT:
            raise CoreError("GPU_VERIFY_FAILED", "硬件处理未保留 10 位画面。")


def _fit(source: Stream, w: int, h: int) -> tuple[int, int]:
    # Use the source's display aspect ratio, not just the coded dimensions.
    # Both the content and the output canvas need even sizes for 4:2:0.
    x, y = map(int, (source.sample_aspect_ratio or "1:1").split(":"))
    num, den = source.width * x, source.height * y
    return max(2, min(w, h * num // den) // 2 * 2), max(2, min(h, w * den // num) // 2 * 2)


def _configure(pipeline: GpuPipeline, track: TrackAction) -> GpuPipeline:
    source, backend = pipeline.source, pipeline.backend
    if source.display_transform:
        return pipeline.hybrid("保留原片的旋转或镜像方向，由 CPU 处理画面。")
    if source.field_order not in (None, "progressive", "unknown"):
        return pipeline.hybrid("隔行视频由 CPU 解码，保留原场序。")
    if source.codec not in _INPUT_CODECS or source.pix_fmt not in {"yuv420p", "nv12", *_TEN_BIT}:
        return pipeline.hybrid("源编码或像素格式不适合当前硬件解码。")
    if not source.width or not source.height or source.width % 2 or source.height % 2:
        return pipeline.hybrid("源尺寸不适合硬件解码。")
    if source.pix_fmt in _TEN_BIT and track.output_codec not in ("hevc", "av1", "vp9"):
        return pipeline.hybrid("位深转换由 CPU 处理。")
    filters, operations = [], []
    if track.video_fps:
        # fps drops/repeats hardware frame references without downloading pixels.
        filters.append(f"fps={track.video_fps:g}:eof_action=pass")
        operations.append("帧率调整")
    w, h = track.video_width, track.video_height
    # After the orientation and even-dimension checks above, an explicit
    # square-pixel match needs neither a scaler nor SAR correction. An
    # unspecified SAR is not evidence of square pixels.
    same_canvas = (w, h) == (source.width, source.height) and source.sample_aspect_ratio == "1:1"
    if w and h and not same_canvas:
        width, height = _fit(source, w, h)
        pad = (width, height) != (w, h)
        if pad and (backend != "nvenc" or source.pix_fmt in _TEN_BIT or source.color_range == "pc"):
            return pipeline.hybrid("当前硬件滤镜不适合此画面的补边，由 CPU 等比缩放。")
        if backend == "nvenc":
            filters.append(f"scale_cuda=w={width}:h={height}:interp_algo=lanczos")
            operations.append("CUDA 缩放")
            if pad:
                filters.append(f"pad_cuda={w}:{h}:trunc((ow-iw)/4)*2:trunc((oh-ih)/4)*2:black")
                operations.append("补边")
        elif backend == "qsv":
            filters.append(f"scale_qsv=w={w}:h={h}:mode=hq")
            operations.append("QSV 缩放")
        else:
            filters.append(f"vpp_amf=w={w}:h={h}:scale_type=bicubic")
            operations.append("AMF 缩放")
        # pad_cuda can change SAR while preserving the input DAR.
        filters.append("setsar=1")
    return replace(pipeline, filters=tuple(filters), operations=tuple(operations))


def select_pipeline(media: MediaInfo, spec: OutputSpec) -> GpuPipeline | None:
    videos = [t for t in spec.tracks if t.kind == "video" and t.encoder]
    match = next(((t, k) for t in videos for k, enc in HARDWARE_ENCODERS.items()
                  if t.encoder in enc.values()), None)
    if not match:
        return None
    track, backend = match
    source = next(s for s in media.streams if s.index == track.index)
    # A software fallback still uses the requested filters, even if the
    # hardware pipeline can pass through an already matching frame.
    pipeline = GpuPipeline(backend, source, software_filters=bool(track.video_fps or track.video_width))
    if len(videos) != 1:
        pipeline = replace(pipeline, mixed=any(v.encoder != track.encoder for v in videos))
        return pipeline.hybrid("多条视频轨由 CPU 分别解码，按预览逐轨编码。")
    return _configure(pipeline, track)
