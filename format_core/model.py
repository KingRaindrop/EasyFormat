"""Public value types for the headless format factory. Track indices are absolute ffprobe indices."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal


class CoreError(Exception):
    """Stable code for callers; detail may contain diagnostic output from a local tool."""

    def __init__(self, code: str, message: str, *, detail: str = "", returncode: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.detail = detail
        self.returncode = returncode  # Preserve native process status separately from untrusted stderr.
        # A multi-track export is committed one file at a time.
        self.published: tuple[Path, ...] = ()


@dataclass(frozen=True)
class Tools:
    ffmpeg: str = "ffmpeg"
    ffprobe: str = "ffprobe"


@dataclass(frozen=True)
class Capabilities:
    muxers: frozenset[str]
    encoders: frozenset[str]
    hardware_encoders: frozenset[str] = frozenset()  # passed the hardware encoding smoke test


@dataclass(frozen=True)
class SourceStamp:
    size: int
    mtime_ns: int


@dataclass(frozen=True)
class Stream:
    index: int
    kind: str  # video, audio, subtitle, data, attachment, unknown, ...
    codec: str  # ffprobe codec_name, not the encoder implementation name
    language: str | None = None
    title: str | None = None
    channels: int | None = None
    sample_rate: int | None = None
    channel_layout: str | None = None
    width: int | None = None
    height: int | None = None
    dispositions: tuple[str, ...] = ()
    codec_tag: str | None = None
    codec_long_name: str | None = None
    profile: str | None = None
    bit_rate: int | None = None  # bits per second as reported, not inferred
    avg_frame_rate: float | None = None
    pix_fmt: str | None = None
    bits_per_sample: int | None = None  # legacy audio field: raw precision first, reported sample bits second
    level: int | None = None  # raw ffprobe value; interpretation is codec-specific
    coded_width: int | None = None
    coded_height: int | None = None
    sample_aspect_ratio: str | None = None  # ffprobe N:D ratio
    display_aspect_ratio: str | None = None  # ffprobe N:D ratio; not derived
    r_frame_rate: float | None = None  # ffprobe base rate, not live playback FPS
    field_order: str | None = None
    color_range: str | None = None
    color_space: str | None = None
    color_transfer: str | None = None
    color_primaries: str | None = None
    chroma_location: str | None = None
    sample_fmt: str | None = None  # as reported by ffprobe; not an audio output device format
    bits_per_raw_sample: int | None = None  # video or audio, not inferred from pix_fmt/sample_fmt
    reported_bits_per_sample: int | None = None  # exact positive ffprobe bits_per_sample; audio only
    codec_tag_hex: str | None = None
    nb_frames: int | None = None  # reported without reading/counting all frames
    duration: float | None = None  # stream seconds; not inherited from the container
    start_time: float | None = None  # stream seconds, can be negative
    display_transform: bool = False  # let FFmpeg's software autorotation handle a display matrix

    @property
    def attached_pic(self) -> bool:
        return "attached_pic" in self.dispositions


@dataclass(frozen=True)
class Chapter:
    start: float | None
    end: float | None
    title: str | None = None


@dataclass(frozen=True)
class MediaInfo:
    source: Path
    format_names: tuple[str, ...]
    streams: tuple[Stream, ...]
    duration: float | None = None  # seconds, None if unknown
    chapters: tuple[Chapter, ...] = ()
    stamp: SourceStamp | None = None
    format_long_name: str | None = None
    bit_rate: int | None = None  # container bit rate in bits per second
    start_time: float | None = None  # as reported by the container, in seconds


@dataclass(frozen=True)
class Request:
    mode: Literal["remux", "extract", "transcode"]
    target: str = "auto"  # logical format, e.g. mkv, m4a (not a muxer or path)
    indices: tuple[int, ...] | None = None  # None = all relevant streams, () = invalid
    encode_audio: bool = False  # video transcode: False keeps audio, True explicitly encodes it
    video_codec: Literal['h264', 'hevc', 'av1', 'vp9'] | None = None  # None uses the container's legacy default
    video_acceleration: str | None = None  # None preserves legacy CPU-only behavior
    audio_sample_rate: int | None = None
    audio_bitrate_kbps: int | None = None
    audio_channels: int | None = None
    video_rate_mode: str | None = None  # smart, source, vbr, cbr, size or quality
    video_bitrate_kbps: int | None = None  # per encoded video stream
    video_quality: int | None = None  # 1..51, lower is higher quality
    video_preset: str | None = None
    video_width: int | None = None
    video_height: int | None = None
    video_fps: float | None = None
    video_target_bytes: int | None = None  # size mode, entire file including audio
    video_threads: int | None = None  # CPU encoder budget, shared across segments
    video_segments: int | None = None  # manual segment count
    video_cpu_auto: bool | None = None  # choose CPU threads and segments when the job starts


VIDEO_TRACK_FIELDS = ("video_rate_mode", "video_bitrate_kbps", "video_quality", "video_preset",
                      "video_width", "video_height", "video_fps", "video_threads", "video_segments", "video_cpu_auto")
VIDEO_REQUEST_FIELDS = (*VIDEO_TRACK_FIELDS, "video_target_bytes")


def request_fields(request: Request) -> dict:
    """Request fields shared by the command line and desktop plan fingerprints."""
    # Request consists of scalars and an immutable tuple of absolute indices.
    fields = vars(request).copy()
    # Preserve both the response shape and the fingerprint of old requests.
    for key in ('video_codec', 'video_acceleration', 'audio_sample_rate', 'audio_bitrate_kbps', 'audio_channels',
                *VIDEO_REQUEST_FIELDS):
        if fields[key] is None or (key == "video_cpu_auto" and fields[key] is False):
            del fields[key]
    return fields


@dataclass(frozen=True)
class TrackAction:
    index: int  # absolute input stream index
    kind: str
    input_codec: str
    output_codec: str  # expected ffprobe name
    encoder: str | None = None  # None = stream copy. Never a fallback.
    audio_sample_rate: int | None = None  # Hz, explicit transcode overrides only
    audio_bitrate_kbps: int | None = None  # target bitrate, not a measured result
    audio_channels: int | None = None
    video_rate_mode: str | None = None  # smart, source, vbr, cbr, size or quality
    video_bitrate_kbps: int | None = None  # per encoded video stream
    video_quality: int | None = None  # 1..51, lower is higher quality
    video_preset: str | None = None
    video_width: int | None = None
    video_height: int | None = None
    video_fps: float | None = None
    video_threads: int | None = None
    video_segments: int | None = None
    video_cpu_auto: bool | None = None

    @property
    def action(self) -> str:
        return "copy" if self.encoder is None else "encode"


@dataclass(frozen=True)
class OutputSpec:
    format: str  # logical format, also file extension, never supplied as a path
    muxer: str
    tracks: tuple[TrackAction, ...]  # tuple order = absolute output stream order
    keep_chapters: bool
    name_suffix: str = ""  # e.g. '.a2' for an audio-only export
    video_target_bytes: int | None = None  # total budget for smart and size, including other streams
    cpu_whole_only: bool = False  # no MP4 muxer for automatic segment intermediates


@dataclass(frozen=True)
class Issue:
    code: str
    message: str
    index: int | None = None  # offending absolute input index, when applicable


@dataclass(frozen=True)
class Plan:
    media: MediaInfo
    request: Request
    outputs: tuple[OutputSpec, ...]
    issues: tuple[Issue, ...] = ()  # blocking issues; never execute a subset silently
    excluded: tuple[int, ...] = ()  # source indices not requested, for preview

    @property
    def ready(self) -> bool:
        return not self.issues and bool(self.outputs)


@dataclass(frozen=True)
class Event:
    kind: Literal["started", "progress", "published", "failed", "cancelled"]
    output_index: int  # zero-based; -1 for failure before the first output
    seconds: float | None = None
    fraction: float | None = None  # per output; unknown duration => None, 1 only on publish
    path: Path | None = None  # final path is authoritative only when published
    code: str | None = None
    message: str | None = None
    output_bytes: int | None = None
    speed: str | None = None
    cpu_choice: dict | None = None  # live decision, excluded from the confirmed plan
    gpu_pipeline: dict | None = None  # actual decode/filter path, independent of the reviewed encoder
    resume: dict | None = None  # saved and reused video segments for this attempt
    source_notice: str | None = None  # outcome of explicitly requested source replacement
