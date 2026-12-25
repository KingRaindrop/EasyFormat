"""Bounded, index-only AAC extraction for the flat H.264 MP4 append path.

A rejected stream goes back to FFmpeg. Never manufacture sample durations,
discard unknown metadata or copy an external data reference.
"""
from __future__ import annotations

import heapq
import os
import stat
import struct
from dataclasses import dataclass
from fractions import Fraction

from .model import MediaInfo, SourceStamp, Stream
from .mp4_timeline import (_MAX_MOOV, _MAX_SAMPLES, _boxes, _chunks, _movie,
                           _require, _table, _timeline, _track)

_MAX_CHUNKS = 262_144
_MAX_CHUNK = 1024 * 1024
_MATRIX = struct.pack(">9I", 65536, 0, 0, 0, 65536, 0, 0, 0, 1 << 30)
_RATES = (96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000, 7350)


@dataclass(frozen=True, slots=True)
class SourceInfo:
    ftyp: bytes
    mvhd: bytes
    video_trak: bytes
    audio_trak: bytes
    udta: bytes
    chunks: tuple[tuple[int, int, float], ...]


def _box(name, body):
    return struct.pack(">I4s", len(body) + 8, name) + bytes(body)


def _metadata(movie):
    if b"udta" not in movie:
        return b""
    # Only standard iTunes-style UTF-8 strings, no chapters, artwork,
    # externally referenced data or location-dependent vendor extensions.
    data = movie[b"udta"]
    _require(0 < len(data) <= 65536)
    meta = _boxes(data, b"meta")[b"meta"]
    _require(meta[:4] == bytes(4))
    fields = _boxes(meta[4:], b"hdlr ilst")
    _require(fields[b"hdlr"][8:12] == b"mdir")
    for item in _boxes(fields[b"ilst"], b"\xa9too \xa9nam \xa9ART \xa9alb \xa9day \xa9cmt \xa9gen \xa9cpy").values():
        value = _boxes(item, b"data")[b"data"]
        _require(value[:8] == struct.pack(">II", 1, 0))
        bytes(value[8:]).decode("utf-8")
    return _box(b"udta", data)


def _descriptor(data, tag):
    """One MPEG-4 descriptor, including the padded length form written by FFmpeg."""
    _require(data[0] == tag)
    size = 0
    for n in range(1, 5):
        size = (size << 7) | (data[n] & 127)
        if not data[n] & 128:
            end = n + 1 + size
            _require(end <= len(data))
            return data[n + 1:end], data[end:]
    raise ValueError("Malformed AAC descriptor")


def _aac_config(sd, audio):
    # mp4a version 0, MPEG-4 AAC-LC, standard mono/stereo channel layouts.
    _require(sd[24:32] == bytes(8))
    channels, bits, flags, rate = struct.unpack_from(">HHII", sd, 32)
    _require(channels in (audio.channels, 2) and bits == 16 and not flags)
    _require(rate == audio.sample_rate << 16)
    esds = _boxes(sd[44:], b"esds btrt")[b"esds"]
    _require(esds[:4] == bytes(4))
    es, tail = _descriptor(esds[4:], 3)
    _require(not tail and es[:3] == b"\0\2\0")
    config, tail = _descriptor(es[3:], 4)
    _require(config[:2] == b"\x40\x15")
    sl, rest = _descriptor(tail, 6)
    _require(not rest and sl == b"\x02")
    asc, rest = _descriptor(config[13:], 5)
    _require(not rest and len(asc) in (2, 5) and asc[2:] in (b"", b"\x56\xe5\0"))  # No SBR extension.
    value, = struct.unpack_from(">H", asc)
    _require(value >> 11 == 2 and _RATES[(value >> 7) & 15] == audio.sample_rate)
    _require((value & 127) == audio.channels << 3)  # 1024-sample frames, no extensions.


def _audio_timing(track, mdhd, tables, audio, movie_scale):
    _require(len(mdhd) == 24 and mdhd[:4] == bytes(4))
    scale, duration = struct.unpack_from(">II", mdhd, 12)
    length, = struct.unpack_from(">I", track[b"tkhd"], 20)
    _require(scale == audio.sample_rate and 0 < scale < 65536 and length and audio.channels in (1, 2))
    _require(audio.start_time == 0 and audio.profile in (None, "LC"))
    _aac_config(tables[b"stsd"], audio)
    delay = 0
    if b"edts" in track:
        edit = _boxes(track[b"edts"], b"elst")[b"elst"]
        flags, entries, span, delay, speed = struct.unpack(">IIIiI", edit)
        _require(not flags and entries == 1 and length == span and speed == 65536 and delay in (0, 1024))
    # Only the last AAC access unit may have a shortened duration. This
    # makes the first sample of every chunk exactly index * 1024 ticks.
    samples = ticks = 0
    for count, delta in _table(tables[b"stts"], ">II"):
        samples += count
        ticks += count * delta
        _require(count and (delta == 1024 or (count == 1 and samples == audio.nb_frames and 0 < delta < 1024)))
    _require(samples == audio.nb_frames and ticks == duration and delay < ticks)
    _require(length == ((ticks - delay) * movie_scale + scale - 1) // scale)
    if b"sgpd" in tables or b"sbgp" in tables:
        _require(tables[b"sgpd"] == struct.pack(">I4sIIh", 1 << 24, b"roll", 2, 1, -1))
        _require(tables[b"sbgp"] == struct.pack(">I4sIII", 0, b"roll", 1, samples, 1))
    return delay


def _timed_chunks(tables, stream, delay):
    offsets = tables[b"co64"] if b"co64" in tables else tables[b"stco"]
    _require(0 < struct.unpack_from(">I", offsets, 4)[0] <= _MAX_CHUNKS)
    runs = _table(tables[b"stsc"], ">III")
    change = next(runs)
    sample = 0
    for n, (first, end) in enumerate(_chunks(tables, stream, None), 1):
        if change and change[0] == n:
            _, per_chunk, _ = change
            change = next(runs, None)
        _require(0 < end - first <= _MAX_CHUNK)
        yield first, end - first, (sample * 1024 - delay) / stream.sample_rate
        sample += per_chunk


def read_source(media: MediaInfo) -> SourceInfo:
    """Read source metadata, keeping the negative timestamp of any AAC priming."""
    try:
        video, audio = media.streams
        _require("mp4" in media.format_names and media.source.suffix.lower() == ".mp4" and not media.chapters)
        _require((video.index, video.kind, video.codec) == (0, "video", "h264"))
        _require((audio.index, audio.kind, audio.codec) == (1, "audio", "aac"))
        _require(not video.display_transform and not video.attached_pic and media.start_time in (None, 0))
        _require(all(s.nb_frames and 0 < s.nb_frames <= _MAX_SAMPLES for s in media.streams))
        _require(video.avg_frame_rate and 1 <= video.avg_frame_rate <= 240)
        _require(not str(media.source).startswith(("//", "\\\\")))
        with media.source.open("rb", buffering=0) as file:
            info = os.fstat(file.fileno())
            _require(stat.S_ISREG(info.st_mode) and media.stamp == SourceStamp(info.st_size, info.st_mtime_ns))
            data, (pos, end) = _movie(file, info.st_size, None)
            file.seek(0)
            length, = struct.unpack(">I", file.read(4))
            _require(16 <= length <= 256 and length % 4 == 0)
            file.seek(0)
            ftyp = file.read(length)
            _require(len(ftyp) == length and ftyp[4:8] == b"ftyp")
            _require(all(ftyp[i:i + 4] in (b"isom", b"iso2", b"avc1", b"mp41", b"mp42")
                         for i in range(16, length, 4)))

        tracks = []
        movie = _boxes(data, b"mvhd udta", tracks)
        mvhd = movie[b"mvhd"]
        raw_video, raw_audio = tracks
        vt, vm, video_tables = _track(raw_video, video)
        at, am, audio_tables = _track(raw_audio, audio)
        scale, duration = struct.unpack_from(">II", mvhd, 12)
        _require(mvhd[36:72] == _MATRIX and mvhd[96:] == struct.pack(">I", 3))
        _require(len(at[b"tkhd"]) == 84 and at[b"tkhd"][:4] == struct.pack(">I", 3))
        for n, track in enumerate((vt, at), 1):
            header = track[b"tkhd"]
            _require(header[40:76] == _MATRIX and struct.unpack_from(">I", header, 12)[0] == n)
        _require(duration == max(struct.unpack_from(">I", t[b"tkhd"], 20)[0] for t in (vt, at)))
        fps = Fraction(video.avg_frame_rate).limit_denominator(1_000_000)
        _timeline(mvhd, vt, vm, video_tables, video, fps, frozenset(), None)
        delay = _audio_timing(at, am, audio_tables, audio, scale)
        chunks = tuple(_timed_chunks(audio_tables, audio, delay))
        # Recheck the file extents against the exact moov used for copying.
        audio_ranges = ((start, start + size) for start, size, _ in chunks)
        for first, last in heapq.merge(_chunks(video_tables, video, None), audio_ranges):
            _require(first == pos and last <= end)
            pos = last
        after = media.source.stat()
        _require(pos == end and os.path.samestat(info, after))
        _require(media.stamp == SourceStamp(after.st_size, after.st_mtime_ns))
        return SourceInfo(ftyp, bytes(mvhd), bytes(raw_video), bytes(raw_audio), _metadata(movie), chunks)
    except (OSError, IndexError, KeyError, OverflowError, TypeError, struct.error) as exc:
        raise ValueError("Unsupported MP4 audio source") from exc


def relocate_audio(audio_trak: bytes, offsets: list[int]) -> bytes:
    """Rebuild only the chunk offset table and its enclosing box lengths."""
    try:
        _require(0 < len(audio_trak) <= _MAX_MOOV and 0 < len(offsets) <= _MAX_CHUNKS)
        track = _boxes(memoryview(audio_trak), b"tkhd edts mdia")
        mdia = _boxes(track[b"mdia"], b"mdhd hdlr minf")
        _require(mdia[b"hdlr"][8:12] == b"soun")
        info = _boxes(mdia[b"minf"], b"smhd dinf stbl")
        tables = _boxes(info[b"stbl"], b"stsd stts stsc stsz stco co64 sgpd sbgp")
        _require((b"stco" in tables) != (b"co64" in tables))
        old = b"stco" if b"stco" in tables else b"co64"
        count, = struct.unpack_from(">I", tables[b"stsz"], 8)
        audio = Stream(1, "audio", "aac", nb_frames=count)
        previous = 0
        for offset, (first, end) in zip(offsets, _chunks(tables, audio, None), strict=True):
            _require(type(offset) is int and offset >= previous and offset > 0)
            previous = offset + end - first
            _require(previous < 1 << 64)
        wide = old == b"co64" or offsets[-1] >= 1 << 32
        tag, fmt = (b"co64", ">Q") if wide else (b"stco", ">I")
        width = struct.calcsize(fmt)
        values = bytearray(8 + len(offsets) * width)
        struct.pack_into(">II", values, 0, 0, len(offsets))
        for i, offset in enumerate(offsets):
            struct.pack_into(fmt, values, 8 + i * width, offset)
        tables_body = b"".join(_box(tag, values) if name == old else _box(name, body)
                               for name, body in tables.items())
        info[b"stbl"] = tables_body
        mdia[b"minf"] = b"".join(_box(k, v) for k, v in info.items())
        track[b"mdia"] = b"".join(_box(k, v) for k, v in mdia.items())
        return b"".join(_box(k, v) for k, v in track.items())
    except (IndexError, KeyError, OverflowError, TypeError, struct.error) as exc:
        raise ValueError("Unsupported MP4 chunk table") from exc
