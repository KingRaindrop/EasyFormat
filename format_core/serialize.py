"""Source details, plans and progress shared by desktop and command line."""
from __future__ import annotations

from dataclasses import asdict
from typing import Any

from .model import Event, MediaInfo, Plan, Stream, VIDEO_TRACK_FIELDS
from .video import video_estimate


def stream_fields(stream: Stream) -> dict[str, Any]:
    # Stream is frozen and contains only scalars and a tuple of strings.
    # Copy the mapping for the caller without recursively rebuilding every field.
    fields = vars(stream).copy()
    # Preserve every legacy key, including null ones. Only new fields are sparse.
    for key in (
        "level", "coded_width", "coded_height", "sample_aspect_ratio", "display_aspect_ratio", "r_frame_rate",
        "field_order", "color_range", "color_space", "color_transfer", "color_primaries", "chroma_location",
        "sample_fmt", "bits_per_raw_sample", "reported_bits_per_sample", "codec_tag_hex", "nb_frames",
        "duration", "start_time",
    ):
        if fields[key] is None:
            del fields[key]
    if not stream.display_transform:
        del fields["display_transform"]
    fields["attached_pic"] = stream.attached_pic
    return fields


def container_details_fields(media: MediaInfo) -> dict[str, float]:
    return {} if media.start_time is None else {"start_time": media.start_time}


def output_fields(plan: Plan) -> list[dict[str, Any]]:
    """Keep the CLI and workbench fingerprints identical for old and new requests."""
    outputs = []
    for spec in plan.outputs:
        tracks = []
        for t in spec.tracks:
            fields = {"index": t.index, "kind": t.kind, "input_codec": t.input_codec,
                      "codec": t.output_codec, "action": t.action, "encoder": t.encoder}
            for key in ("audio_sample_rate", "audio_bitrate_kbps", "audio_channels", *VIDEO_TRACK_FIELDS):
                value = getattr(t, key)
                if value is not None:
                    fields[key] = value
            tracks.append(fields)
        outputs.append({"format": spec.format, "muxer": spec.muxer, "keep_chapters": spec.keep_chapters,
                        "name_suffix": spec.name_suffix, "tracks": tracks})
        if spec.video_target_bytes is not None:
            outputs[-1]["video_target_bytes"] = spec.video_target_bytes
        if spec.cpu_whole_only:
            outputs[-1]["cpu_whole_only"] = True
    return outputs


def estimate_fields(plan: Plan) -> dict[str, Any]:
    """Advisory figures are never part of the confirmed execution fingerprint."""
    estimate = video_estimate(plan)
    return {"estimate": estimate} if estimate else {}


def event_fields(event: Event, preview: dict) -> dict[str, Any]:
    """Blend the initial estimate with actual muxed bytes as encoding progresses."""
    fields = {**asdict(event), "path": str(event.path) if event.path is not None else None}
    if event.cpu_choice is None:
        del fields["cpu_choice"]
    if event.gpu_pipeline is None:
        del fields["gpu_pipeline"]
    if event.resume is None:
        del fields["resume"]
    if event.source_notice is None:
        del fields["source_notice"]
    fraction, written = event.fraction, event.output_bytes
    # FFmpeg flushes in blocks. Ignore tiny early samples and restart on each retry.
    if (event.kind == "progress" and preview.get("estimate") and fraction and 0.10 <= fraction <= 1
            and written and written >= 512 * 1024):
        extrapolated = written / fraction
        expected = preview["estimate"].get("output_bytes") or extrapolated
        predicted = (1 - fraction) * expected + fraction * extrapolated
        fields["estimated_output_bytes"] = max(written, round(predicted))
    return fields
