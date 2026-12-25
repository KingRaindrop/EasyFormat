"""End-to-end recovery across different process lifetimes and frame boundaries."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from format_core import CoreError, Request, capabilities, discover_tools, make_plan, probe, run_plan
from format_core import segments
from format_core.child_job import ChildJob
from format_core.model import MediaInfo, OutputSpec, Stream, TrackAction
from format_core.serialize import event_fields

REQUEST = Request("transcode", "mp4", video_codec="h264", video_acceleration="cpu",
                  video_rate_mode="quality", video_quality=20, video_threads=3)


class ResumeRules(unittest.TestCase):
    def test_serial_checkpoint_conditions(self):
        src = Stream(0, "video", "h264", avg_frame_rate=30, r_frame_rate=30)
        media = MediaInfo(Path("clip.mp4"), ("mp4",), (src,), 60)
        t = TrackAction(0, "video", "h264", "hevc", "hevc_nvenc")
        spec = OutputSpec("mp4", "mp4", (t,), False)
        self.assertEqual(segments.serial_units(media, spec), 2)
        for duration, expected in ((59.9, None), (60.5, 3), (100_000, 1024)):
            self.assertEqual(segments.serial_units(replace(media, duration=duration), spec), expected)
        for unsupported in (replace(spec, tracks=(t, t)), replace(spec, cpu_whole_only=True),
                            replace(spec, tracks=(replace(t, video_fps=24),)),
                            replace(spec, tracks=(replace(t, encoder=None),))):
            self.assertIsNone(segments.serial_units(media, unsupported))
        vfr = replace(media, streams=(replace(src, r_frame_rate=60),))
        self.assertIsNone(segments.serial_units(vfr, spec))

    def test_out_of_order_restored_ranges_do_not_leave_holes(self):
        cuts = tuple(segments.Part(i, i*12, (i+1)*12, 2) for i in range(5))
        restored = [segments.Part(i, a, b, 0) for i, (a, b) in enumerate(((0, 5), (10, 29), (36, 60)))]
        pending = segments._missing(cuts, restored)
        self.assertEqual([(p.first, p.end) for p in pending], [(5, 10), (29, 36)])
        self.assertEqual(segments._missing(cuts, list(cuts)), [])

    @unittest.skipUnless(os.name == "nt", "Windows job object")
    def test_private_child_handle_terminates_only_its_worker(self):
        child = subprocess.Popen([sys.executable, "-B", "-c", "import time;time.sleep(30)"],
                                 creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            job = ChildJob(child)
            if job.handle is None:
                self.skipTest("Nested process jobs unavailable")
            job.close()
            self.assertIsNotNone(child.wait(timeout=4))
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()


class ResumeConversion(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.tools = discover_tools()
            cls.caps = capabilities(cls.tools, probe_hardware=False)
        except CoreError as exc:
            raise unittest.SkipTest(str(exc)) from exc
        if not {"libx264", "aac"} <= cls.caps.encoders:
            raise unittest.SkipTest("Requires libx264 and AAC")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name).resolve()
        self.src = self.folder / "分段 source.mp4"
        self.out = self.folder / "成品"
        self.cache = self.out / ".easyformat-resume"
        self.ff("-f", "lavfi", "-i", "testsrc2=s=160x96:r=4:d=75",
                "-f", "lavfi", "-i", "sine=sample_rate=16000:d=75",
                "-map", "1:a", "-map", "0:v", "-c:v", "libx264", "-g", "28", "-c:a", "aac", self.src)
        self.media = probe(self.src, self.tools)
        self.plan = make_plan(self.media, REQUEST, self.caps)
        self.assertTrue(self.plan.ready, self.plan.issues)

    def ff(self, *args):
        return subprocess.check_output([self.tools.ffmpeg, "-nostdin", "-v", "error", "-xerror",
                                        *map(str, args)], timeout=35)

    def stop_after(self, parts):
        cancel = threading.Event()
        seen = []

        def listen(event):
            seen.append(event)
            if (event.resume or {}).get("saved", 0) >= parts:
                cancel.set()

        with self.assertRaises(CoreError) as error:
            run_plan(self.plan, self.tools, self.out, cancel=cancel, on_event=listen)
        self.assertEqual(error.exception.code, "CANCELLED")
        self.assertEqual(seen[-1].kind, "cancelled")
        self.assertEqual(event_fields(seen[-1], {})["resume"]["saved"], parts)
        self.assertEqual(len(list(self.cache.glob("*.mp4"))), parts)
        self.assertFalse(list(self.out.glob("*.mp4")))

    def complete(self, reused):
        launched = []
        events = []
        original = segments._part_args

        def record(head, media, track, layout, part, folder):
            launched.append((part.first, part.end))
            return original(head, media, track, layout, part, folder)

        # Fresh media and plan, as on a restart from the queue.
        plan = make_plan(probe(self.src, self.tools), REQUEST, self.caps)
        with patch.object(segments, "_part_args", side_effect=record):
            output, = run_plan(plan, self.tools, self.out, on_event=events.append)
        self.assertEqual(events[-1].resume["reused"], reused)
        self.assertEqual(len(launched), 3-reused)
        self.assertFalse(self.cache.exists())
        self.assertEqual(list(self.out.iterdir()), [output])
        self.assertEqual(probe(output, self.tools).streams[1].nb_frames, 300)
        hashes = ("-map", "0:a", "-c:a", "copy", "-f", "hash", "-")
        self.assertEqual(self.ff("-i", output, *hashes), self.ff("-i", self.src, *hashes))
        self.ff("-i", output, "-f", "null", "-")
        fractions = [e.fraction for e in events if e.fraction is not None]
        self.assertEqual(fractions, sorted(fractions))
        return launched

    def test_cancel_and_recover_only_missing_frames(self):
        self.stop_after(1)
        self.assertEqual(self.complete(1), [(100, 200), (200, 300)])

    def test_full_resume_only_remuxes(self):
        self.stop_after(3)
        self.assertEqual(self.complete(3), [])

    def test_corrupted_segment_reencoded_without_losing_other_work(self):
        self.stop_after(2)
        damaged = next(self.cache.glob("*-0-100-*.mp4"))
        with damaged.open("r+b") as f:
            f.write(b"broken")
        self.assertEqual(self.complete(1), [(0, 100), (200, 300)])

    def test_unavailable_store_keeps_user_data_and_conversion(self):
        self.out.mkdir()
        self.cache.write_bytes(b"user data")
        events = []
        output, = run_plan(self.plan, self.tools, self.out, on_event=events.append)
        self.assertEqual(self.cache.read_bytes(), b"user data")
        self.assertTrue(any("断点目录" in (e.resume or {}).get("summary", "") for e in events))
        self.assertEqual(probe(output, self.tools).streams[1].nb_frames, 300)

    def test_abrupt_process_exit_releases_files_and_recovers(self):
        child = """
import os, sys
from pathlib import Path
from format_core import discover_tools, capabilities, probe, make_plan, run_plan
from tests.test_resume_conversion import REQUEST
t = discover_tools()
p = make_plan(probe(Path(sys.argv[1]), t), REQUEST, capabilities(t, probe_hardware=False))
def interrupt(event):
    if (event.resume or {}).get('saved') == 1:
        os._exit(73)
run_plan(p, t, sys.argv[2], on_event=interrupt)
"""
        result = subprocess.run([sys.executable, "-B", "-c", child, str(self.src), str(self.out)],
                                cwd=Path(__file__).resolve().parents[1], timeout=45)
        self.assertEqual(result.returncode, 73)
        self.assertTrue(self.cache.exists())
        self.assertEqual(self.complete(1), [(100, 200), (200, 300)])
