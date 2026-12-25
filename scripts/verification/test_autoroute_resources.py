"""test_autoroute_resources.py: check that resource budgets are explicit, bounded and
usable for native checks.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import sys
import time
import unittest
from unittest import mock

from pcb.net_routing.resources import (
    AvailableMemory,
    GIB,
    MemoryBudget,
    ResourceLimit,
    limit_resources,
)


class ResourcePlanTests(unittest.TestCase):
    """Checks the memory budget plan and the bounded wait for memory."""

    def test_automatic_budget_remains_half_ram_capped_at_six(self):
        plan = MemoryBudget.plan(AvailableMemory(5 * GIB, 20 * GIB))
        self.assertEqual(plan["job_commit_limit_bytes"], int(2.5 * GIB))
        self.assertEqual(plan["budget_mode"], "automatic")
        self.assertEqual(
            MemoryBudget.plan(AvailableMemory(20 * GIB, 20 * GIB))[
                "job_commit_limit_bytes"
            ],
            6 * GIB,
        )

    def test_automatic_budget_is_the_minimum_when_only_that_much_is_free(self):
        for free in (2.25, 3.24, 3.99):
            available = AvailableMemory(int(free * GIB), 20 * GIB)
            with self.subTest(free=free):
                plan = MemoryBudget.plan(available)
                self.assertEqual(plan["job_commit_limit_bytes"], 2 * GIB)
                self.assertEqual(plan["budget_mode"], "automatic")

    def test_low_automatic_budget_does_not_launch_or_silently_increase(self):
        with self.assertRaisesRegex(MemoryError, "1.00 GiB.*below.*--memory-gib 2"):
            MemoryBudget.plan(AvailableMemory(2 * GIB, 10 * GIB))

    def test_explicit_budget_can_use_available_commit_without_disabling_the_cap(self):
        plan = MemoryBudget.plan(AvailableMemory(2 * GIB, 10 * GIB), memory_gib=3)
        self.assertEqual(plan["job_commit_limit_bytes"], 3 * GIB)
        self.assertEqual(plan["budget_mode"], "explicit")

    def test_commit_headroom_and_native_launch_minimum_are_required(self):
        with self.assertRaisesRegex(MemoryError, "This machine has 3.00 GiB"):
            MemoryBudget.plan(AvailableMemory(8 * GIB, 3 * GIB), memory_gib=3)
        with self.assertRaisesRegex(MemoryError, "below"):
            MemoryBudget.plan(AvailableMemory(8 * GIB, 10 * GIB), memory_gib=1)

    def test_invalid_explicit_budgets_are_not_unbounded(self):
        for value in (True, "3", 0, -1, 7, float("inf"), float("nan")):
            with self.subTest(value=value), self.assertRaises(ValueError):
                MemoryBudget.plan(AvailableMemory(8 * GIB, 20 * GIB), memory_gib=value)

    @unittest.skipIf(sys.platform == "win32", "Windows limits the job itself")
    def test_a_job_that_outgrows_its_budget_says_how_to_give_it_more(self):
        sizes = iter((GIB, 3 * GIB))
        plan = {"job_commit_limit_bytes": 2 * GIB}
        with (
            mock.patch.object(
                ResourceLimit, "resident_tree", side_effect=lambda: next(sizes)
            ),
            self.assertRaisesRegex(MemoryError, "2.00 GiB.*--memory-gib, at most 6"),
            ResourceLimit.posix_limit(plan),
        ):
            for _ in range(200):
                time.sleep(0.05)

    def test_memory_wait_is_bounded_and_never_starts_an_undersized_job(self):
        events = []
        with mock.patch(
            "pcb.net_routing.resources.available_memory",
            return_value=AvailableMemory(2 * GIB, 10 * GIB),
        ):
            with (
                self.assertRaises(MemoryError),
                limit_resources(wait_seconds=0.01, progress=events.append),
            ):
                self.fail("An undersized job was started")
        self.assertTrue(events)

    def test_invalid_wait_cannot_be_an_infinite_loop(self):
        for value in (True, -1, float("inf"), float("nan")):
            with (
                self.subTest(value=value),
                self.assertRaises(ValueError),
                limit_resources(wait_seconds=value),
            ):
                self.fail("An invalid wait started a job")
