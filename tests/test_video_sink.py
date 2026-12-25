"""Real anonymous pipes: bounded writes, byte ownership and short-write errors."""
import hashlib
import io
import struct
import unittest

from format_core.model import CoreError
from format_core.video_sink import _BLOCK, fragment_sink


class Recorder(io.BytesIO):
    def __init__(self):
        super().__init__()
        self.calls = []

    def write(self, raw):
        self.calls.append(len(raw))
        return super().write(raw)


class FragmentSinkTests(unittest.TestCase):
    def test_combines_writes_hashes_exact_bytes_and_flushes_tail(self):
        payload = bytes(range(256)) * (_BLOCK // 128) + b"last"
        out = Recorder()
        with fragment_sink(out, 100, 199) as (fd, digest):
            for i in range(0, len(payload), 8192):
                fd.write(payload[i:i+8192])
        self.assertEqual(out.getvalue(), payload)
        self.assertEqual(out.calls, [_BLOCK, _BLOCK, 4])
        self.assertEqual(digest.digest(), hashlib.sha256(struct.pack(">II", 100, 199) + payload).digest())
        self.assertTrue(fd.closed)

    def test_writer_error_is_reported_as_io_failure(self):
        class Full:
            def write(self, raw):
                raise OSError("no space")
        with self.assertRaises(CoreError) as error:
            with fragment_sink(Full(), 0, 4) as (fd, _):
                fd.write(b"data")
        self.assertEqual(error.exception.code, "IO_FAILED")
        self.assertIn("no space", error.exception.detail)

    def test_early_cancel_does_not_leak_the_pipe_or_mask_cancellation(self):
        out = Recorder()
        with self.assertRaises(CoreError) as error:
            with fragment_sink(out, 0, 4) as (fd, _):
                fd.write(b"partial")
                raise CoreError("CANCELLED", "cancelled")
        self.assertEqual(error.exception.code, "CANCELLED")
        self.assertTrue(fd.closed)
        self.assertEqual(out.getvalue(), b"partial")
