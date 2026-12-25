"""On-disk resume records and isolated workspaces, including an unclean process exit."""
import os
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch

from format_core.model import CoreError, MediaInfo, OutputSpec, SourceStamp, Stream, Tools, TrackAction
from format_core.resume import ResumeStore, cleanup_resume_cache


TRACK = TrackAction(0, "video", "h264", "hevc", "libx265", video_bitrate_kbps=2000, video_cpu_auto=True)
SPEC = OutputSpec("mp4", "mp4", (TRACK,), False)
FPS = Fraction(30000, 1001)
FTYP = struct.pack(">I4s4sI4s", 20, b"ftyp", b"isom", 512, b"avc1")


def _media(root: Path) -> MediaInfo:
    src = root / "原片 1.mp4"
    info = src.stat()
    return MediaInfo(src, ("mp4",), (Stream(0, "video", "h264"),),
                     stamp=SourceStamp(info.st_size, info.st_mtime_ns))


def _interrupted(root: Path) -> None:
    with ResumeStore(root, _media(root), SPEC, Tools(), None) as cache, cache.stage() as stage:
        cache.select(SPEC, 300, FPS)
        parts = stage / "parts-1abc_456"
        parts.mkdir()
        (parts / "part-0.mp4").write_bytes(b"complete")
        cache.save(0, 100, parts / "part-0.mp4")
        (parts / "part-1.mp4").write_bytes(b"incomplete")
        (parts / "join.ffconcat").write_text("partial", encoding="ascii")
        (stage / "output-0.mp4").write_bytes(b"incomplete")
        os._exit(17)  # Intentionally skip cleanup and all Python exit hooks.


class ResumeStoreTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.cache = self.root / ".easyformat-resume"
        self.source = self.root / "原片 1.mp4"
        self.source.write_bytes(b"x" * (512 * 1024))
        self.media = _media(self.root)
        self.part = self.root / "part.mp4"
        self.part.write_bytes(b"encoded packet")
        self.output = self.root / "out.mp4"

    def open(self, spec=SPEC, tools=Tools(), cancel=None):
        return ResumeStore(self.root, self.media, spec, tools, cancel)

    def save(self):
        with self.open() as store:
            store.select(SPEC, 300, FPS)
            store.save(0, 100, self.part)

    def test_append_header_collision_and_recovery(self):
        events = []
        with patch("format_core.resume._tracker", lambda *event: events.append(event)):
            with self.open() as store:
                with self.assertRaises(ValueError):
                    store.new_append(FTYP)
                store.select(SPEC, 300, FPS)
                for invalid in (b"", FTYP[:-1], FTYP + bytes(4), FTYP.replace(b"ftyp", b"mdat")):
                    with self.assertRaises(ValueError):
                        store.new_append(invalid)
                with patch.object(store, "_binding", return_value=b""):
                    path, file = store.new_append(FTYP)  # Explicitly exercise the v1 format.
                with file:
                    self.assertEqual(file.tell(), len(FTYP) + 104)
                    self.assertTrue(file.writable() and file.readable())
                    file.write(b"incomplete")
                token, attempt, nonce = path.stem.split("-")
                expected = FTYP + struct.pack(">I4s8s24s24s16s24s", 104, b"free", b"EFJOIN01",
                                              token.encode(), attempt.encode(), nonce.encode(), b"") + b"incomplete"
                self.assertEqual(path.read_bytes(), expected)
                with patch("format_core.resume.secrets.token_hex", return_value=nonce), self.assertRaises(FileExistsError):
                    store.new_append(FTYP)
            self.assertEqual([e[2] for e in events], [True])
            with self.open() as store:
                store.select(SPEC, 300, FPS)
                self.assertEqual(store.append_paths(), (path,))
                self.assertIsNone(store.reopen_append(path, FTYP))
                other, file = store.new_append(FTYP)
                file.close()
                self.assertNotEqual(path, other)
                self.assertEqual(path.read_bytes(), expected)
                store.drop_append(other)
                self.assertEqual(store.append_paths(), (path,))
                store.finish()
        self.assertFalse(self.cache.exists())
        self.assertEqual([e[2] for e in events], [True, True, False])

    @unittest.skipUnless(os.name == "nt", "Windows file identity and exclusive handles")
    def test_exclusive_append_requires_original_file_and_unsealed_marker(self):
        with self.open() as store:
            store.select(SPEC, 300, FPS)
            path, file = store.new_append(FTYP)
            with file:
                file.write(b"partial")
            if b"EFJOIN02" not in path.read_bytes():
                self.skipTest("volume has no stable Windows file ID")
        with self.open() as store:
            store.select(SPEC, 300, FPS)
            with path.open("rb"):
                self.assertIsNone(store.reopen_append(path, FTYP))
            self.assertIsNone(store.reopen_append(path, FTYP[:-1] + b"2"))
            os.link(path, self.output)
            self.assertIsNone(store.reopen_append(path, FTYP))
            self.output.unlink()
            with store.reopen_append(path, FTYP) as file:
                self.assertEqual(file.read(), b"partial")
                with self.assertRaises(OSError):
                    path.read_bytes()
                store.seal_append(path, file, FTYP)
            self.assertIn(b"EFSEAL02", path.read_bytes())
            self.assertIsNone(store.reopen_append(path, FTYP))
            self.assertEqual(store.append_paths(), (path,))
            store.finish()
        self.assertFalse(path.exists())

    @unittest.skipUnless(os.name == "nt", "Windows file identities")
    def test_byte_identical_replacement_is_never_mutated_or_removed(self):
        with self.open() as store:
            store.select(SPEC, 300, FPS)
            path, file = store.new_append(FTYP)
            file.close()
            original = path.read_bytes()
            if b"EFJOIN02" not in original:
                self.skipTest("volume has no stable Windows file ID")
            path.rename(self.output)
            path.write_bytes(original)
            self.assertIsNone(store.reopen_append(path, FTYP))
            self.assertEqual(store.append_paths(), ())
            store.finish()
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(self.output.read_bytes(), original)

    def test_drop_only_current_attempt_and_preserve_published_link(self):
        with self.open() as store:
            store.select(SPEC, 300, FPS, "gpu")
            first, file = store.new_append(FTYP)
            with file:
                file.write(b"published bytes")
            original = first.read_bytes()
            os.link(first, self.output)
            store.select(SPEC, 300, FPS, "cpu")
            self.assertFalse(store.append_paths())
            second, file = store.new_append(FTYP)
            file.close()
            store.drop_append(first)
            self.assertTrue(first.is_file())
            store.discard_attempt()
            self.assertTrue(first.is_file())
            self.assertFalse(second.exists())
            store.finish()
        self.assertFalse(self.cache.exists())
        self.assertEqual(self.output.read_bytes(), original)

    def test_append_cleanup_requires_full_owner_marker_and_name(self):
        with self.open() as store:
            store.select(SPEC, 300, FPS)
            valid, file = store.new_append(FTYP)
            file.close()
            original = valid.read_bytes()
            invalid = []
            for offset in (3, 5, len(FTYP), len(FTYP) + 14, len(FTYP) + 40, len(FTYP) + 64, -1):
                path, file = store.new_append(FTYP)
                file.close()
                data = bytearray(path.read_bytes())
                data[offset] ^= 1
                path.write_bytes(data)
                invalid.append((path, data))
            outside = self.root / valid.name
            outside.write_bytes(original)
            store.drop_append(outside)
            invalid.append((outside, original))
            truncated, file = store.new_append(FTYP)
            file.close()
            truncated.write_bytes(original[:-1])
            invalid.append((truncated, original[:-1]))
            wrong_name = valid.with_name(valid.stem + "-other.efmp4")
            wrong_name.write_bytes(original)
            invalid.append((wrong_name, original))
            self.assertEqual(store.append_paths(), (valid,))
            name, token = store._marker.name, store._token
            self.assertFalse(cleanup_resume_cache(self.root, name, token))
        self.assertFalse(cleanup_resume_cache(self.root, name, "bad-token"))
        self.assertTrue(valid.is_file())
        self.assertTrue(cleanup_resume_cache(self.root, name, token))
        self.assertFalse(valid.exists())
        for path, expected in invalid:
            self.assertEqual(path.read_bytes(), expected)

    def test_append_cleanup_isolates_other_plans_and_reparse_points(self):
        other = replace(SPEC, tracks=(replace(TRACK, video_width=640, video_height=480),))
        foreign = self.root / "foreign"
        foreign.mkdir()
        precious = foreign / "keep"
        precious.write_bytes(b"unrelated")
        with self.open() as store, self.open(other) as alternate:
            store.select(SPEC, 300, FPS)
            alternate.select(other, 300, FPS)
            path, file = store.new_append(FTYP)
            file.close()
            own = store._marker.name, store._token
            other_path, file = alternate.new_append(FTYP)
            file.close()
            store.drop_append(other_path)
            self.assertTrue(other_path.is_file())
            redirect, file = store.new_append(FTYP)
            file.close()
            redirect.unlink()
            if os.name == "nt":
                import _winapi
                _winapi.CreateJunction(str(foreign), str(redirect))
            else:
                redirect.symlink_to(foreign, target_is_directory=True)
            self.assertEqual(store.append_paths(), (path,))
            store.drop_append(redirect)
        self.assertFalse(cleanup_resume_cache(self.root, *own))
        self.assertTrue(redirect.is_dir())
        self.assertEqual(precious.read_bytes(), b"unrelated")
        if os.name == "nt":
            redirect.rmdir()
        else:
            redirect.unlink()
        self.assertTrue(cleanup_resume_cache(self.root, *own))
        self.assertFalse(path.exists())
        self.assertTrue(other_path.is_file())
        self.assertTrue(cleanup_resume_cache(self.root))
        self.assertFalse(self.cache.exists())

    def test_abrupt_exit_releases_lock_and_reclaims_only_known_temporary_files(self):
        proc = subprocess.run([sys.executable, "-B", "-c",
                               "import sys; from tests.test_resume_store import _interrupted, Path; "
                               "_interrupted(Path(sys.argv[1]))", str(self.root)], timeout=15)
        self.assertEqual(proc.returncode, 17)
        orphan, = self.cache.glob(".stage-*")
        self.assertTrue((orphan / "output-0.mp4").exists())
        with self.open() as store:
            self.assertFalse(orphan.exists())
            store.select(SPEC, 300, FPS)
            self.assertEqual(store.ranges(), [(0, 100)])
            self.assertTrue(store.restore(0, 100, self.output))
            self.assertFalse(store.restore(100, 200, self.root / "other.mp4"))
            store.finish()
        self.assertFalse(self.cache.exists())
        self.assertEqual(self.output.read_bytes(), b"complete")

    def test_two_plans_have_independent_locks_and_cleanup(self):
        other = replace(SPEC, tracks=(replace(TRACK, video_width=640, video_height=480),))
        with self.open() as store, self.open(other) as alternate:
            store.select(SPEC, 300, FPS)
            alternate.select(other, 300, FPS)
            store.save(0, 100, self.part)
            self.assertEqual(alternate.ranges(), [])
            alternate.save(100, 200, self.part)
            with self.assertRaises(CoreError) as exc, self.open():
                self.fail("concurrent owner")
            self.assertEqual(exc.exception.code, "RESUME_BUSY")
            store.finish()
        with self.open(other) as store:
            store.select(other, 300, FPS)
            self.assertEqual(store.ranges(), [(100, 200)])
            store.finish()
        self.assertFalse(self.cache.exists())

    def test_automatic_threads_ignored_but_bitrate_timeline_and_device_paths_isolated(self):
        self.save()
        live = replace(SPEC, tracks=(replace(TRACK, video_threads=11, video_segments=2),))
        smaller = replace(SPEC, tracks=(replace(TRACK, video_bitrate_kbps=1100),))
        with self.open(live) as store:
            for args in [(live, 301, FPS), (live, 300, Fraction(30)), (live, 300, FPS, "hybrid")]:
                store.select(*args)
                self.assertEqual(store.ranges(), [])
            store.select(smaller, 300, FPS)
            self.assertEqual(store.ranges(), [])
            store.save(0, 50, self.part)
            store.select(live, 300, FPS)
            self.assertEqual(store.ranges(), [(0, 100)])
            store.discard_attempt()
            store.select(smaller, 300, FPS)
            self.assertEqual(store.ranges(), [(0, 50)])
            store.finish()
        self.assertFalse(self.cache.exists())

    def test_new_source_or_engine_cannot_reuse_old_data(self):
        self.save()
        original = self.source.read_bytes()
        for pos in (0, len(original) // 2, len(original) - 1):
            with self.subTest(position=pos):
                self.source.write_bytes(original[:pos] + b"!" + original[pos+1:])
                stamp = self.media.stamp.mtime_ns
                os.utime(self.source, ns=(stamp, stamp))
                with self.open() as store:
                    store.select(SPEC, 300, FPS)
                    self.assertFalse(store.ranges())
        self.source.write_bytes(original)
        os.utime(self.source, ns=(stamp, stamp))
        with self.open(tools=Tools(str(self.root / "other-ffmpeg"))) as store:
            store.select(SPEC, 300, FPS)
            self.assertFalse(store.ranges())
        with self.open() as store:
            store.select(SPEC, 300, FPS)
            self.assertTrue(store.restore(0, 100, self.output))
            store.finish()
        self.source.write_bytes(b"different")
        with self.assertRaises(CoreError) as exc:
            self.open()
        self.assertEqual(exc.exception.code, "SOURCE_CHANGED")

    def test_corruption_invalidates_one_part_even_if_size_matches(self):
        self.save()
        record, = self.cache.glob("*.mp4")
        record.write_bytes(b"?" * record.stat().st_size)
        good = self.root / "good.mp4"
        good.write_bytes(b"good")
        with self.open() as store:
            store.select(SPEC, 300, FPS)
            store.save(100, 200, good)
            self.assertFalse(store.restore(0, 100, self.output))
            self.assertFalse(self.output.exists())
            self.assertEqual(store.ranges(), [(100, 200)])
            self.assertTrue(store.restore(100, 200, self.output))
            store.finish()
        self.assertEqual(self.output.read_bytes(), b"good")
        self.assertFalse(self.cache.exists())

    def test_copy_fallback_and_no_overwrite(self):
        with self.open() as store, patch("format_core.resume.os.link", side_effect=OSError):
            store.select(SPEC, 300, FPS)
            store.save(0, 100, self.part)
            store.save(0, 100, self.part)
            self.part.unlink()
            self.assertTrue(store.restore(0, 100, self.output))
            with self.assertRaises(FileExistsError):
                store.restore(0, 100, self.source)
            self.assertEqual(self.source.stat().st_size, 512 * 1024)
            store.finish()
        self.assertEqual(self.output.read_bytes(), b"encoded packet")
        self.assertFalse(self.cache.exists())

    def test_cancel_stops_verification_without_losing_finished_parts(self):
        cancel = threading.Event()
        with self.open(cancel=cancel) as store:
            store.select(SPEC, 300, FPS)
            cancel.set()
            store.save(0, 100, self.part)
            with self.assertRaises(CoreError) as exc:
                store.restore(0, 100, self.output)
            self.assertEqual(exc.exception.code, "CANCELLED")
        with self.open() as store:
            store.select(SPEC, 300, FPS)
            self.assertTrue(store.restore(0, 100, self.output))
            store.finish()

    def test_empty_or_failed_copy_does_not_commit_and_folder_removed(self):
        with self.open() as store:
            store.select(SPEC, 300, FPS)
            for first, end in ((-1, 1), (0, 0), (2, 301)):
                with self.assertRaises(ValueError):
                    store.save(first, end, self.part)
            with patch.object(store, "_clean_stage"):
                with store.stage() as stage:
                    (stage / "output-0.mp4").write_bytes(b"not yet released")
            self.assertTrue(stage.exists())  # __exit__ must try again.
            with (patch("format_core.resume.os.link", side_effect=OSError),
                  patch("format_core.resume.shutil.copyfileobj", side_effect=OSError),
                  self.assertRaises(OSError)):
                store.save(0, 100, self.part)
            self.part.write_bytes(b"")
            with self.assertRaises(OSError):
                store.save(0, 100, self.part)
            self.assertEqual(store.ranges(), [])
        self.assertFalse(self.cache.exists())

    def test_unknown_files_preserved_even_inside_an_abandoned_stage(self):
        with self.open() as store, store.stage() as stage:
            extra = stage / "untitled.mp4"
            extra.write_bytes(b"personal")
            outside = self.cache / "other-user.mp4"
            outside.write_bytes(b"another")
            (stage / "output-1.mp4").write_bytes(b"garbage")
            store.finish()
        with self.open():
            self.assertFalse((stage / "output-1.mp4").exists())
        self.assertEqual(extra.read_bytes(), b"personal")
        self.assertEqual(outside.read_bytes(), b"another")

    def test_refuses_unowned_marker(self):
        self.save()
        lock, = self.cache.glob("*.lock")
        lock.write_bytes(b"user owned")
        with self.assertRaises(OSError), self.open():
            self.fail("foreign lock")
        self.assertEqual(lock.read_bytes(), b"user owned")

    def test_no_following_checkpoint_or_stage_links(self):
        foreign = self.root / "foreign"
        foreign.mkdir()
        valuable = foreign / "part-1.mp4"
        valuable.write_bytes(b"personal")

        def link(path):
            if os.name == "nt":
                import _winapi
                _winapi.CreateJunction(str(foreign), str(path))
            else:
                path.symlink_to(foreign, target_is_directory=True)

        link(self.cache)
        with self.assertRaises(OSError), self.open():
            self.fail("linked cache")
        if os.name == "nt":
            self.cache.rmdir()
        else:
            self.cache.unlink()
        with self.open() as store, store.stage() as stage:
            link(stage / "parts-12345678")
            store.finish()
        self.assertEqual(valuable.read_bytes(), b"personal")
