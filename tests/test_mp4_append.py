"""Real, short serial AVC/AAC jobs exercising publication and append-only recovery."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from format_core import CoreError, Request, capabilities, discover_tools, make_plan, probe, run_plan
from format_core import execute, mp4_append, segments
from format_core.resume import ResumeStore

_REQUEST = Request("transcode", "mp4", video_codec="h264", video_acceleration="cpu",
                   video_rate_mode="quality", video_quality=20, video_preset="fast", video_threads=2)
_FRAMES = 63 * 30
_FALLBACK = AssertionError("unexpected conventional segment writer")


def _interrupt(src, out):
    tools = discover_tools()
    plan = make_plan(probe(src, tools), _REQUEST, capabilities(tools, probe_hardware=False))

    def stop(event):
        if (event.resume or {}).get("saved") == 1:
            os._exit(73)  # Simulate a crash with the checkpoint and marker still open.

    with patch.object(segments, "encode_parts", side_effect=_FALLBACK):
        run_plan(plan, tools, out, on_event=stop)


class AppendConversion(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.tools = discover_tools()
            cls.caps = capabilities(cls.tools, probe_hardware=False)
        except CoreError as exc:
            raise unittest.SkipTest(str(exc)) from exc
        if not {"aac", "libx264"} <= cls.caps.encoders:
            raise unittest.SkipTest("requires libx264 and AAC")
        tmp = tempfile.TemporaryDirectory(prefix="easyformat-append-")
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name).resolve()
        cls.src = cls.root / "追加 source.mp4"
        cls.ff("-f", "lavfi", "-i", "testsrc2=s=160x96:r=30:d=63",
               "-f", "lavfi", "-i", "sine=sample_rate=48000:d=63",
               "-map", "0:v", "-map", "1:a", "-c:v", "libx264", "-preset", "ultrafast",
               "-threads:v", "2", "-g", "120", "-bf", "2", "-sc_threshold", "0", "-c:a", "aac", cls.src)

    @classmethod
    def ff(cls, *args):
        return subprocess.check_output([cls.tools.ffmpeg, "-nostdin", "-v", "error", "-xerror",
                                        *map(str, args)], timeout=40)

    def setUp(self):
        self.out = self.root / self._testMethodName
        self.cache = self.out / ".easyformat-resume"

    def plan(self):
        plan = make_plan(probe(self.src, self.tools), _REQUEST, self.caps)
        self.assertTrue(plan.ready, plan.issues)
        self.assertEqual(plan.outputs[0].tracks[0].encoder, "libx264")
        return plan

    def interrupt(self, count, *, legacy=False):
        stop = threading.Event()
        events = []

        def cancel(event):
            events.append(event)
            if (event.resume or {}).get("saved") == count:
                stop.set()

        writer = (patch.object(mp4_append, "try_append", return_value=None) if legacy
                  else patch.object(segments, "encode_parts", side_effect=_FALLBACK))
        with writer, self.assertRaises(CoreError) as error:
            run_plan(self.plan(), self.tools, self.out, cancel=stop, on_event=cancel)
        self.assertEqual(error.exception.code, "CANCELLED")
        self.assertEqual(events[-1].kind, "cancelled")
        self.assertEqual(events[-1].resume["saved"], count)
        self.assertFalse(list(self.out.glob("*.mp4")))
        if legacy:
            self.assertEqual(len(list(self.cache.glob("*.mp4"))), count)
            self.assertFalse(list(self.cache.glob("*.efmp4")))
            return
        partial, = self.cache.glob("*.efmp4")
        return partial

    def complete(self, expected_parts):
        events = []
        with (patch.object(mp4_append, "try_append", wraps=mp4_append.try_append) as append,
              patch.object(mp4_append, "_encode", wraps=mp4_append._encode) as encode,
              patch.object(segments, "encode_parts", side_effect=_FALLBACK),
              patch.object(execute, "build_argv", side_effect=AssertionError("unexpected whole-file fallback"))):
            output, = run_plan(self.plan(), self.tools, self.out, on_event=events.append)
        append.assert_called_once()
        self.assertEqual([call.args[4].number for call in encode.call_args_list], expected_parts)
        self.assertEqual(events[-1].kind, "published")
        self.assertEqual(events[-1].resume["total"], 3)
        self.assertEqual(events[-1].resume["reused"], 3 - len(expected_parts))
        speeds = [e.speed for e in events if e.kind == "progress" and e.speed]
        self.assertEqual(bool(speeds), bool(expected_parts))
        self.assertTrue(all(float(speed.rstrip("x")) > 0 for speed in speeds))
        self.assertEqual(list(self.out.iterdir()), [output])
        video, audio = probe(output, self.tools).streams
        self.assertEqual((video.codec, video.nb_frames, video.start_time), ("h264", _FRAMES, 0))
        self.assertEqual((audio.codec, audio.sample_rate, audio.start_time), ("aac", 48000, 0))
        return output

    def digest(self, path, *mapping):
        digest = self.ff("-threads:v", "1", "-i", path, *mapping, "-f", "hash", "-hash", "sha256", "pipe:1")
        self.assertRegex(digest.strip(), rb"^SHA256=[0-9a-f]{64}$")
        return digest

    def test_matches_ordinary_decode_and_copies_original_aac(self):
        output = self.complete([0, 1, 2])
        with (patch.object(mp4_append, "try_append", return_value=None) as bypass,
              patch.object(segments, "encode_parts", wraps=segments.encode_parts) as ordinary,
              patch.object(execute, "build_argv", side_effect=AssertionError("unexpected whole-file fallback"))):
            reference, = run_plan(self.plan(), self.tools, self.out / "reference")
        bypass.assert_called_once()
        ordinary.assert_called_once()
        audio = ("-map", "0:a:0", "-c:a", "copy")
        video = ("-map", "0:v:0", "-c:v", "rawvideo", "-pix_fmt", "yuv420p",
                 "-threads:v", "1", "-fps_mode", "passthrough")
        self.assertEqual(self.digest(output, *video), self.digest(reference, *video))
        original = self.digest(self.src, *audio)
        self.assertEqual(self.digest(reference, *audio), original)
        self.assertEqual(self.digest(output, *audio), original)

    def test_cancel_then_reopen_with_a_new_plan(self):
        self.interrupt(1)
        self.complete([1, 2])

    def test_cancel_during_restore_preserves_the_most_complete_cache(self):
        first = self.interrupt(1)
        in_place = b"EFJOIN02" in first.read_bytes()
        second = self.interrupt(2)
        if in_place:
            self.assertEqual(first, second)
        else:
            self.assertFalse(first.exists())
        # Stopping before reaching the second saved part must keep it for later.
        with patch.object(mp4_append, "_encode", side_effect=AssertionError("unexpected re-encode")):
            self.assertEqual(self.interrupt(1), second)
            self.assertEqual(self.interrupt(2), second)
        self.complete([2])

    def test_reuse_validated_prefix_without_copying_or_rewriting_cached_audio(self):
        partial = self.interrupt(2)
        if b"EFJOIN02" not in partial.read_bytes():
            self.skipTest("requires a stable local Windows file ID")
        before = partial.stat()
        with patch.object(mp4_append, "_recover", side_effect=AssertionError("unexpected part copy")):
            output = self.complete([2])
        self.assertTrue(os.path.samestat(before, output.stat()))
        audio = ("-map", "0:a:0", "-c:a", "copy")
        self.assertEqual(self.digest(output, *audio), self.digest(self.src, *audio))

    def test_changed_audio_falls_back_to_checked_video_copy(self):
        partial = self.interrupt(2)
        before = partial.stat()
        with partial.open("r+b") as file:
            size = int.from_bytes(file.read(4), "big")
            file.seek(size + 104 + mp4_append._MDAT.size)
            _, end, *_ = mp4_append._SLOT.unpack(file.read(mp4_append._SLOT.size))
            following, *_ = mp4_append._SLOT.unpack(file.read(mp4_append._SLOT.size))
            self.assertLess(end, following)
            file.seek(end)
            changed = file.read(1)[0] ^ 1
            file.seek(end)
            file.write(bytes([changed]))
        output = self.complete([2])
        self.assertFalse(os.path.samestat(before, output.stat()))
        audio = ("-map", "0:a:0", "-c:a", "copy")
        self.assertEqual(self.digest(output, *audio), self.digest(self.src, *audio))

    def test_partial_audio_and_uncommitted_video_tail_are_repaired(self):
        partial = self.interrupt(1)
        if b"EFJOIN02" not in partial.read_bytes():
            self.skipTest("requires a stable local Windows file ID")
        before = partial.stat()
        source = mp4_append.read_source(probe(self.src, self.tools))
        start, size, _ = source.chunks[0]
        with self.src.open("rb") as src, partial.open("ab") as file:
            src.seek(start)
            file.write(src.read(max(1, size // 2)))
        # Stop during the next video write, after repairing the interrupted AAC.
        def stop_next(head, media, track, layout, part, file, *args):
            self.assertEqual(part.number, 1)
            file.write(b"\0\0\0\x1cftypiso5")
            raise CoreError("CANCELLED", "cancel during second part")

        with (patch.object(mp4_append, "_encode", side_effect=stop_next),
              patch.object(segments, "encode_parts", side_effect=_FALLBACK),
              self.assertRaises(CoreError) as error):
            run_plan(self.plan(), self.tools, self.out)
        self.assertEqual(error.exception.code, "CANCELLED")
        self.assertTrue(partial.read_bytes().endswith(b"ftypiso5"))
        with patch.object(mp4_append, "_recover", side_effect=AssertionError("unexpected part copy")):
            output = self.complete([1, 2])
        self.assertTrue(os.path.samestat(before, output.stat()))
        audio = ("-map", "0:a:0", "-c:a", "copy")
        self.assertEqual(self.digest(output, *audio), self.digest(self.src, *audio))

    def test_v1_append_header_resumes_by_copy(self):
        with patch.object(ResumeStore, "_binding", return_value=b""):
            partial = self.interrupt(1)
        self.assertIn(b"EFJOIN01", partial.read_bytes())
        before = partial.stat()
        output = self.complete([1, 2])
        self.assertFalse(os.path.samestat(before, output.stat()))

    def test_shared_cache_resumes_without_touching_external_link(self):
        partial = self.interrupt(1)
        original = partial.read_bytes()
        other = self.root / "outside.mp4"
        os.link(partial, other)
        output = self.complete([1, 2])
        self.assertFalse(os.path.samefile(other, output))
        self.assertEqual(other.read_bytes(), original)

    def test_unlinkable_volume_copies_the_completed_file_once(self):
        link = os.link
        staged = []

        def no_stage_link(source, target, **kwargs):
            if Path(source).suffix == ".efmp4":
                staged.append(Path(source).read_bytes())
                raise OSError("volume has no hard links")
            return link(source, target, **kwargs)

        # Scope the failure to staging. POSIX publication also calls os.link.
        with patch.object(mp4_append.os, "link", side_effect=no_stage_link):
            output = self.complete([0, 1, 2])
        self.assertEqual(len(staged), 1)
        self.assertEqual(output.read_bytes(), staged[0])

    def test_io_failure_after_commit_retains_the_video_part(self):
        events = []
        with (patch.object(mp4_append, "_audio", side_effect=OSError("disk full")),
              patch.object(segments, "encode_parts", side_effect=_FALLBACK),
              self.assertRaises(CoreError) as error):
            run_plan(self.plan(), self.tools, self.out, on_event=events.append)
        self.assertEqual(error.exception.code, "IO_FAILED")
        self.assertEqual(events[-1].resume["saved"], 1)
        self.assertEqual(len(list(self.cache.glob("*.efmp4"))), 1)
        self.assertFalse(list(self.out.glob("*.mp4")))
        self.complete([1, 2])

    def test_full_destination_during_recovery_does_not_trigger_encoding(self):
        previous = self.interrupt(1)
        write = mp4_append._write

        def fail_payload(file, block):
            if len(block) > 4096:
                raise OSError("disk full during restore")
            return write(file, block)

        with (patch.object(mp4_append, "_open_prefix", return_value=(None, None)),
              patch.object(mp4_append, "_write", side_effect=fail_payload),
              patch.object(mp4_append, "_encode", side_effect=_FALLBACK),
              patch.object(segments, "encode_parts", side_effect=_FALLBACK),
              self.assertRaises(CoreError) as error):
            run_plan(self.plan(), self.tools, self.out)
        self.assertEqual(error.exception.code, "IO_FAILED")
        self.assertEqual(list(self.cache.glob("*.efmp4")), [previous])
        self.complete([1, 2])

    def test_legacy_mp4_checkpoints_still_skip_encoding(self):
        self.interrupt(3, legacy=True)
        events = []
        with (patch.object(mp4_append, "read_source", side_effect=AssertionError("ignored legacy parts")),
              patch.object(segments, "_part_args", side_effect=AssertionError("unexpected re-encode")),
              patch.object(execute, "build_argv", side_effect=AssertionError("unexpected whole-file fallback"))):
            output, = run_plan(self.plan(), self.tools, self.out, on_event=events.append)
        self.assertEqual(events[-1].kind, "published")
        self.assertEqual(events[-1].resume["reused"], 3)
        self.assertEqual(list(self.out.iterdir()), [output])
        self.assertEqual(probe(output, self.tools).streams[0].nb_frames, _FRAMES)

    def test_cancel_during_final_index_leaves_unsealed_checkpoint(self):
        stop = threading.Event()
        build = mp4_append.build_moov

        def interrupt(*args):
            movie = build(*args)
            stop.set()
            return movie

        with (patch.object(mp4_append, "build_moov", side_effect=interrupt),
              patch.object(ResumeStore, "seal_append", side_effect=AssertionError("sealed after cancellation")),
              self.assertRaises(CoreError) as error):
            run_plan(self.plan(), self.tools, self.out, cancel=stop)
        self.assertEqual(error.exception.code, "CANCELLED")
        partial, = self.cache.glob("*.efmp4")
        before = partial.stat()
        in_place = b"EFJOIN02" in partial.read_bytes()
        output = self.complete([])
        if in_place:
            self.assertTrue(os.path.samestat(before, output.stat()))

    def test_every_part_reusable_without_an_encoder(self):
        self.interrupt(3)
        self.complete([])

    def test_corrupt_first_part_keeps_the_later_two(self):
        partial = self.interrupt(3)
        with partial.open("r+b") as file:
            ftyp_size = int.from_bytes(file.read(4), "big")
            file.seek(ftyp_size + 104 + mp4_append._MDAT.size)
            start, end, first, limit, _ = mp4_append._SLOT.unpack(file.read(mp4_append._SLOT.size))
            self.assertEqual((first, limit), (0, _FRAMES // 3))
            self.assertLess(start, end)
            # Preserve the complete index and file size. Only the digest can detect this change.
            file.seek(end - 1)
            changed = file.read(1)[0] ^ 1
            file.seek(end - 1)
            file.write(bytes([changed]))
        self.complete([0])

    def test_new_process_dies_after_first_commit_and_parent_restarts(self):
        result = subprocess.run([sys.executable, "-B", "-c",
                                 "import sys; from tests.test_mp4_append import _interrupt; "
                                 "_interrupt(sys.argv[1], sys.argv[2])", str(self.src), str(self.out)],
                                cwd=Path(__file__).resolve().parents[1], timeout=45)
        self.assertEqual(result.returncode, 73)
        partial, = self.cache.glob("*.efmp4")
        self.assertFalse(list(self.out.glob("*.mp4")))
        before = partial.stat()
        in_place = b"EFJOIN02" in partial.read_bytes()
        output = self.complete([1, 2])
        if in_place:
            self.assertTrue(os.path.samestat(before, output.stat()))
