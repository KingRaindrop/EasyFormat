"""FFmpeg encoder selection and bounded, file-free runtime checks."""
from __future__ import annotations

import subprocess
import time
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor

from .model import Capabilities, Tools


VIDEO_ENCODERS = {"h264": "libx264", "hevc": "libx265", "av1": "libaom-av1", "vp9": "libvpx-vp9"}
# Order is the automatic priority, independent of the order of probe completion.
HARDWARE_ENCODERS = {
    "nvenc": {"h264": "h264_nvenc", "hevc": "hevc_nvenc", "av1": "av1_nvenc"},
    "qsv": {"h264": "h264_qsv", "hevc": "hevc_qsv", "av1": "av1_qsv", "vp9": "vp9_qsv"},
    "amf": {"h264": "h264_amf", "hevc": "hevc_amf", "av1": "av1_amf"},
}


def resolve_video_encoder(codec: str, acceleration: str | None, caps: Capabilities, *,
                          width: int | None = None, height: int | None = None) -> str | None:
    """Resolve once during planning; never change the encoder during execution."""
    software = VIDEO_ENCODERS.get(codec)
    if software not in caps.encoders:
        software = None
    if acceleration in (None, "cpu"):
        return software
    if acceleration == "auto":
        # Small frames and odd dimensions are often rejected by hardware.
        if software and ((width is not None and (width < 256 or width % 2)) or
                         (height is not None and (height < 128 or height % 2))):
            return software
        choices = HARDWARE_ENCODERS.values()
    elif isinstance(acceleration, str) and acceleration in HARDWARE_ENCODERS:
        choices = (HARDWARE_ENCODERS[acceleration],)
    else:
        return None
    for encoders in choices:
        candidate = encoders.get(codec)
        if candidate and candidate in caps.encoders and candidate in caps.hardware_encoders:
            return candidate
    return software if acceleration == "auto" else None


def device_args(encoders: Iterable[str | None]) -> list[str]:
    """Explicit QSV hardware device, disallowing the Intel software implementation."""
    if any(name in HARDWARE_ENCODERS["qsv"].values() for name in encoders):
        return ["-init_hw_device", "qsv=hw:hw"]
    return []


def hardware_args(encoder: str | None, index: int, quality: int = 23) -> list[str]:
    """Constant-quality controls, also used for the hardware capability check."""
    if encoder in HARDWARE_ENCODERS["nvenc"].values():
        return [f"-rc:{index}", "vbr", f"-cq:{index}", str(quality), f"-b:{index}", "0"]
    if encoder in HARDWARE_ENCODERS["qsv"].values():
        return [f"-global_quality:{index}", str(quality)]
    if encoder in HARDWARE_ENCODERS["amf"].values():
        # AMF AV1 uses a 0..255 quantizer scale; AVC and HEVC use 0..51.
        qp, step, ceiling = (4 * (quality + 1), 8, 255) if encoder == "av1_amf" else (quality, 2, 51)
        args = [f"-rc:{index}", "cqp", f"-qp_i:{index}", str(qp), f"-qp_p:{index}", str(min(ceiling, qp + step))]
        if encoder != "hevc_amf":
            args.extend((f"-qp_b:{index}", str(min(ceiling, qp + 2 * step))))
        return args
    return []


def _two_packets_each(output: bytes, streams: int) -> bool:
    """framecrc records: stream index, DTS, PTS, duration, size, checksum, ..."""
    timestamps: list[set[int]] = [set() for _ in range(streams)]
    for line in output.splitlines():
        if not line or line.startswith(b"#"):
            continue
        fields = line.split(b",", 5)
        try:
            if len(fields) != 6 or int(fields[4]) <= 0:
                return False
            index, pts = int(fields[0]), int(fields[2])
        except ValueError:
            return False
        if not 0 <= index < streams or pts in timestamps[index]:
            return False
        timestamps[index].add(pts)
    return all(len(pts) == 2 for pts in timestamps)


def _device_missing(group: list[str], stderr: bytes) -> bool:
    # Only shared device creation / loader errors rule out the whole group.
    # Session limits or a missing codec must be retried one codec at a time.
    if group[0].endswith("_qsv"):
        return b"for option 'init_hw_device'" in stderr
    if group[0].endswith("_amf"):
        return b"DLL amfrt64.dll failed to open" in stderr
    return b"Cannot load nvcuda.dll" in stderr or b"Cannot load nvEncodeAPI64.dll" in stderr


def detect_hardware_encoders(tools: Tools, compiled: frozenset[str], *, framecrc: bool = False) -> frozenset[str]:
    """Test a tiny encode, not just the build flags. Never open a user file.

    Probe vendors in parallel. When available, the framecrc muxer lets one
    process encode all supported codecs and verify each output individually.
    A missing driver, an unresponsive device or an unusable encoder never blocks
    software conversion. The caller caches the result for this toolchain.
    """
    groups = [[name for name in group.values() if name in compiled]
              for group in HARDWARE_ENCODERS.values()]
    if not any(groups):
        return frozenset()

    def test_group(group: list[str]) -> list[str]:
        passed = []
        deadline = time.monotonic() + 6
        attempts = [[name] for name in group]
        if framecrc and len(group) > 1:
            attempts.insert(0, group)
        for names in attempts:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            bulk = len(names) > 1
            source = "color=s=640x480:r=30,format=nv12" + (",trim=end_frame=2" if bulk else "")
            # Upload each synthetic frame once and share the device/frames
            # across NVENC codecs. If CUDA filters or this adapter are not
            # usable, the single-encoder probes retain normal device selection.
            shared = bulk and names[0].endswith("_nvenc")
            device = (["-init_hw_device", "cuda=ef:0", "-filter_hw_device", "ef"]
                      if shared else device_args(names))
            args = [tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-nostats",
                    "-xerror", *device, "-f", "lavfi", "-i", source]
            if bulk:
                if shared:
                    pads = "".join(f"[v{i}]" for i in range(len(names)))
                    args.extend(("-filter_complex", f"[0:v]hwupload,split={len(names)}{pads}"))
                for i, name in enumerate(names):
                    args.extend(("-map", f"[v{i}]" if shared else "0:v:0",
                                 f"-c:{i}", name, *hardware_args(name, i)))
                args.extend(("-f", "framecrc", "pipe:1"))
            else:
                args.extend(("-frames:v", "2", "-c:0", names[0], *hardware_args(names[0], 0),
                             "-progress", "pipe:1", "-f", "null", "-"))
            try:
                result = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, shell=False, timeout=min(3.0, remaining),
                                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except (OSError, subprocess.TimeoutExpired):
                continue
            if result.returncode:
                if _device_missing(group, result.stderr or b""):
                    break
            elif bulk:
                if _two_packets_each(result.stdout, len(names)):
                    return names
            elif b"frame=2" in result.stdout.splitlines():
                passed.append(names[0])
        return passed

    with ThreadPoolExecutor(max_workers=len(groups), thread_name_prefix="encoder-probe") as pool:
        return frozenset(name for group in pool.map(test_group, filter(bool, groups)) for name in group)
