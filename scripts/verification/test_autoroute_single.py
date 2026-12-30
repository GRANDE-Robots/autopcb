"""test_autoroute_single.py: check that one-net searches use the parallel scheduler and
keep resume state, and that a routed board is saved.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import errno
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import pcbnew

from autopcb.native_worker import BoardGeometry, PreviewComparison
from core.paths import ENTRY_ENV, WORKSPACE_ENV, stored_result
from core.pcb_io import BoardSaveGuard
from pcb.net_routing.native import sha
from pcb.net_routing.runner import run_project
from pcb.net_routing.working_save import save_working
from pcb.open_editor import OpenEditor
from verification import test_autoroute_batch as batch_fixtures
from verification import test_net_routing as net_fixtures


class SingleNetSearchTests(unittest.TestCase):
    """Checks resumable single-net planning against a saved project."""

    def project(self, project):
        """Create a project for single-net planning from the combined batch fixture.

        Adds a minimal schematic and a ``config/autopcb.json`` policy built from the net
        routing test configuration.

        Inputs:
            project: Folder that receives the project files.
        Outputs:
            The board path of the combined batch fixture.
        """
        source = batch_fixtures.CombinedBatchTests().project(project)
        (project / "v4.1.kicad_sch").write_text(
            '(kicad_sch (version 20250114) (generator "eeschema") '
            '(uuid "6b6b7707-0425-4195-9c79-1824e2f1a24e") (paper "A4") '
            '(lib_symbols) (sheet_instances (path "/" (page "1"))) (embedded_fonts no))',
            encoding="utf-8",
        )
        config = net_fixtures.NativeNetRoutingTests.config()
        (project / "config").mkdir()
        policy = {
            "schema": 1,
            "max_pins": 3,
            "route": config["shared"],
            "search": config["search"],
        }
        (project / "config" / "autopcb.json").write_text(
            json.dumps(policy), encoding="utf-8"
        )
        return source

    def stalled_run(self, project, status="stalled"):
        """Create a project with a saved run that has open nets and no planned rounds.

        Inputs:
            project: Folder that receives the project files.
            status: Status to record for the run.
        Outputs:
            The run ID and the path of the run's record.
        """
        self.project(project)
        run_id = run_project(project, max_rounds=0, workers=2)["run_id"]
        path = project / "results" / "autoroute" / f"{run_id}.json"
        state = json.loads(path.read_text())
        state.update(status=status, queue=[], failed_sweeps=3)
        path.write_text(json.dumps(state), encoding="utf-8")
        return run_id, path

    def routed_run(self, project):
        """Create a project with a run whose preview connects both nets.

        Inputs:
            project: Folder that receives the project files.
        Outputs:
            The board path, the run ID and the path of the run's record.
        """
        source = self.project(project)
        run_id = run_project(project, max_rounds=1, workers=2)["run_id"]
        return source, run_id, project / "results" / "autoroute" / f"{run_id}.json"

    def test_single_net_planning_is_resumable_and_keeps_saved_board(self):
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary)
            source = self.project(project)
            before = source.read_bytes()
            result = run_project(
                project, max_rounds=0, workers=2, single_net_search=True
            )
            path = project / "results" / "autoroute" / (result["run_id"] + ".json")
            state = json.loads(path.read_text())
            self.assertTrue(state["single_net_search"])
            self.assertTrue(state["queue"])
            self.assertTrue(
                all(
                    len(request["nets"]) == 1
                    for group in state["queue"]
                    for request in group
                )
            )
            resumed = run_project(
                project, resume=result["run_id"], max_rounds=0, workers=2
            )
            self.assertTrue(resumed["single_net_search"])
            self.assertEqual(source.read_bytes(), before)

    def test_a_routed_board_is_saved_though_its_parts_are_not_in_the_schematic(self):
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary)
            source = self.project(project)
            before = source.read_bytes()
            result = run_project(project, max_rounds=1, workers=2)
            self.assertEqual(
                (result["saved_board_opens"], result["best_preview_opens"]), (2, 0)
            )
            record = project / "results" / "autoroute" / f"{result['run_id']}.json"
            window = Mock()
            window.show.side_effect = lambda: json.loads(record.read_text())[
                "checkpoint"
            ]["inputs"][source.name]
            with patch.object(OpenEditor, "holding", return_value=window):
                saved = save_working(
                    project, result["run_id"], apply=True, progress=lambda _: None
                )
            self.assertEqual(saved["shown_in_kicad"], sha(source))
            self.assertEqual(saved["status"], "saved_work_in_progress")
            self.assertIsNone(saved["record_error"])
            self.assertRegex(saved["preimage"], r"\d{8}T\d{6}Z-v4\.1\.kicad_pcb$")
            self.assertEqual(Path(saved["preimage"]).read_bytes(), before)
            tracks = pcbnew.LoadBoard(str(source)).GetTracks()
            self.assertEqual(
                {str(track.GetNetname()) for track in tracks}, {"SIGNAL", "OTHER"}
            )

    def test_the_board_before_is_on_the_disk_when_the_board_is_replaced(self):
        flush, flushed = os.fsync, []

        def fsync(descriptor):
            """Remember which file is flushed."""
            flushed.append(os.fstat(descriptor))
            flush(descriptor)

        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary)
            source, run_id, record = self.routed_run(project)

            def replace(*_):
                """Lose the power where the board would be replaced."""
                (copy,) = (record.parent / "preimages").glob("*.kicad_pcb")
                with copy.open("rb") as stream:
                    kept = os.fstat(stream.fileno())
                    self.assertEqual(stream.read(), source.read_bytes())
                self.assertTrue(any(os.path.samestat(kept, file) for file in flushed))
                raise KeyboardInterrupt

            with (
                patch.object(OpenEditor, "holding", return_value=None),
                patch.object(os, "fsync", fsync),
                patch.object(BoardSaveGuard, "save", side_effect=replace),
                self.assertRaises(KeyboardInterrupt),
            ):
                save_working(project, run_id, apply=True, progress=lambda _: None)

    def test_a_saved_board_is_reported_though_its_run_record_cannot_be_written(self):
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary)
            source, run_id, record = self.routed_run(project)
            before, recorded, window = source.read_bytes(), record.read_bytes(), Mock()
            full = OSError(errno.ENOSPC, "No space left on device")
            with (
                patch.object(OpenEditor, "holding", return_value=window),
                patch("pcb.net_routing.working_save._save", side_effect=full),
            ):
                saved = save_working(
                    project, run_id, apply=True, progress=lambda _: None
                )
            self.assertEqual(saved["status"], "saved_work_in_progress")
            self.assertEqual(
                saved["record_error"],
                "The record of this run could not be updated: No space left on device. "
                "To route further, start a new preview.",
            )
            self.assertEqual(Path(saved["preimage"]).read_bytes(), before)
            self.assertNotEqual(source.read_bytes(), before)
            self.assertEqual(record.read_bytes(), recorded)
            window.show.assert_called_once_with()

    def test_the_record_of_a_run_in_the_older_folder_follows_the_saved_board(self):
        with tempfile.TemporaryDirectory() as temporary:
            project, workspace = Path(temporary, "board"), Path(temporary, "workspace")
            project.mkdir()
            workspace.mkdir()
            source, run_id, older = self.routed_run(project)
            (older.parent / "active.lock").unlink()
            recorded = older.read_bytes()
            variables = {ENTRY_ENV: str(source), WORKSPACE_ENV: str(workspace)}
            with (
                patch.dict(os.environ, variables),
                patch.object(OpenEditor, "holding", return_value=None),
            ):
                saved = save_working(
                    project, run_id, apply=True, progress=lambda _: None
                )
                record = stored_result(project, "autoroute", older.name)
            self.assertIsNone(saved["record_error"])
            self.assertTrue(record.is_relative_to(workspace.resolve()))
            self.assertEqual(
                json.loads(record.read_text())["checkpoint"]["inputs"][source.name],
                sha(source),
            )
            self.assertEqual(older.read_bytes(), recorded)

    def test_an_error_after_the_board_was_replaced_names_the_copy_of_it(self):
        save = BoardSaveGuard.save
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary)
            source, run_id, record = self.routed_run(project)
            schematic = source.with_suffix(".kicad_sch")
            files = {path: path.read_bytes() for path in (source, schematic)}
            for changed, reason in (
                (source, "did not match the board that was written"),
                (schematic, "v4.1.kicad_sch changed during saving"),
            ):

                def replace(guard, *args):
                    """Save, and let another program change a file right after it."""
                    save(guard, *args)
                    changed.write_bytes(changed.read_bytes() + b"\n")

                with (
                    self.subTest(changed=changed.name),
                    patch.object(OpenEditor, "holding", return_value=None),
                    patch.object(BoardSaveGuard, "save", replace),
                    self.assertRaisesRegex(RuntimeError, reason) as raised,
                ):
                    save_working(project, run_id, apply=True, progress=lambda _: None)
                copy = max((record.parent / "preimages").iterdir()).resolve()
                self.assertIn("The board was already replaced", str(raised.exception))
                self.assertIn(str(copy), str(raised.exception))
                for path, content in files.items():
                    path.write_bytes(content)

    def test_a_new_run_starts_with_one_plan_for_every_net(self):
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary)
            self.project(project)
            result = run_project(project, max_rounds=1, workers=2)
            self.assertEqual(result["status"], "preview_zero_opens")
            (attempt,) = result["last_result"]["attempts"]
            self.assertTrue(attempt["joint_plan"]["routed_all_nets"])

    def test_search_limits_do_not_break_the_grid_of_the_whole_board(self):
        for limits in ({"search_cells": 1250}, {"search_step_mm": 0.1}):
            for larger in (1200, 4800):
                with (
                    self.subTest(limits=limits, larger=larger),
                    tempfile.TemporaryDirectory() as temporary,
                ):
                    project = Path(temporary)
                    self.project(project)
                    path = project / "config" / "autopcb.json"
                    policy = json.loads(path.read_text())
                    policy["route"] |= {"max_cells": 1200, "step_mm": 0.15}
                    policy["recovery"] = {"max_cells": larger}
                    path.write_text(json.dumps(policy), encoding="utf-8")
                    result = run_project(project, max_rounds=1, workers=1, **limits)
                    self.assertEqual(
                        result["last_result"]["outcome"], "accepted_preview"
                    )

    def test_a_stalled_run_searches_again_after_its_resume_was_interrupted(self):
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary)
            run_id, path = self.stalled_run(project)
            search = "SearchRound.execute"
            for step in ("verify_resume_board", search, search):
                with (
                    self.subTest(interrupted=step),
                    patch(
                        f"pcb.net_routing.runner.{step}", side_effect=KeyboardInterrupt
                    ),
                    self.assertRaises(KeyboardInterrupt),
                ):
                    run_project(project, resume=run_id, max_rounds=1, workers=2)
                self.assertEqual(json.loads(path.read_text())["status"], "interrupted")

    def test_an_interrupted_run_without_work_left_ends_as_stalled(self):
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary)
            run_id, _ = self.stalled_run(project, status="interrupted")
            nothing = {"rounds": [], "blocked_nets": {}, "island_counts": {}}
            with patch("pcb.net_routing.runner._replan", return_value=nothing):
                result = run_project(project, resume=run_id, max_rounds=1, workers=2)
            self.assertEqual(result["status"], "stalled")

    def test_a_cancelled_run_can_be_compared(self):
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary)
            run_id, path = self.stalled_run(project, status="running")
            entry = next(project.glob("*.kicad_pro"))
            # A run has no progress samples until its first round ends.
            state = json.loads(path.read_text())
            samples = state.pop("progress_samples")
            measured = {
                "open_connections": state["best_preview_opens"],
                "seconds": state["elapsed_seconds"],
            }
            first = {**samples[0], "other_errors": 2, "other_warnings": 5}
            last = {**samples[0], "other_errors": 1, "other_warnings": 5}
            path.write_text(json.dumps({**state, "progress_samples": [first, last]}))
            result = PreviewComparison(entry, run_id).run()
            self.assertEqual(
                result["measured"], {**measured, "errors": [2, 1], "warnings": [5, 5]}
            )
            path.write_text(json.dumps(state))
            result = PreviewComparison(entry, run_id).run()
            self.assertEqual(
                set(result),
                {
                    "before",
                    "after",
                    "moved_parts",
                    "pairs_side_by_side",
                    "pairs_as_tracks",
                    "rules_left_to_kicad",
                    "policy_notes",
                    "blocked_nets",
                    "measured",
                },
            )
            self.assertEqual(result["blocked_nets"], state["blocked_nets"])
            missing = result["after"]["open"]
            self.assertEqual(len(missing), state["best_preview_opens"])
            self.assertEqual(result["measured"], measured)
            self.assertNotEqual(missing[0]["start"], missing[0]["end"])
            self.assertIn(" to ", missing[0]["label"])
            self.assertNotIn("open", result["before"])
            self.assertEqual(result["moved_parts"], [])

    def test_an_open_connection_to_a_copper_shape_has_both_its_ends(self):
        with tempfile.TemporaryDirectory() as temporary:
            source = self.project(Path(temporary))
            board = pcbnew.LoadBoard(str(source))
            pad = next(iter(board.GetPads()))
            shape = pcbnew.PCB_SHAPE(board, pcbnew.SHAPE_T_SEGMENT)
            shape.SetLayer(pcbnew.F_Cu)
            shape.SetStart(pcbnew.VECTOR2I_MM(20, 5))
            shape.SetEnd(pcbnew.VECTOR2I_MM(24, 5))
            shape.SetNet(pad.GetNet())
            board.Add(shape)
            pcbnew.SaveBoard(str(source), board)
            ends = [
                {"uuid": item.m_Uuid.AsString(), "description": name}
                for name, item in (("Pad", pad), ("Shape", shape))
            ]
            at = pad.GetPosition()
            (line,) = BoardGeometry(source).open_connections([ends])
        self.assertEqual(
            line,
            {
                "start": [pcbnew.ToMM(at.x), pcbnew.ToMM(at.y)],
                "end": [20, 5],
                "label": "Pad to Shape",
            },
        )

    def test_resume_can_rebatch_in_place_and_persist_fixed_placement(self):
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary)
            source = self.project(project)
            before = source.read_bytes()
            initial = run_project(project, max_rounds=0, workers=2)
            run_id = initial["run_id"]
            resumed = run_project(
                project,
                resume=run_id,
                max_rounds=0,
                workers=2,
                single_net_search=True,
                keep_placement=True,
            )
            state_path = project / "results" / "autoroute" / f"{run_id}.json"
            state = json.loads(state_path.read_text())
            self.assertEqual(resumed["run_id"], run_id)
            self.assertTrue(state["single_net_search"])
            self.assertTrue(state["keep_placement"])
            self.assertTrue(
                all(
                    len(request["nets"]) == 1 and not request.get("movable")
                    for group in state["queue"]
                    for request in group
                )
            )
            self.assertNotIn("renewed_from", state)
            self.assertEqual(len(list(state_path.parent.glob("*.json"))), 1)
            run_project(project, resume=run_id, max_rounds=0, workers=2)
            self.assertTrue(json.loads(state_path.read_text())["keep_placement"])
            self.assertEqual(source.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
