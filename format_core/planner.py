"""Pure, fail-closed planning. Codec names below are ffprobe names, not encoder names.

A whitelist match means the combination is eligible, not that damaged packets,
codec-specific profiles or metadata are guaranteed to mux. No fallback is planned.
"""
from __future__ import annotations

from .audio import audio_issues
from .hardware import HARDWARE_ENCODERS, VIDEO_ENCODERS, resolve_video_encoder
from .model import Capabilities, Issue, MediaInfo, OutputSpec, Plan, Request, Stream, TrackAction
from .video import configure_video, video_issues


# Logical extension -> exact -f argument. The extension is never used to infer a muxer.
_MUXERS = {
    'mp4': 'mp4', 'mkv': 'matroska', 'mov': 'mov', 'webm': 'webm',
    'm4a': 'ipod', 'mp3': 'mp3', 'flac': 'flac', 'opus': 'opus',
    'ogg': 'ogg', 'wav': 'wav', 'mka': 'matroska',
    'ac3': 'ac3', 'eac3': 'eac3', 'dts': 'dts',
    'gif': 'gif', 'apng': 'apng',
}
_QUICKTIME = frozenset({'mov', 'mp4', 'm4a'})
_MATROSKA = frozenset({'matroska', 'webm'})
FORMAT_ALIASES: dict[str, frozenset[str]] = {
    # ffprobe reports demuxer families; this check alone cannot distinguish MP4 from MOV.
    'mp4': _QUICKTIME, 'mov': _QUICKTIME, 'm4a': _QUICKTIME,
    'mkv': _MATROSKA, 'webm': _MATROSKA, 'mka': _MATROSKA,
    'opus': frozenset({'ogg'}), 'ogg': frozenset({'ogg'}),
    **{fmt: frozenset({fmt}) for fmt in ('mp3', 'flac', 'wav', 'ac3', 'eac3', 'dts', 'gif', 'apng')},
}

_WAV_PCM = frozenset({'pcm_u8', 'pcm_s16le', 'pcm_s24le', 'pcm_s32le', 'pcm_f32le', 'pcm_f64le'})
_MOV_AUDIO = {'aac', 'alac', 'mp3', 'ac3', 'eac3'} | _WAV_PCM | {'pcm_s16be', 'pcm_s24be', 'pcm_s32be'}
_MKV_AUDIO = _MOV_AUDIO | {'mp2', 'flac', 'opus', 'vorbis', 'dts'}
_VIDEO_FORMATS = frozenset({'mp4', 'mov', 'mkv', 'webm'})
# 'cover' is a video stream with attached_pic disposition, NOT regular video.
# No data stream is currently whitelisted. Unknown attachment MIME/codec is not guessed.
_COPY = {
    'mp4': {'video': {'h264', 'hevc', 'mpeg4', 'av1'}, 'audio': {'aac', 'alac', 'mp3', 'ac3', 'eac3'},
            'subtitle': {'mov_text'}, 'cover': {'mjpeg', 'png'}},
    'mov': {'video': {'h264', 'hevc', 'mpeg4', 'prores'}, 'audio': _MOV_AUDIO, 'subtitle': {'mov_text'}},
    'mkv': {'video': {'h264', 'hevc', 'av1', 'mpeg4', 'mpeg1video', 'mpeg2video', 'vp8', 'vp9', 'ffv1', 'theora'},
            'audio': _MKV_AUDIO, 'subtitle': {'ass', 'ssa', 'subrip', 'hdmv_pgs_subtitle', 'dvd_subtitle', 'dvb_subtitle'},
            'attachment': {'ttf', 'otf'}},
    'webm': {'video': {'vp8', 'vp9', 'av1'}, 'audio': {'vorbis', 'opus'}, 'subtitle': {'webvtt'}},
    'm4a': {'audio': {'aac', 'alac'}}, 'mp3': {'audio': {'mp3'}}, 'flac': {'audio': {'flac'}},
    'opus': {'audio': {'opus'}}, 'ogg': {'audio': {'opus', 'vorbis'}}, 'wav': {'audio': _WAV_PCM},
    'mka': {'audio': _MKV_AUDIO},
    'ac3': {'audio': {'ac3'}}, 'eac3': {'audio': {'eac3'}}, 'dts': {'audio': {'dts'}},
}
_RECOMMENDED_AUDIO = {
    'aac': 'm4a', 'alac': 'm4a', 'mp3': 'mp3', 'flac': 'flac', 'opus': 'opus', 'vorbis': 'ogg',
    'ac3': 'ac3', 'eac3': 'eac3', 'dts': 'dts', **{pcm: 'wav' for pcm in _WAV_PCM},
}
VIDEO_CODEC_OPTIONS = {
    'mp4': ('h264', 'hevc', 'av1', 'vp9'),
    'mkv': ('h264', 'hevc', 'av1', 'vp9'),
    'mov': ('h264', 'hevc'),
    'webm': ('vp9', 'av1'),
}
VIDEO_DEFAULT_CODEC = {target: codecs[0] for target, codecs in VIDEO_CODEC_OPTIONS.items()}
VIDEO_CODEC_MODE_ISSUE = Issue('INVALID_OPTION', 'video_codec 仅用于 MP4、MKV、MOV 或 WebM 的视频转码。')
_AAC = ('aac', 'aac')
_OPUS = ('opus', 'libopus')
_VIDEO_AUDIO_ENCODERS = {'mp4': _AAC, 'mkv': _AAC, 'mov': _AAC, 'webm': _OPUS}
_AUDIO_ENCODERS = {'m4a': _AAC, 'mp3': ('mp3', 'libmp3lame'), 'flac': ('flac', 'flac'), 'wav': ('pcm_s16le', 'pcm_s16le')}
_ANIM_ENCODERS = {'gif': ('gif', 'gif'), 'apng': ('apng', 'apng')}


def _select(media: MediaInfo, request: Request, audio_only: bool, issues: list[Issue]) -> tuple[list[Stream], tuple[int, ...]]:
    """Validate indices, preserve probe order and never interpret an index as an ordinal."""
    known: dict[int, Stream] = {}
    for stream in media.streams:
        idx = stream.index
        if type(idx) is not int or idx < 0:
            issues.append(Issue('INVALID_SOURCE_INDEX', '探测结果含无效的轨道索引。', idx if type(idx) is int else None))
        elif idx in known:
            issues.append(Issue('DUPLICATE_SOURCE_INDEX', '探测结果的绝对轨道索引重复，无法安全映射。', idx))
        else:
            known[idx] = stream
    if not media.streams:
        issues.append(Issue('NO_STREAMS', '源文件没有可处理的轨道。'))
    if audio_only and not any(s.kind == 'audio' for s in known.values()):
        issues.append(Issue('NO_AUDIO', '源文件没有音轨。'))

    wanted: set[int] = set()
    if request.indices is None:
        wanted = {i for i, s in known.items() if not audio_only or s.kind == 'audio'}
    elif not isinstance(request.indices, (tuple, list)):
        issues.append(Issue('INVALID_SELECTION', '显式选择必须是绝对轨道索引列表，而非单个值。'))
    else:
        if not request.indices:
            issues.append(Issue('EMPTY_SELECTION', '显式轨道列表为空，请至少选择一条轨道。'))
        for idx in request.indices:
            if type(idx) is not int or idx < 0:
                issues.append(Issue('INVALID_INDEX', '轨道索引必须是非负整数。', idx if type(idx) is int else None))
                continue
            if idx in wanted:
                issues.append(Issue('DUPLICATE_INDEX', '同一绝对轨道索引被重复选择。', idx))
            if idx not in known:
                issues.append(Issue('UNKNOWN_INDEX', '源文件中不存在这个绝对轨道索引。', idx))
            wanted.add(idx)
    selected = [s for i, s in known.items() if i in wanted]
    if audio_only:
        for s in selected:
            if s.kind != 'audio':
                issues.append(Issue('NOT_AUDIO', '此操作仅接受音频轨道，不能把其他轨道自动跳过。', s.index))
    return selected, tuple(i for i in known if i not in wanted)


def _check_muxer(fmt: str, caps: Capabilities, issues: list[Issue], index: int | None = None) -> None:
    muxer = _MUXERS[fmt]
    if muxer not in caps.muxers:
        issues.append(Issue('MISSING_MUXER', f'当前 FFmpeg 缺少 {fmt} 所需的 {muxer} 封装器。', index))


def _copy(s: Stream, fmt: str, issues: list[Issue]) -> TrackAction:
    is_cover = s.kind == 'video' and s.attached_pic
    category = 'cover' if is_cover else s.kind
    # 'cover' is an internal matrix key, never a valid ffprobe codec_type on its own.
    if s.kind == 'cover' or s.codec not in _COPY[fmt].get(category, ()):
        if s.kind == 'audio' and fmt in ('mp3', 'flac') and s.codec not in ('', 'unknown', 'none'):
            # Not merely untested: a native MP3/FLAC file cannot contain this other audio codec.
            alternative = _RECOMMENDED_AUDIO.get(s.codec)
            hint = f'要保留原轨可提取为 {alternative.upper()}。' if alternative else ''
            issues.append(Issue('TRANSCODE_REQUIRED', f'源轨为 {s.codec.upper()}，输出 {fmt.upper()} 需要重新编码。{hint}若仍需该格式，请明确选择转码。', s.index))
        else:
            label = '封面图' if is_cover else s.kind
            issues.append(Issue('COPY_UNVERIFIED', f'未验证 {label}/{s.codec} 可原样写入 {fmt}；请更换容器或明确更改选择。', s.index))
    return TrackAction(s.index, s.kind, s.codec, s.codec)


def _encode(s: Stream, preset: tuple[str, str], caps: Capabilities, issues: list[Issue],
            *, audio: Request | None = None) -> TrackAction:
    codec, encoder = preset
    if s.codec in ('', 'unknown', 'none'):
        issues.append(Issue('UNKNOWN_CODEC', '无法识别输入编码，不能假定可解码。', s.index))
    if encoder not in caps.encoders:
        issues.append(Issue('MISSING_ENCODER', f'当前 FFmpeg 缺少所选预设需要的编码器 {encoder}。', s.index))
    if audio is not None:
        return TrackAction(s.index, s.kind, s.codec, codec, encoder,
                           audio_sample_rate=audio.audio_sample_rate, audio_bitrate_kbps=audio.audio_bitrate_kbps,
                           audio_channels=audio.audio_channels)
    return TrackAction(s.index, s.kind, s.codec, codec, encoder)


def make_plan(media: MediaInfo, request: Request, caps: Capabilities) -> Plan:
    """Preview a whole request without I/O. One blocking issue suppresses ALL outputs.

    ``None`` selects all (all audio for audio-only operations); an explicit tuple
    selects only those absolute indices. Even explicit selections retain source order.
    ``auto`` is meaningful only for extraction. There is no implicit encode mode.
    """
    mode = request.mode
    target = request.target.strip().lower() if isinstance(request.target, str) else ''
    issues: list[Issue] = []
    outputs: list[OutputSpec] = []
    audio_job = mode == 'extract' or (mode == 'transcode' and target in _AUDIO_ENCODERS)
    anim_job = mode == 'transcode' and target in _ANIM_ENCODERS
    tracks, excluded = _select(media, request, audio_job, issues)
    issues.extend(audio_issues(request, target, tracks))
    video_errors = video_issues(request, target)
    issues.extend(video_errors)
    if anim_job and request.indices is None:
        main_videos = [s for s in tracks if s.kind == 'video' and not s.attached_pic]
        kept = main_videos[:1]
        kept_ids = {s.index for s in kept}
        excluded = tuple(s.index for s in media.streams if s.index not in kept_ids)
        tracks = kept
    if type(request.encode_audio) is not bool or (request.encode_audio and mode != 'transcode'):
        issues.append(Issue('INVALID_OPTION', 'encode_audio 必须为布尔值，只有转码模式允许启用它。'))
    video_codec = VIDEO_DEFAULT_CODEC.get(target)
    acceleration = request.video_acceleration
    if request.video_codec is not None:
        if mode != 'transcode' or video_codec is None:
            issues.append(VIDEO_CODEC_MODE_ISSUE)
        elif not isinstance(request.video_codec, str) or request.video_codec not in VIDEO_ENCODERS:
            issues.append(Issue('INVALID_VIDEO_CODEC', '视频编码必须是 h264、hevc、av1 或 vp9。'))
            video_codec = None
        elif request.video_codec not in VIDEO_CODEC_OPTIONS[target]:
            issues.append(Issue('VIDEO_CODEC_INCOMPATIBLE', f'{target.upper()} 不支持所选视频编码 {request.video_codec.upper()}；请选择兼容的编码或封装。'))
            video_codec = None
        else:
            video_codec = request.video_codec
    if acceleration is not None:
        if mode != 'transcode' or target not in _VIDEO_FORMATS:
            issues.append(Issue('INVALID_OPTION', '硬件加速选项仅用于视频转码。'))
        elif acceleration not in ('auto', 'cpu', *HARDWARE_ENCODERS):
            issues.append(Issue('INVALID_OPTION', '请选择自动、CPU、NVIDIA NVENC、Intel QSV 或 AMD AMF。'))
            video_codec = None

    if mode not in ('remux', 'extract', 'transcode'):
        issues.append(Issue('INVALID_MODE', '操作必须是 remux、extract 或 transcode。'))
    elif anim_job:
        _check_muxer(target, caps, issues)
        if not tracks:
            issues.append(Issue('NO_VIDEO', '视频转动图需要至少一条非封面的视频轨。'))
        for s in tracks:
            if s.kind != 'video' or s.attached_pic:
                issues.append(Issue('NOT_VIDEO', '动图输出仅接受非封面的视频轨道。', s.index))
        if not issues:
            for s in tracks:
                action = _encode(s, _ANIM_ENCODERS[target], caps, issues)
                outputs.append(OutputSpec(target, _MUXERS[target], (action,), False))
    elif audio_job:
        allowed = (target == 'auto' or (target in _COPY and target not in _VIDEO_FORMATS)) if mode == 'extract' else target in _AUDIO_ENCODERS
        if not allowed:
            issues.append(Issue('INVALID_TARGET', f'{target!r} 不是此音频操作的目标格式。'))
        else:
            for s in tracks:
                if s.kind != 'audio':  # _select already recorded the issue; do not silently publish other outputs.
                    continue
                fmt = _RECOMMENDED_AUDIO.get(s.codec) if target == 'auto' else target
                if fmt is None:
                    issues.append(Issue('NO_EXTRACTION_FORMAT', f'没有为 {s.codec} 确认默认原样提取容器，请显式指定兼容格式或另选转码。', s.index))
                    continue
                _check_muxer(fmt, caps, issues, s.index)
                action = (_copy(s, fmt, issues) if mode == 'extract'
                          else _encode(s, _AUDIO_ENCODERS[fmt], caps, issues, audio=request))
                outputs.append(OutputSpec(fmt, _MUXERS[fmt], (action,), False, f'.a{s.index}'))
    elif target not in _VIDEO_FORMATS:
        issues.append(Issue('INVALID_TARGET', '换封装或视频转码须指定 mp4、mkv、mov 或 webm；音频转码须指定 mp3、m4a、flac 或 wav。'))
    else:
        _check_muxer(target, caps, issues)
        if (request.video_segments is not None and not video_errors and target != 'mp4'
                and 'mp4' not in caps.muxers):
            issues.append(Issue('MISSING_MUXER', '分段并行需要 MP4 临时封装，当前 FFmpeg 缺少 mp4 封装器。'))
        if mode == 'transcode' and not any(s.kind == 'video' and not s.attached_pic for s in tracks):
            issues.append(Issue('NO_VIDEO', '视频转码需要至少一条非封面的视频轨。'))
        elif tracks and not any(s.kind in ('audio', 'subtitle') or (s.kind == 'video' and not s.attached_pic) for s in tracks):
            issues.append(Issue('NO_PAYLOAD', '不能只输出封面、附件或数据轨道。'))
        actions = []
        for s in tracks:
            if mode == 'transcode' and s.kind == 'video' and not s.attached_pic:
                if video_codec is None or video_errors:  # invalid explicit choices were recorded above
                    continue
                encoder = resolve_video_encoder(video_codec, acceleration, caps,
                                                width=request.video_width or s.width,
                                                height=request.video_height or s.height)
                if encoder is None:
                    if isinstance(acceleration, str) and acceleration in HARDWARE_ENCODERS:
                        reason = f'{acceleration.upper()} 未通过 {video_codec.upper()} 硬件编码检测，请切换编码器或检查驱动。'
                    else:
                        reason = f'当前无可用的 {video_codec.upper()} 编码器，请检查 FFmpeg 的 {VIDEO_ENCODERS[video_codec]} 支持。'
                    issues.append(Issue('MISSING_ENCODER', reason, s.index))
                    continue
                action = _encode(s, (video_codec, encoder), caps, issues)
            elif mode == 'transcode' and s.kind == 'audio' and request.encode_audio is True:
                action = _encode(s, _VIDEO_AUDIO_ENCODERS[target], caps, issues, audio=request)
            else:
                action = _copy(s, target, issues)
            actions.append(action)
        spec = OutputSpec(target, _MUXERS[target], tuple(actions), True,
                          cpu_whole_only=mode == 'transcode' and 'mp4' not in caps.muxers)
        if mode == 'transcode' and not issues:
            spec = configure_video(media, request, spec, issues)
        outputs.append(spec)

    return Plan(media, request, () if issues else tuple(outputs), tuple(dict.fromkeys(issues)), excluded)
