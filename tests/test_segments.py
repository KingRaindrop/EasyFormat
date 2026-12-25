"""Single-file CPU segmentation: timelines, process overlap, output, and cancellation."""
from __future__ import annotations

import io
import subprocess
import tempfile
import threading
import unittest
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch

from format_core import CoreError, Request, build_argv, capabilities, discover_tools, make_plan, probe, run_plan
from format_core import segments
from format_core.model import MediaInfo, OutputSpec, Stream, Tools, TrackAction
from format_core.winload import Load


class SegmentRules(unittest.TestCase):
    def test_timeline_requires_each_frame_once_and_keyframes_at_joins(self):
        def count(frames, cuts=()):
            lines = (f"pts_time={i/25:.6f}|flags={'K__' if i == 0 else '___'}\n".encode() for i in frames)
            return segments._count_packets(lines, 0, 25, None, frozenset(cuts))

        self.assertEqual(count([0, 3, 1, 2], [0]), 4)  # coded packet order, B-frames
        for frames in ([0, 1, 1], [0, 2], [0, 1.5], [0, -1], []):
            with self.assertRaises(CoreError):
                count(frames)
        with self.assertRaises(CoreError) as err:
            count([0, 1, 2], [0, 2])
        self.assertEqual(err.exception.code, "VERIFY_FAILED")

    def test_scan_streams_packets_and_preserves_process_error_status(self):
        with patch.object(segments.subprocess, "Popen") as spawn:
            proc = spawn.return_value.__enter__.return_value
            proc.stdout = io.BytesIO(b"pts_time=0|flags=K__\r\npts_time=0.04|flags=___\r\n")
            proc.poll.return_value = proc.returncode = 0
            count = segments._scan(Tools(), self.media, self.media.streams[0], Fraction(25),
                                   Path("unused"), None, frozenset({0}))
            self.assertEqual(count, 2)
            self.assertEqual(spawn.call_args.kwargs["stdout"], subprocess.PIPE)
            proc.stdout = io.BytesIO(b"pts_time=broken|flags=___\n")
            proc.poll.return_value = proc.returncode = 0xC0000005
            with self.assertRaises(CoreError) as failure:
                segments._scan(Tools(), self.media, self.media.streams[0], Fraction(25), Path("unused"), None)
            self.assertEqual(failure.exception.code, "PROBE_FAILED")
            self.assertEqual(failure.exception.returncode, 0xC0000005)

    def test_scan_cancels_a_blocked_packet_reader(self):
        cancel = threading.Event()
        released = threading.Event()

        def blocked():
            cancel.set()
            released.wait(3)
            yield b"pts_time=0|flags=K__\n"

        with patch.object(segments.subprocess, "Popen") as spawn:
            proc = spawn.return_value.__enter__.return_value
            proc.stdout = blocked()
            proc.poll.return_value = None
            proc.wait.side_effect = lambda timeout: cancel.wait(timeout)
            proc.kill.side_effect = released.set
            with self.assertRaises(CoreError) as failure:
                segments._scan(Tools(), self.media, self.media.streams[0], Fraction(25), Path("unused"), cancel)
            self.assertEqual(failure.exception.code, "CANCELLED")
            proc.kill.assert_called_once()

    def setUp(self):
        self.media = MediaInfo(Path("source.mp4"), ("mp4",), (Stream(2, "video", "h264", avg_frame_rate=25),),
                               duration=4)
        self.track = TrackAction(2, "video", "h264", "h264", "libx264", video_threads=8, video_segments=3)
        self.spec = OutputSpec("mp4", "mp4", (self.track,), False)

    def layout(self):
        with patch.object(segments, "_scan", return_value=100):
            return segments.prepare(Tools(), self.media, self.spec, Path("."), None)

    def test_split_covers_exact_frame_range_and_conserves_threads(self):
        layout = self.layout()
        self.assertEqual([(p.first, p.end, p.threads) for p in layout.parts], [(0, 33, 3), (33, 66, 3), (66, 100, 2)])
        with self.assertRaises(CoreError):
            build_argv(Tools(), self.media, self.spec, Path("out.mp4"))
        args = segments._part_args(["ffmpeg"], self.media, self.track, layout, layout.parts[1], Path("."))
        self.assertLess(args.index("-ss"), args.index("-i"))
        self.assertGreater(args.index("-threads:0"), args.index("-i"))
        self.assertEqual(args[args.index("-threads:0") + 1], "3")
        self.assertEqual(args[args.index("-frames:0") + 1], "33")

    def test_index_only_seek_and_serial_decoder_limit_keep_encoder_settings(self):
        media = replace(self.media, streams=(replace(self.media.streams[0], width=3840, height=2160),))
        layout = replace(self.layout(), serial=True, indexed=True)
        track = replace(self.track, video_segments=None, video_threads=14)
        with (patch.object(segments.os, "process_cpu_count", return_value=14, create=True),
              patch.object(segments, "_memory_pressure", return_value=False)):
            args = segments._part_args(["ffmpeg"], media, track, layout, layout.parts[1], Path("."))
        self.assertEqual(args[args.index("-threads:2")+1], "3")
        self.assertEqual(args[args.index("-x264-params:0") + 1], "sync-lookahead=8")
        self.assertEqual(args[args.index("-crf:0") + 1], "23")
        self.assertEqual(args[args.index("-preset:0") + 1], "medium")
        cbr = replace(track, video_rate_mode="cbr", video_bitrate_kbps=20000)
        fixed = segments._part_args(["ffmpeg"], media, cbr, layout, layout.parts[1], Path("."))
        self.assertEqual(fixed.count("-x264-params:0"), 1)
        self.assertEqual(fixed[fixed.index("-x264-params:0") + 1], "filler=1")
        self.assertNotIn("-crf:0", fixed)
        self.assertLess(args.index("-threads:2"), args.index("-i"))
        self.assertEqual(args[args.index("-threads:0")+1], "14")
        self.assertGreater(args.index("-threads:0"), args.index("-i"))
        self.assertAlmostEqual(float(args[args.index("-ss")+1]), 33 / 25)
        self.assertLess(args.index("-noaccurate_seek"), args.index("-i"))
        fallback = segments._part_args(["ffmpeg"], media, track, replace(layout, indexed=False),
                                       layout.parts[1], Path("."))
        self.assertNotIn("-noaccurate_seek", fallback)
        self.assertAlmostEqual(float(fallback[fallback.index("-ss")+1]), 31 / 25)

    def test_memory_pressure_is_checked_between_parts_with_safe_fallback(self):
        media = replace(self.media, streams=(replace(self.media.streams[0], width=3840, height=2160),))
        track = replace(self.track, video_segments=None, video_threads=14)
        layout = replace(self.layout(), serial=True, indexed=True)
        gib = 1024**3
        loads = [Load(memory=79, free_bytes=4*gib), Load(memory=80, free_bytes=8*gib),
                 Load(memory=50, free_bytes=4*gib - 1), Load()]
        with patch.object(segments.LoadMeter, "sample", side_effect=loads):
            for number, length in enumerate((8, 5, 5, 8)):
                part = layout.parts[number % len(layout.parts)]
                args = segments._part_args(["ffmpeg"], media, track, layout, part, Path("."))
                self.assertIn(f"sync-lookahead={length}", args)

    @patch.object(segments, "_memory_pressure", return_value=True)
    def test_fixed_handoff_queue_is_limited_to_serial_4k_medium_crf(self, pressure):
        media = replace(self.media, streams=(replace(self.media.streams[0], width=3840, height=2160),))
        track = replace(self.track, video_segments=None, video_threads=14, video_rate_mode="quality",
                        video_preset="balanced", video_quality=18)
        layout = replace(self.layout(), serial=True, indexed=True)

        def command(t=track, source=media):
            return segments._part_args(["ffmpeg"], source, t, layout, layout.parts[0], Path("."))

        for n in (12, 14, 16):
            args = command(replace(track, video_threads=n))
            self.assertIn("sync-lookahead=5", args)
            self.assertEqual(args[args.index("-threads:0") + 1], str(n))
            self.assertEqual(args[args.index("-crf:0") + 1], "18")
            self.assertEqual(args[args.index("-preset:0") + 1], "medium")
        self.assertEqual(pressure.call_count, 3)
        self.assertIn("sync-lookahead=8", command(replace(track, video_cpu_auto=True)))
        self.assertIn("sync-lookahead=8", command(replace(track, video_threads=17)))
        self.assertIn("sync-lookahead=8", command(replace(track, video_preset="quality")))
        self.assertNotIn("-x264-params:0", command(replace(track, video_threads=11)))
        self.assertNotIn("-x264-params:0", command(replace(track, video_width=1920, video_height=1080)))
        small = replace(media, streams=(replace(media.streams[0], width=1920, height=1080),))
        self.assertNotIn("-x264-params:0", command(source=small))
        self.assertEqual(pressure.call_count, 3)

    def test_live_4k_queue_uses_current_worker_budget(self):
        media = replace(self.media, streams=(replace(self.media.streams[0], width=3840, height=2160),))
        track = replace(self.track, video_cpu_auto=True, video_threads=21, video_segments=None)
        layout = replace(self.layout(), indexed=True)
        for threads in (21, 10, 1, 14):
            part = replace(layout.parts[0], threads=threads)
            args = segments._part_args(["ffmpeg"], media, track, layout, part, Path("."))
            self.assertEqual(args[args.index("-threads:0") + 1], str(threads))
            self.assertEqual("sync-lookahead=8" in args, threads >= 12)

    def test_nvdec_trim_uses_one_feeder_without_changing_the_encoder(self):
        gpu = segments.GpuPipeline("nvenc", self.media.streams[0])
        layout = replace(self.layout(), serial=True, indexed=True, gpu=gpu)
        track = replace(self.track, encoder="h264_nvenc", video_segments=None, video_threads=None)
        args = segments._part_args(["ffmpeg"], self.media, track, layout, layout.parts[1], Path("."))
        self.assertEqual(args[args.index("-threads:2") + 1], "1")
        self.assertEqual(args[args.index("-filter_threads") + 1], "1")
        self.assertEqual(args[args.index("-hwaccel_output_format:2") + 1], "cuda")
        self.assertEqual(args[args.index("-c:0") + 1], "h264_nvenc")
        self.assertNotIn("-x264-params:0", args)

    def test_dispatch_next_serial_part_before_hashing_previous_part(self):
        with tempfile.TemporaryDirectory() as folder:
            layout = replace(self.layout(), serial=True)
            launched = [threading.Event() for _ in layout.parts]
            saved = []

            def run(args, stop, progress):
                path = Path(args[-1])
                part = layout.parts[int(path.stem.split("-")[-1])]
                launched[part.number].set()
                path.write_bytes(b"complete")
                progress(dict(frame=str(part.end - part.first)))

            from format_core.checkpoints import Checkpoints
            store = Checkpoints()

            def save(first, end, path):
                self.assertEqual(path.read_bytes(), b"complete")
                if len(saved) + 1 < len(launched):
                    self.assertTrue(launched[len(saved)+1].wait(3))
                saved.append((first, end))

            with patch.object(store, "save", side_effect=save):
                segments.encode_parts(["ffmpeg"], self.media, self.spec, layout, Path(folder),
                                      None, run, lambda _: None, checkpoints=store)
            self.assertEqual(saved, [(p.first, p.end) for p in layout.parts])

    def test_worker_error_or_cancellation_stops_and_joins_siblings(self):
        for abort in (True, False):
            with self.subTest(cancel=abort), tempfile.TemporaryDirectory() as folder:
                cancel = threading.Event()
                ready = threading.Barrier(3, timeout=4)
                exits = []
                def run(argv, stop, notify):
                    ready.wait()
                    if argv[-1].endswith("part-0.mp4"):
                        if abort:
                            cancel.set()
                        else:
                            raise CoreError("FFMPEG_FAILED", "failed part")
                    if stop.wait(timeout=4):
                        exits.append(argv[-1])
                        raise CoreError("CANCELLED", "stopped")

                with self.assertRaises(CoreError) as err:
                    segments.encode_parts(["ffmpeg"], self.media, self.spec, self.layout(), Path(folder),
                                          cancel, run, lambda _: None)
                self.assertEqual(err.exception.code, "CANCELLED" if abort else "FFMPEG_FAILED")
                self.assertEqual(len(exits), 3 if abort else 2)
                self.assertFalse(any(Path(folder).iterdir()))


class RealSegments(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.tools = discover_tools()
            cls.caps = capabilities(cls.tools, probe_hardware=False)
        except CoreError as exc:
            raise unittest.SkipTest(str(exc)) from exc
        if not {"aac", "libx264"} <= cls.caps.encoders:
            raise unittest.SkipTest("requires AAC and x264")

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="easyformat-segments-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.src = self.root / "分段 '片源'.mp4"
        self.out = self.root / "输出"
        self.req = Request("transcode", "mp4", video_acceleration="cpu", video_codec="h264",
                           video_rate_mode="quality", video_quality=16, video_threads=8, video_segments=3)

    def ff(self, *args):
        return subprocess.run([self.tools.ffmpeg, "-nostdin", "-v", "error", "-xerror", *map(str, args)],
                              capture_output=True, check=True, timeout=30).stdout

    def plan(self, req):
        plan = make_plan(probe(self.src, self.tools), req, self.caps)
        self.assertTrue(plan.ready, plan.issues)
        return plan

    def test_index_and_packet_paths_produce_identical_media_at_gop_and_b_frame_cuts(self):
        self.ff("-f", "lavfi", "-i", "testsrc2=s=192x108:r=30:d=4", "-f", "lavfi", "-i",
                "sine=r=48000:d=4", "-c:v", "libx264", "-g", 60, "-bf", 3, "-sc_threshold", 0,
                "-c:a", "aac", self.src)
        plan = self.plan(replace(self.req, video_segments=4))
        with patch.object(segments, "_scan", side_effect=AssertionError("unexpected packet scan")):
            fast, = run_plan(plan, self.tools, self.out)
        with patch.object(segments, "scan_index", return_value=None), \
                patch.object(segments, "_scan", wraps=segments._scan) as slow:
            verified, = run_plan(plan, self.tools, self.out)
        self.assertEqual(slow.call_count, 2)
        self.assertEqual(fast.read_bytes(), verified.read_bytes())
        self.assertEqual(probe(fast, self.tools).streams[0].nb_frames, 120)

    def test_closed_and_open_gop_fractional_cuts_match_packet_path(self):
        for opened in (0, 1):
            with self.subTest(open_gop=opened):
                self.src = self.root / f"gop-{opened}.mp4"
                self.ff("-f", "lavfi", "-i", "testsrc2=s=192x108:r=30000/1001",
                        "-frames:v", 120, "-c:v", "libx264", "-g", 30, "-bf", 3,
                        "-x264-params", f"open-gop={opened}:scenecut=0:b-adapt=0", self.src)
                plan = self.plan(replace(self.req, video_segments=4))
                with patch.object(segments, "_scan", wraps=segments._scan) as scanner:
                    fast, = run_plan(plan, self.tools, self.out)
                if opened:
                    self.assertTrue(any(call.args[1].source == self.src for call in scanner.call_args_list))
                else:
                    self.assertFalse(any(call.args[1].source == self.src for call in scanner.call_args_list))
                with patch.object(segments, "scan_index", return_value=None):
                    slow, = run_plan(plan, self.tools, self.out)
                self.assertEqual(fast.read_bytes(), slow.read_bytes())

    def test_fractional_fps_preserves_frame_content_delayed_start_and_audio(self):
        # Each decoded frame has a distinct luminance. A missing/duplicated frame
        # at a join cannot hide behind a plausible final frame count.
        self.ff("-itsoffset", "0.4", "-f", "lavfi", "-i",
                "nullsrc=s=160x112:r=30000/1001:d=3.38,geq=lum='mod(N*37,197)+26':cb=128:cr=128",
                "-f", "lavfi", "-i", "sine=duration=4:sample_rate=48000", "-map", "1:a", "-map", "0:v",
                "-c:v", "libx264", "-g", 31, "-sc_threshold", 0, "-crf", 12, "-c:a", "aac", self.src)
        events = []
        result, = run_plan(self.plan(replace(self.req, video_segments=4)), self.tools, self.out,
                           on_event=events.append)
        def levels(path):
            return self.ff("-i", path, "-map", "0:v:0", "-vf", "scale=2:2:flags=area", "-fps_mode", "passthrough",
                           "-pix_fmt", "yuv420p", "-f", "rawvideo", "pipe:1")[::6]
        original, encoded = levels(self.src), levels(result)
        self.assertEqual(len(original), len(encoded))
        self.assertGreater(len(original), 100)
        self.assertLessEqual(max(abs(x-y) for x, y in zip(original, encoded)), 4)
        copy = ("-map", "0:a:0", "-c:a", "copy", "-f", "adts", "pipe:1")
        self.assertEqual(self.ff("-i", self.src, *copy), self.ff("-i", result, *copy))
        src, dst = (probe(path, self.tools).streams for path in (self.src, result))
        self.assertEqual([s.codec for s in dst], ["aac", "h264"])
        self.assertAlmostEqual(src[1].start_time, dst[1].start_time, delta=0.002)
        fractions = [e.fraction for e in events if e.fraction is not None]
        self.assertEqual(fractions, sorted(fractions))
        self.assertEqual(fractions[-1], 1)
        self.assertTrue(any("4/4" in (e.message or "") for e in events))
        self.assertEqual(list(self.out.iterdir()), [result])

    def test_vfr_does_not_publish(self):
        self.ff("-f", "lavfi", "-i", "testsrc2=s=192x128:r=24:d=2", "-vf", "select='not(eq(n,10))'",
                "-fps_mode", "vfr", "-c:v", "libx264", self.src)
        with self.assertRaises(CoreError) as err:
            run_plan(self.plan(self.req), self.tools, self.out)
        self.assertEqual(err.exception.code, "SEGMENT_UNSUPPORTED")
        self.assertFalse(any(self.out.iterdir()))

    def test_cancelled_during_encode_cleans_up(self):
        self.ff("-f", "lavfi", "-i", "testsrc2=s=320x240:r=25:d=3", "-c:v", "libx264", self.src)
        cancel = threading.Event()
        def listen(event):
            if (event.message or "").startswith("分段编码"):
                cancel.set()
        with self.assertRaises(CoreError) as err:
            run_plan(self.plan(self.req), self.tools, self.out, on_event=listen, cancel=cancel)
        self.assertEqual(err.exception.code, "CANCELLED")
        self.assertFalse(any(self.out.iterdir()))

    def test_whole_file_size_limit_and_resize(self):
        self.ff("-f", "lavfi", "-i", "testsrc2=s=320x240:r=25:d=3", "-c:v", "libx264", self.src)
        req = replace(self.req, video_rate_mode="size", video_quality=None, video_target_bytes=130000,
                      video_width=256, video_height=144)
        result, = run_plan(self.plan(req), self.tools, self.out)
        self.assertLessEqual(result.stat().st_size, req.video_target_bytes)
        video, = probe(result, self.tools).streams
        self.assertEqual((video.nb_frames, video.width, video.height), (75, 256, 144))
        self.assertEqual(list(self.out.iterdir()), [result])
