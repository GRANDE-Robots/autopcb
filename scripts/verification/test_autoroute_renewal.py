"""test_autoroute_renewal.py: check explicit renewal of routing runs.

Explicit code renewal preserves a checked candidate, not its old plan.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core.native_command import NativeResourceError
from pcb.net_routing.controller import decode_checkpoint, encode_checkpoint
from pcb.net_routing import runner


class RenewalTests(unittest.TestCase):
    """Tests for renewing a saved routing run after the code changed."""

    def test_unexpected_error_preserves_the_last_committed_checkpoint_and_queue(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "run.json"
            committed = {
                "status": "running",
                "queue": [[{"nets": [{"name": "SIGNAL"}]}]],
                "checkpoint": {"candidate": "verified"},
            }
            path.write_text(json.dumps(committed), encoding="utf-8")
            working = json.loads(json.dumps(committed))
            with self.assertRaisesRegex(ValueError, "unexpected rule failure"):
                with runner.RunState.record_failures(path, working):
                    working["queue"].pop(0)
                    working["checkpoint"] = {"candidate": "unverified"}
                    raise ValueError("unexpected rule failure")
            saved = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(saved["status"], "failed")
            self.assertEqual(saved["failure"], "unexpected rule failure")
            self.assertEqual(saved["queue"], committed["queue"])
            self.assertEqual(saved["checkpoint"], committed["checkpoint"])

    def test_search_time_advances_only_for_the_measured_board(self):
        sample = {"pcb_sha256": "a", "open_connections": 281, "routing_run_seconds": 10}
        state = {"elapsed_seconds": 70, "progress_samples": [sample]}
        runner._progress_elapsed(state, "a")
        first, last = state["progress_samples"]
        self.assertEqual(first, sample)
        self.assertEqual(last["open_connections"], 281)
        self.assertEqual(last["routing_run_seconds"], 70)
        with self.assertRaisesRegex(RuntimeError, "retained preview"):
            runner._progress_elapsed(state, "changed")

    def test_only_code_changes_are_eligible_for_renewal(self):
        checkpoint = encode_checkpoint(
            b"board", {"source": "a"}, {"code": "old"}, "policy"
        )
        self.assertEqual(
            decode_checkpoint(
                checkpoint,
                {"source": "a"},
                {"code": "new"},
                "policy",
                allow_tool_changes=True,
            ),
            b"board",
        )
        for inputs, policy, changed in (
            ({"source": "b"}, "policy", "source has changed"),
            ({"source": "a"}, "new", "settings have changed"),
        ):
            with self.assertRaisesRegex(RuntimeError, changed):
                decode_checkpoint(
                    checkpoint, inputs, {"code": "new"}, policy, allow_tool_changes=True
                )
        checkpoint["candidate_sha256"] = "tampered"
        with self.assertRaisesRegex(RuntimeError, "candidate"):
            decode_checkpoint(
                checkpoint,
                {"source": "a"},
                {"code": "new"},
                "policy",
                allow_tool_changes=True,
            )

    def test_native_renewal_revalidates_replans_and_preserves_the_previous_run(self):
        from verification.test_autoroute_batch import CombinedBatchTests
        from verification.test_net_routing import NativeNetRoutingTests

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            source = CombinedBatchTests().project(project)
            schematic = project / "v4.1.kicad_sch"
            schematic.write_text(
                '(kicad_sch (version 20250114) (generator "eeschema") '
                '(uuid "6b6b7707-0425-4195-9c79-1824e2f1a24e") (paper "A4") '
                '(lib_symbols) (sheet_instances (path "/" (page "1"))) (embedded_fonts no))'
            )
            config = NativeNetRoutingTests.config()
            (project / "config").mkdir()
            (project / "config" / "autopcb.json").write_text(
                json.dumps(
                    {
                        "schema": 1,
                        "max_pins": 3,
                        "route": config["shared"],
                        "search": config["search"],
                        "include_nets": ["SIGNAL"],
                    }
                )
            )
            native_before = source.read_bytes(), schematic.read_bytes()
            first = runner.run_project(project, max_rounds=1, workers=1)
            records = project / "results" / "autoroute"
            old_path = records / f"{first['run_id']}.json"
            old = json.loads(old_path.read_text())

            # A resource failure during normal resume is recorded without
            # consuming work or replacing the last accepted native candidate.
            with mock.patch.object(
                runner,
                "verify_resume_board",
                side_effect=NativeResourceError("budget exhausted"),
            ):
                with self.assertRaises(NativeResourceError):
                    runner.run_project(project, resume=first["run_id"], max_rounds=1)
            failed = json.loads(old_path.read_text())
            self.assertEqual(failed["status"], "resource_blocked")
            self.assertEqual(failed["queue"], old["queue"])
            self.assertEqual(failed["checkpoint"], old["checkpoint"])

            failed["checkpoint"]["tools"]["old_code_marker"] = "old"
            # A deliberately invalid historical request must not be replayed.
            failed["queue"] = [[{"old_request": "never execute"}]]
            # Records of earlier versions have these keys as well.
            failed["publication_enabled"] = False
            failed["progress_export_error"] = "export failed"
            failed["baseline_blockers"].append("electrical model: not verified")
            for sample in failed["progress_samples"]:
                sample.update(symmetry_score=None, source_signature="")
            old_path.write_text(json.dumps(failed))
            previous_bytes = old_path.read_bytes()
            with self.assertRaisesRegex(RuntimeError, "tools changed"):
                runner.run_project(project, resume=first["run_id"], max_rounds=1)
            files_before = set(records.glob("*.json"))
            with mock.patch.object(
                runner,
                "verify_resume_board",
                side_effect=RuntimeError("native rejection"),
            ):
                with self.assertRaisesRegex(RuntimeError, "native rejection"):
                    runner.run_project(project, renew=first["run_id"], max_rounds=1)
            self.assertEqual(set(records.glob("*.json")), files_before)
            self.assertEqual(old_path.read_bytes(), previous_bytes)

            renewed = runner.run_project(
                project, renew=first["run_id"], max_rounds=1, workers=1
            )
            self.assertNotEqual(renewed["run_id"], first["run_id"])
            self.assertEqual(renewed["renewed_from"], first["run_id"])
            self.assertNotIn("failure", renewed)
            self.assertEqual(old_path.read_bytes(), previous_bytes)
            self.assertEqual(
                (source.read_bytes(), schematic.read_bytes()), native_before
            )
            renewed_record = json.loads(
                (records / f"{renewed['run_id']}.json").read_text()
            )
            self.assertNotIn("old_code_marker", renewed_record["checkpoint"]["tools"])
            self.assertNotIn("old_request", json.dumps(renewed_record["queue"]))
