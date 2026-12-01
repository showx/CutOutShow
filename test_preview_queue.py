import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from preview_queue import JobQueue, QueueRejected, available_memory_mb


class JobQueueTests(unittest.TestCase):
    def wait_for_position(self, queue, token, expected):
        deadline = time.monotonic() + 3
        while queue.position(token) != expected and time.monotonic() < deadline:
            time.sleep(.005)
        self.assertEqual(queue.position(token), expected)

    def assert_rejected(self, queue, status, token=None):
        with self.assertRaises(QueueRejected) as error:
            with queue.slot(token):
                self.fail("rejected job started")
        self.assertEqual(error.exception.status, status)
        return str(error.exception)

    def test_fifo_across_waiters_capacity_and_duplicate_tokens(self):
        queue = JobQueue(max_waiting=2, min_free_mb=0)
        order = []

        def job(token):
            with queue.slot(token):
                order.append(token)
                self.assertEqual(queue.snapshot()["active"], 1)

        with ThreadPoolExecutor(max_workers=2) as workers:
            with queue.slot("active"):
                first = workers.submit(job, "first")
                self.wait_for_position(queue, "first", 1)
                second = workers.submit(job, "second")
                self.wait_for_position(queue, "second", 2)
                self.assertEqual(queue.snapshot()["waiting"], 2)
                self.assert_rejected(queue, 409, "first")
                self.assert_rejected(queue, 409, "active")
                self.assert_rejected(queue, 429)
            first.result(timeout=3)
            second.result(timeout=3)
        self.assertEqual(order, ["first", "second"])
        self.assertEqual(queue.snapshot()["active"], 0)
        self.assertEqual(queue.snapshot()["waiting"], 0)

    def test_failed_jobs_and_timed_out_waiters_release_tickets(self):
        queue = JobQueue(max_waiting=1, wait_timeout=.05, min_free_mb=0)
        with self.assertRaises(ValueError):
            with queue.slot("running"):
                self.assert_rejected(queue, 503, "waiter")
                self.assertIsNone(queue.position("waiter"))
                raise ValueError("processing failed")
        with queue.slot("waiter"):
            self.assertEqual(queue.snapshot()["waiting"], 0)

    def test_low_memory_delays_even_first_job_and_recovers_without_traffic(self):
        queue = JobQueue(max_waiting=1, wait_timeout=5, min_free_mb=200)

        def job():
            with queue.slot("first"):
                self.assertIsNone(queue.position("first"))

        with patch("preview_queue.available_memory_mb", return_value=199) as probe:
            with ThreadPoolExecutor(max_workers=1) as workers:
                first = workers.submit(job)
                self.wait_for_position(queue, "first", 1)
                self.assertEqual(queue.snapshot()["active"], 0)
                self.assert_rejected(queue, 429, "second")
                probe.return_value = 200
                first.result(timeout=3)

    def test_low_memory_timeout_and_probe_failure_leave_slot_available(self):
        queue = JobQueue(min_free_mb=100, wait_timeout=.05)
        with patch("preview_queue.available_memory_mb", return_value=50) as probe:
            self.assertIn("100 MiB", self.assert_rejected(queue, 503, "one"))
            probe.side_effect = OSError()
            self.assertIn("无法读取", self.assert_rejected(queue, 503, "one"))
            probe.side_effect = None
            probe.return_value = 100
            with queue.slot("one"):
                self.assertEqual(queue.snapshot()["active"], 1)

    def test_zero_capacity_and_disabled_memory_gate(self):
        queue = JobQueue(max_waiting=0, min_free_mb=0)
        with patch("preview_queue.available_memory_mb", side_effect=AssertionError):
            with queue.slot():
                self.assert_rejected(queue, 429)
        with patch("preview_queue.available_memory_mb", return_value=0):
            self.assert_rejected(JobQueue(max_waiting=0), 503)

    def test_invalid_limits(self):
        for kwargs in ({"max_waiting": -1}, {"min_free_mb": -1}, {"wait_timeout": 0},
                       {"wait_timeout": float("nan")}, {"wait_timeout": float("inf")}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                JobQueue(**kwargs)

    def test_host_memory_probe(self):
        self.assertGreaterEqual(available_memory_mb(), 0)
