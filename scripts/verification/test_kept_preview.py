"""test_kept_preview.py: check which preview of an earlier run is offered again.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest

from autopcb import jobs
from autopcb.kept_preview import KeptPreview
from core.export_helpers import sha
from core.paths import ProjectStorage
from core.project import ProjectPaths


class KeptRecordTests(unittest.TestCase):
    """Tests of the choice among the records, which needs no KiCad."""

    def setUp(self):
        """Make a project whose workspace has no routing run yet."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        (root / "amp").mkdir()
        self.paths = ProjectPaths(root / "amp" / "amp.kicad_pro")
        self.paths.entry.write_text("{}", encoding="utf-8")
        self.paths.board.write_text("(kicad_pcb)", encoding="utf-8")
        self.storage = ProjectStorage.managed(self.paths.entry, root)
        self.runs = self.storage.results / "autoroute"
        self.kept = KeptPreview(self.paths, self.storage)

    def record(self, name, seconds, **changed):
        """Write the record of a run that left 3 of 9 connections open.

        Inputs:
            name: Hexadecimal digit that its run ID repeats.
            seconds: When the run ended, in seconds since 1970.
            changed: Fields with another value.
        """
        self.runs.mkdir(parents=True, exist_ok=True)
        path = self.runs / f"{name * 32}.json"
        state = {
            "schema": 1,
            "run_id": name * 32,
            "saved_board_opens": 9,
            "best_preview_opens": 3,
            "checkpoint": {"inputs": {"amp.kicad_pcb": sha(self.paths.board)}},
            **changed,
        }
        path.write_text(json.dumps(state), encoding="utf-8")
        os.utime(path, (seconds, seconds))

    def found(self) -> list[str]:
        """The digits of the runs that may be offered, in their order."""
        return [state["run_id"][0] for state, _ in self.kept.records()]

    def test_without_a_run_there_is_no_preview(self):
        self.assertEqual(self.found(), [])
        self.paths.board.unlink()
        self.assertEqual(self.found(), [])

    def test_the_newest_better_board_comes_first(self):
        self.record("a", 100)
        self.record("b", 300)
        self.record("c", 200)
        self.assertEqual(self.found(), ["b", "c", "a"])
        self.assertEqual([ended for _, ended in self.kept.records()], [300, 200, 100])

    def test_a_run_without_a_use_for_the_saved_board_is_passed_over(self):
        self.record("a", 1)
        # Apply sets both counts to the same number.
        self.record("b", 2, saved_board_opens=3)
        self.record("c", 3, best_preview_opens=None)
        self.record("d", 4, checkpoint={"inputs": {"amp.kicad_pcb": "another"}})
        self.record("e", 5, checkpoint=None)
        (self.runs / f"{'f' * 32}.json").write_text("{", encoding="utf-8")
        (self.runs / "notes.json").write_text("{}", encoding="utf-8")
        self.assertEqual(self.found(), ["a"])


@unittest.skipUnless(importlib.util.find_spec("pcbnew"), "Needs KiCad's Python")
class KeptPreviewTests(unittest.TestCase):
    """Tests that offer the preview of a real run."""

    def test_a_preview_is_offered_exactly_while_it_can_be_compared(self):
        from autopcb.native import Native
        from autopcb.native_worker import PreviewComparison
        from pcb.net_routing.runner import run_project
        from verification.test_autoroute_single import SingleNetSearchTests

        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder).resolve()
            SingleNetSearchTests().project(project)
            paths, storage = ProjectPaths(project), ProjectStorage(project)
            kept = KeptPreview(paths, storage)
            self.assertIsNone(kept())
            run = run_project(project, max_rounds=1, workers=1, keep_placement=True)
            record = storage.results / "autoroute" / f"{run['run_id']}.json"
            offered = kept()
            self.assertRegex(offered.pop("ended_at"), r"^\d{4}-\d\d-\d\dT.*\+00:00$")
            self.assertEqual(
                offered,
                {
                    "run_id": run["run_id"],
                    "status": "preview_zero_opens",
                    "saved_board_opens": 2,
                    "best_preview_opens": 0,
                    "keep_placement": True,
                },
            )
            PreviewComparison(paths.entry, run["run_id"]).run()
            native = Native.discover()
            report = jobs.inspect(native, paths, storage)
            self.assertEqual(report["kept_preview"]["run_id"], run["run_id"])
            self.assertNotIn("kept_preview", report["geometry"])
            self.assertNotIn("kept_preview", jobs.inspect(native, paths))

            state = json.loads(record.read_text(encoding="utf-8"))
            state["checkpoint"]["tools"] = {"pcb/another.py": "version"}
            policy = project / "config" / "autopcb.json"
            for path, text in (
                (record, json.dumps(state)),
                (policy, policy.read_text(encoding="utf-8") + "\n"),
                (paths.schematic, paths.schematic.read_text(encoding="utf-8") + "\n"),
            ):
                with self.subTest(changed=path.name):
                    before = path.read_bytes()
                    path.write_text(text, encoding="utf-8")
                    self.assertIsNone(kept())
                    with self.assertRaises(RuntimeError):
                        PreviewComparison(paths.entry, run["run_id"]).run()
                    path.write_bytes(before)
                    self.assertIsNotNone(kept())


if __name__ == "__main__":
    unittest.main()
