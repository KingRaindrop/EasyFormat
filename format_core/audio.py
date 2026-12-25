"""Audio conversion presets shared by the native controls and the pure planner."""
from __future__ import annotations

from .model import Issue, Request, Stream

AUDIO_CHANNELS = (1, 2)
_MP3_RATES = (8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000)
_AAC_RATES = (*_MP3_RATES, 64000, 88200, 96000)
_PCM_RATES = tuple(sorted((*_AAC_RATES, 44000, 176400, 192000)))
_BITRATES = (32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)
_AAC_TARGETS = ("m4a", "mp4", "mkv", "mov")


def audio_options(target: str, sample_rate: int | None = None,
                  channels: int | None = None) -> tuple[tuple[int, ...], tuple[int, ...]]:
    """Return the selectable output rates (Hz) and bitrate targets (kbps)."""
    if target in ("flac", "wav"):
        return _PCM_RATES, ()
    if target == "mp3":
        # libmp3lame quietly rounds unsupported CBR values. Keep choices in
        # the correct MPEG rate family instead of accepting that substitution.
        if sample_rate and sample_rate <= 12000:
            return _MP3_RATES, (8, 16, 24, 32, 40, 48, 56, 64)
        if sample_rate and sample_rate <= 24000:
            return _MP3_RATES, (8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)
        return _MP3_RATES, _BITRATES
    if target in _AAC_TARGETS:
        # AAC-LC allows 6144 bits per 1024 samples per channel.
        limit = 6 * (sample_rate or 96000) * (channels or 2)
        return _AAC_RATES, tuple(b for b in _BITRATES if b * 1000 <= limit)
    if target == "webm":
        # The decoded Opus stream reports 48 kHz even for lower input rates.
        return (48000,), tuple(b for b in _BITRATES if b <= 256)
    return (), ()


def audio_issues(request: Request, target: str, tracks: list[Stream]) -> list[Issue]:
    rate, bitrate, channels = request.audio_sample_rate, request.audio_bitrate_kbps, request.audio_channels
    if rate is None and bitrate is None and channels is None:
        return []
    if request.mode != "transcode" or not (
        target in ("mp3", "m4a", "flac", "wav")
        or (target in ("mp4", "mov", "mkv", "webm") and request.encode_audio is True)
    ):
        return [Issue("INVALID_OPTION", "音频参数仅用于音频转码。转换视频时请先勾选「重新编码音频」。")]
    audio = [s for s in tracks if s.kind == "audio"]
    if not audio:
        return [Issue("NO_AUDIO", "要调整音频参数，请至少选择一条音轨。")]

    rates, bitrates = audio_options(target)
    if rate is not None and (type(rate) is not int or rate not in rates):
        return [Issue("INVALID_AUDIO_RATE", f"{target.upper()} 预设不支持所选采样率，请选择兼容的采样率。")]
    if channels is not None and (type(channels) is not int or channels not in AUDIO_CHANNELS):
        return [Issue("INVALID_AUDIO_CHANNELS", "声道数只支持自动、单声道或立体声。")]
    if bitrate is None:
        return []
    if not bitrates:
        return [Issue("INVALID_AUDIO_BITRATE", f"{target.upper()} 不提供目标码率选项。")]
    if type(bitrate) is not int:
        return [Issue("INVALID_AUDIO_BITRATE", "目标码率必须为整数，单位为 kbps。")]

    # A single request may select multiple tracks of different rates/layouts.
    issues = []
    for track in audio:
        source_rate = track.sample_rate
        effective = rate or (source_rate if source_rate in rates else None)
        _, allowed = audio_options(target, effective, channels or track.channels)
        if bitrate not in allowed:
            issues.append(Issue("INVALID_AUDIO_BITRATE", f"{target.upper()} 的当前采样率和声道数不支持此码率，请调整音频参数。", track.index))
    return issues
