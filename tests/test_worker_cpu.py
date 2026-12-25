"""CPU accounting and affinity are scoped to one job's specific Popen objects."""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch

from format_core.worker_cpu import WorkerMeter
from format_core.winload import Load


class _Process:
    def __init__(self, mask=0b11110100):
        self.mask = mask
        self.ticks = 0
        self.returncode = None


class _FakeCounters:
    def __init__(self):
        self.total = 100
        self.load = Load(cpu=72.0, memory=30, free_bytes=10**10)
        self.parent = 0b11110100
        self.failed = None
        self.closed = False

    def interval(self):
        return self.load, self.total

    def ticks(self, proc):
        return proc.ticks

    def mask(self, proc):
        return self.parent if proc is None else proc.mask

    def assign(self, proc, mask):
        if self.failed is proc:
            return False
        proc.mask = mask
        return True

    def close(self):
        self.closed = True


class WorkerMeterTests(unittest.TestCase):
    def setUp(self):
        self.counters = _FakeCounters()
        with patch("format_core.worker_cpu._Counters", return_value=self.counters):
            self.meter = WorkerMeter()
        self.addCleanup(self.meter.close)

    def test_count_late_start_and_retirement_exactly_once(self):
        a, b = _Process(), _Process()
        a.ticks = 100
        self.meter.register(a)
        a.ticks += 13
        self.meter.register(a)  # No double registration or resetting its delta.
        self.assertEqual(self.meter.sample(), (self.counters.load, 13.0))
        self.meter.register(b)
        a.ticks += 15
        b.ticks += 20
        b.returncode = 0
        self.meter.unregister(b)
        self.meter.unregister(b)
        self.assertEqual(self.meter.sample()[1], 35.0)
        self.assertEqual(self.meter.sample()[1], 0.0)
        a.ticks += 100
        self.assertEqual(self.meter.sample()[1], self.counters.load.cpu)

    def test_missing_ticks_do_not_masquerade_as_external_load(self):
        proc = _Process()
        self.meter.register(proc)
        proc.ticks = None
        self.assertIsNone(self.meter.sample()[1])
        proc.ticks = 11
        self.assertIsNone(self.meter.sample()[1])  # Re-prime after a failed read.
        proc.ticks = 21
        self.assertEqual(self.meter.sample()[1], 10.0)
        proc.ticks = None
        self.meter.unregister(proc)
        self.assertIsNone(self.meter.sample()[1])
        self.assertEqual(self.meter.sample()[1], 0.0)

    def test_no_cpu_interval_keeps_completed_work(self):
        proc = _Process()
        self.meter.register(proc)
        proc.ticks = 15
        self.meter.unregister(proc)
        self.counters.total = 0
        self.assertIsNone(self.meter.sample()[1])
        self.counters.total = 150
        self.assertEqual(self.meter.sample()[1], 10.0)

    def test_new_system_baseline_restarts_child_readings(self):
        proc = _Process()
        self.meter.register(proc)
        proc.ticks = 45
        self.counters.total = None
        self.assertIsNone(self.meter.sample()[1])
        proc.ticks = 52
        self.counters.total = 100
        self.assertEqual(self.meter.sample()[1], 7.0)

    def test_sparse_affinities_are_shared_never_expanded_and_restored(self):
        a, b, unrelated = _Process(), _Process(0b11010000), _Process()
        self.assertEqual(self.meter.set_limit(2), 2)
        self.meter.register(a)
        self.assertEqual(a.mask, 0b00010100)
        self.meter.register(b)
        self.assertEqual((a.mask, b.mask), (0b01010000, 0b01010000))
        self.assertEqual(self.meter.set_limit(8), 3)
        self.assertEqual((a.mask, b.mask), (0b11010000, 0b11010000))
        self.assertEqual(self.meter.set_limit(1), 1)
        self.meter.unregister(b)
        self.assertEqual(b.mask, 0b11010000)
        self.assertEqual(a.mask, 0b100)
        self.assertEqual(self.meter.set_limit(None), 5)
        self.assertEqual(a.mask, 0b11110100)
        self.meter.set_limit(2)
        self.meter.close()
        self.meter.close()
        self.assertTrue(self.counters.closed)
        self.assertEqual(a.mask, 0b11110100)
        self.assertEqual(unrelated.mask, 0b11110100)
        self.assertIsNone(self.meter.set_limit(1))
        self.assertEqual(self.meter.sample(), (Load(), None))

    def test_child_may_inherit_a_smaller_mask_than_its_parent(self):
        child = _Process(0b10010000)
        self.meter.register(child)
        self.assertEqual(self.meter.set_limit(1), 1)
        self.assertEqual(self.meter.set_limit(None), 2)
        self.assertEqual(child.mask, 0b10010000)

    def test_failure_does_not_claim_applied_limit(self):
        a, b = _Process(), _Process()
        self.meter.register(a)
        self.meter.register(b)
        self.counters.failed = a
        self.assertIsNone(self.meter.set_limit(1))
        self.counters.failed = None
        self.assertEqual(self.meter.set_limit(1), 1)
        self.assertEqual((a.mask, b.mask), (4, 4))
        self.meter.register(_Process(None))
        self.assertIsNone(self.meter.set_limit(1))
        for invalid in (False, 0, -1, 3.5):
            with self.assertRaises(ValueError):
                self.meter.set_limit(invalid)

    def test_simultaneous_registration_and_sampling(self):
        barrier = threading.Barrier(5, timeout=4)
        def start(proc):
            self.meter.register(proc)
            proc.ticks = 3
            barrier.wait()
            self.meter.unregister(proc)
        workers = [threading.Thread(target=start, args=(_Process(),)) for _ in range(4)]
        for t in workers:
            t.start()
        barrier.wait()
        self.meter.set_limit(1)
        first = self.meter.sample()[1]
        for t in workers:
            t.join(timeout=4)
            self.assertFalse(t.is_alive())
        self.assertEqual(first + self.meter.sample()[1], 12.0)


@unittest.skipUnless(os.name == "nt", "Windows process accounting")
class WindowsMeterTests(unittest.TestCase):
    def test_real_child_limit_restore_and_post_exit_accounting(self):
        meter = WorkerMeter()
        self.addCleanup(meter.close)
        parent = meter._counters.mask(None)
        if not parent:
            self.skipTest("single CPU group and process affinity API required")
        with subprocess.Popen([sys.executable, "-B", "-c",
                               "import sys; sum(i*i for i in range(500000)); sys.stdin.buffer.read(1)"],
                              creationflags=subprocess.CREATE_NO_WINDOW, stdin=subprocess.PIPE) as proc:
            try:
                inherited = meter._counters.mask(proc)
                meter.register(proc)
                self.assertEqual(meter.set_limit(1), 1)
                limited = meter._counters.mask(proc)
                self.assertEqual(limited.bit_count(), 1)
                self.assertEqual(limited & parent & inherited, limited)
                self.assertEqual(meter._counters.mask(None), parent)
                meter.set_limit(None)
                self.assertEqual(meter._counters.mask(proc), inherited)
                proc.communicate(input=b"x", timeout=6)
                meter.unregister(proc)
                time.sleep(0.04)
                total, own = meter.sample()
                self.assertIsNotNone(own)
                self.assertTrue(0 <= own <= total.cpu)
            finally:
                if proc.poll() is None:
                    proc.terminate()
