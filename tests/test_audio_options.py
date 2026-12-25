"""Audio overrides must be explicit, codec-compatible and checked on publication."""
import os
import subprocess
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from format_core import CoreError, Request, capabilities, discover_tools, make_plan, probe, run_plan
from format_core.audio import audio_options
from format_core.execute import build_argv, verify_output
from format_core.model import Capabilities, MediaInfo, Stream, Tools


CAPS = Capabilities(frozenset("ipod mp3 flac wav mp4 mov webm matroska gif".split()),
                    frozenset("aac libmp3lame flac pcm_s16le libx264 libvpx-vp9 libopus gif".split()))
VIDEO = Stream(1, "video", "h264")
STEREO = Stream(4, "audio", "aac", sample_rate=48000, channels=2)
MONO = Stream(7, "audio", "flac", sample_rate=16000, channels=1)
SOURCE = MediaInfo(Path("test.mkv"), ("matroska",), (VIDEO, STEREO, MONO))


class AudioOptionsTests(unittest.TestCase):
    def blocked(self, request, code):
        plan = make_plan(SOURCE, request, CAPS)
        self.assertFalse(plan.outputs)
        self.assertIn(code, [issue.code for issue in plan.issues])
        return plan

    def test_copy_or_absent_audio_never_accepts_overrides(self):
        for mode, target in (("extract", "auto"), ("remux", "mkv"), ("transcode", "mp4"), ("transcode", "gif")):
            with self.subTest(mode=mode, target=target):
                self.blocked(Request(mode, target, audio_sample_rate=44100), "INVALID_OPTION")
        self.blocked(Request("transcode", "mp4", (1,), encode_audio=True, audio_channels=2), "NO_AUDIO")

    def test_invalid_values_are_blocked_even_for_direct_python_requests(self):
        for sample_rate in (0, 44100.0, -1, "44100", True, [48000], 192000, 44000):
            with self.subTest(sample_rate=sample_rate):
                self.blocked(Request("transcode", "mp3", audio_sample_rate=sample_rate), "INVALID_AUDIO_RATE")
        for channels in (False, 0, 3, 1.0):
            self.blocked(Request("transcode", "wav", audio_channels=channels), "INVALID_AUDIO_CHANNELS")
        for bitrate in (-1, True, 192.0, "96", 0, 321, 200000):
            self.blocked(Request("transcode", "mp3", audio_bitrate_kbps=bitrate), "INVALID_AUDIO_BITRATE")

    def test_codec_limits_and_per_track_validation(self):
        for target in ("wav", "flac"):
            rates, bitrates = audio_options(target)
            self.assertTrue({44000, 44100, 192000} <= set(rates))
            self.assertEqual(bitrates, ())
            self.blocked(Request("transcode", target, audio_bitrate_kbps=128), "INVALID_AUDIO_BITRATE")
        self.blocked(Request("transcode", "webm", encode_audio=True, audio_sample_rate=44100), "INVALID_AUDIO_RATE")
        self.blocked(Request("transcode", "m4a", audio_sample_rate=44100, audio_channels=1, audio_bitrate_kbps=320),
                     "INVALID_AUDIO_BITRATE")
        self.blocked(Request("transcode", "mp3", audio_sample_rate=8000, audio_bitrate_kbps=128),
                     "INVALID_AUDIO_BITRATE")
        plan = self.blocked(Request("transcode", "mp3", audio_bitrate_kbps=192), "INVALID_AUDIO_BITRATE")
        self.assertEqual([issue.index for issue in plan.issues], [MONO.index])
        self.assertTrue(make_plan(SOURCE, Request("transcode", "mp3", audio_sample_rate=44100,
                                                  audio_bitrate_kbps=192), CAPS).ready)

    def test_mp3_explicit_bitrate_replaces_vbr_and_defaults_stay_unchanged(self):
        legacy = make_plan(SOURCE, Request("transcode", "mp3"), CAPS)
        args = build_argv(Tools(), SOURCE, legacy.outputs[0], Path("out"))
        self.assertIn("-q:0", args)
        self.assertTrue({"-b:0", "-ac:0", "-ar:0"}.isdisjoint(args))
        request = Request("transcode", "mp3", audio_sample_rate=44100, audio_channels=2, audio_bitrate_kbps=192)
        plan = make_plan(SOURCE, request, CAPS)
        self.assertEqual(len(plan.outputs), 2)
        for spec, original in zip(plan.outputs, (STEREO, MONO)):
            args = build_argv(Tools(), SOURCE, spec, Path("out"))
            self.assertNotIn("-q:0", args)
            for option, value in (("-map", f"0:{original.index}"), ("-ar:0", "44100"),
                                  ("-ac:0", "2"), ("-b:0", "192k")):
                self.assertEqual(args.count(option), 1)
                self.assertEqual(args[args.index(option) + 1], value)

    def test_video_overrides_only_affect_encoded_audio_output_indices(self):
        request = Request("transcode", "mp4", encode_audio=True, audio_sample_rate=44100,
                          audio_channels=1, audio_bitrate_kbps=128)
        spec, = make_plan(SOURCE, request, CAPS).outputs
        self.assertIsNone(spec.tracks[0].audio_sample_rate)
        args = build_argv(Tools(), SOURCE, spec, Path("out"))
        self.assertTrue({"-ar:0", "-ac:0", "-b:0"}.isdisjoint(args))
        for i in (1, 2):
            for key, expected in (("ar", "44100"), ("ac", "1"), ("b", "128k")):
                option = f"-{key}:{i}"
                self.assertEqual(args.count(option), 1)
                self.assertEqual(args[args.index(option) + 1], expected)

    def test_verification_fails_on_mismatched_override(self):
        request = Request("transcode", "mp3", (4,), audio_sample_rate=44100, audio_channels=1, audio_bitrate_kbps=192)
        spec, = make_plan(SOURCE, request, CAPS).outputs
        stream = Stream(0, "audio", "mp3", channels=1, sample_rate=44100, bit_rate=192000)
        output = MediaInfo(Path("sample.mp3"), ("mp3",), (stream,))
        verify_output(SOURCE, spec, output)
        for change in (dict(channels=2), dict(sample_rate=48000), dict(bit_rate=128000)):
            with self.subTest(change=change), self.assertRaises(CoreError) as caught:
                verify_output(SOURCE, spec, replace(output, streams=(replace(stream, **change),)))
            self.assertEqual(caught.exception.code, "VERIFY_FAILED")


class RealAudioOptionsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = os.environ.get("FORMAT_FACTORY_FFMPEG_DIR")
        try:
            cls.tools = discover_tools(folder)
        except CoreError as exc:
            if folder or exc.code != "TOOLS_MISSING":
                raise
            raise unittest.SkipTest("需要 FFmpeg 和 ffprobe") from exc
        cls.caps = capabilities(cls.tools)

    def test_192_khz_source_converts_to_selected_rate_and_channels(self):
        needed = {"pcm_s16le", "flac", "libmp3lame", "aac"}
        if not needed <= self.caps.encoders:
            self.skipTest("缺少测试所需编码器")
        with tempfile.TemporaryDirectory() as root:
            source = Path(root) / "192kHz.wav"
            subprocess.run([self.tools.ffmpeg, "-v", "error", "-nostdin", "-n", "-f", "lavfi", "-i",
                            "sine=sample_rate=192000:frequency=330:duration=0.5", "-ac", "2", str(source)],
                           check=True, capture_output=True, timeout=20)
            media = probe(source, self.tools)
            self.assertEqual(media.streams[0].sample_rate, 192000)
            for target, rate, bitrate in (("wav", 44000, None), ("flac", 44000, None), ("flac", 44100, None),
                                          ("mp3", 44100, 192), ("m4a", 44100, 128)):
                with self.subTest(target=target, rate=rate):
                    req = Request("transcode", target, audio_sample_rate=rate, audio_channels=1, audio_bitrate_kbps=bitrate)
                    plan = make_plan(media, req, self.caps)
                    self.assertTrue(plan.ready, plan.issues)
                    output, = run_plan(plan, self.tools)
                    stream, = probe(output, self.tools).streams
                    self.assertEqual((stream.sample_rate, stream.channels), (rate, 1))
                    if target == "mp3":
                        self.assertEqual(stream.bit_rate, 192000)
