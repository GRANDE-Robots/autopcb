"""test_steps.py: check what a native worker tells about the step it is at.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from pcb.net_routing import native_preview, steps
from pcb.net_routing.isolation import run_native
from pcb.net_routing.steps import StepNews, tell_step
from verification.routing_patches import patch_routing


class NestedSteps:
    """Operations that tell their steps from a worker and from a worker of a worker."""

    @staticmethod
    def check() -> str:
        """Tell one step."""
        tell_step("check")
        return "checked"

    @staticmethod
    def outer() -> str:
        """Tell one step and start a worker that tells another."""
        tell_step("draw", done=1, total=2)
        return run_native(NestedSteps.check)


class StepNewsTests(unittest.TestCase):
    """Tests of the records, their pace and their way to the first process."""

    def test_a_step_is_told_in_words_and_numbers(self):
        told = []
        news = StepNews()
        news.listener = told.append
        news("plan", turn=3, done=12, total=23)
        self.assertEqual(
            told,
            [
                {
                    "event": "step",
                    "step": "plan",
                    "message": "Planning the nets together, pass 3: net 12 of 23",
                    "turn": 3,
                    "done": 12,
                    "total": 23,
                }
            ],
        )

    def test_a_counting_step_is_told_now_and_then_and_a_new_one_at_once(self):
        told, now = [], [100.0]
        news = StepNews()
        news.listener = lambda record: told.append((record["step"], record.get("done")))
        with patch.object(steps, "monotonic", lambda: now[0]):
            for done in range(1, 13):
                news("draw", done=done, total=12)
                now[0] += 0.25
            news("check")
            news("draw", done=1, total=2)
        self.assertEqual(
            told, [("draw", 1), ("draw", 5), ("draw", 9), ("check", None), ("draw", 1)]
        )

    def test_nothing_happens_without_a_listener(self):
        StepNews()("check")

    def test_the_steps_of_a_worker_in_a_worker_reach_the_first_process(self):
        told = []
        self.assertEqual(run_native(NestedSteps.outer, progress=told.append), "checked")
        self.assertEqual([record["step"] for record in told], ["draw", "check"])

    def test_searches_at_the_same_time_are_told_as_one_step(self):
        told = []
        with (
            patch.object(tell_step, "listener", told.append),
            patch_routing("_search", return_value={}),
            patch.object(
                native_preview.concurrent.futures,
                "ProcessPoolExecutor",
                lambda max_workers, **_options: ThreadPoolExecutor(max_workers),
            ),
        ):
            for requests in ([{}], [{}, {}]):
                native_preview.NativePreview.search_alternatives(Path(), requests, 2)
        self.assertEqual(
            [record["message"] for record in told],
            ["Running 2 searches at the same time"],
        )


if __name__ == "__main__":
    unittest.main()
