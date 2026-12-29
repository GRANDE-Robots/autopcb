"""test_verification_generalized.py: check the reusable PCB verification tools.

Regression checks for reusable, accurate PCB verification tools.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import pcbnew

from verification import (
    audit_kicad_libraries,
    inspect_kicad_object,
    inspect_pcb_copper,
    test_audit_kicad_libraries,
)


class GeneralizedVerificationTests(unittest.TestCase):
    """Tests for the reusable PCB audit and inspection tools."""

    def run_module(self, module, *arguments):
        """Run a module as a command with this interpreter and capture its output.

        Inputs:
            module: dotted module name.
            arguments: command line arguments, each converted to text.
        Outputs:
            The completed process with text stdout and stderr.
        """
        return subprocess.run(
            [sys.executable, "-B", "-m", module, *map(str, arguments)],
            capture_output=True,
            text=True,
        )

    def test_object_aliases_discover_other_unique_board_names(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            (project / "example.kicad_pcb").write_text(
                '(kicad_pcb (footprint "Part" (property "Reference" "J7")))',
                encoding="utf-8",
            )
            result = inspect_kicad_object.inspect(project, "pcb", reference="J7")
            self.assertEqual(result["objects"][0]["reference"], "J7")
            (project / "extra.kicad_pcb").write_text("(kicad_pcb)", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "(?i)more than one|multiple"):
                inspect_kicad_object.inspect(project, "pcb")
            self.assertEqual(
                inspect_kicad_object.inspect(
                    project, "example.kicad_pcb", reference="J7"
                )["matches"],
                1,
            )

    def test_library_audit_uses_selected_project_files_and_tracks_local_dependencies(
        self,
    ):
        fixture = test_audit_kicad_libraries.LibraryAuditTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        project = fixture.project
        (project / "v4.1.kicad_pcb").rename(project / "example.kicad_pcb")
        (project / "v4.1.kicad_sch").rename(project / "example.kicad_sch")
        custom = project / "custom"
        custom.mkdir()
        (project / "libraries/Local.kicad_sym").rename(custom / "Local.kicad_sym")
        (project / "sym-lib-table").write_text(
            '(sym_lib_table (lib (name "LocalSym") (uri "${KIPRJMOD}/custom/Local.kicad_sym")))',
            encoding="utf-8",
        )
        result = audit_kicad_libraries.audit(project)
        self.assertEqual(result["status"], "ok")
        self.assertIn("example.kicad_pcb", result["source_sha256"])
        self.assertIn(
            "custom/Local.kicad_sym", audit_kicad_libraries._fingerprints(project)
        )
        (project / "other.kicad_pcb").write_text("(kicad_pcb)", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "(?i)more than one|multiple"):
            audit_kicad_libraries.audit(project)
        selected = audit_kicad_libraries.audit(project, board="example.kicad_pcb")
        self.assertEqual(selected["status"], "ok")

    def test_arc_inspection_follows_the_arc_not_the_chord(self):
        board = pcbnew.BOARD()
        arc = pcbnew.PCB_ARC(board)
        arc.SetStart(pcbnew.VECTOR2I(0, 0))
        arc.SetMid(pcbnew.VECTOR2I(1_000_000, 1_000_000))
        arc.SetEnd(pcbnew.VECTOR2I(2_000_000, 0))
        arc.SetWidth(200_000)
        arc.SetLayer(pcbnew.F_Cu)
        board.Add(arc)
        self.assertEqual(inspect_pcb_copper.nearby_tracks(board, 1, 0, 0), [])
        self.assertEqual(
            inspect_pcb_copper.nearby_tracks(board, 1, 1, 0)[0]["kind"], "arc"
        )

    def test_copper_inspection_can_filter_by_layer(self):
        board = pcbnew.BOARD()
        for layer in (pcbnew.F_Cu, pcbnew.B_Cu):
            track = pcbnew.PCB_TRACK(board)
            track.SetStart(pcbnew.VECTOR2I(0, 0))
            track.SetEnd(pcbnew.VECTOR2I(1_000_000, 0))
            track.SetWidth(200_000)
            track.SetLayer(layer)
            board.Add(track)
        data = inspect_pcb_copper.inspect(board, "0.5,0", 0, layer="F.Cu")
        self.assertEqual([item["layer"] for item in data["copper"]], ["F.Cu"])

    def test_copper_inspection_excludes_non_copper_holes(self):
        board = pcbnew.BOARD()
        footprint = pcbnew.FOOTPRINT(board)
        board.Add(footprint)
        hole = pcbnew.PAD(footprint)
        hole.SetAttribute(pcbnew.PAD_ATTRIB_NPTH)
        hole.SetSize(pcbnew.VECTOR2I(1_000_000, 1_000_000))
        hole.SetDrillSize(pcbnew.VECTOR2I(1_000_000, 1_000_000))
        hole.SetLayerSet(pcbnew.LSET())
        footprint.Add(hole)
        self.assertEqual(inspect_pcb_copper.inspect(board, "0,0", 0)["pads"], [])

    def test_single_pad_nets_are_reported_only_when_requested(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "board.kicad_pcb"
            board = pcbnew.BOARD()
            net = pcbnew.NETINFO_ITEM(board, "SINGLE")
            board.Add(net)
            footprint = pcbnew.FOOTPRINT(board)
            footprint.SetReference("J1")
            board.Add(footprint)
            pad = pcbnew.PAD(footprint)
            pad.SetNumber("1")
            pad.SetSize(pcbnew.VECTOR2I(500_000, 500_000))
            pad.SetLayerSet(pcbnew.LSET.FrontMask())
            pad.SetNet(net)
            footprint.Add(pad)
            pcbnew.SaveBoard(str(path), board)
            result = self.run_module(
                "verification.audit_pcb_net_islands", path, "--include-single-pad"
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual(report["split_net_count"], 0)
            self.assertEqual(
                [item["net"] for item in report["single_pad_nets"]], ["SINGLE"]
            )

    def test_courtyard_exceptions_apply_only_to_explicit_pairs(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "board.kicad_pcb"
            board = pcbnew.BOARD()
            for reference in ("U3", "U9", "J16"):
                footprint = pcbnew.FOOTPRINT(board)
                footprint.SetReference(reference)
                pad = pcbnew.PAD(footprint)
                pad.SetNumber("1")
                pad.SetSize(pcbnew.VECTOR2I(1_000_000, 1_000_000))
                pad.SetPosition(pcbnew.VECTOR2I(0, 0))
                pad.SetLayerSet(pcbnew.LSET.FrontMask())
                footprint.Add(pad)
                board.Add(footprint)
            pcbnew.SaveBoard(str(path), board)
            result = self.run_module("verification.audit_pcb_courtyards", path)
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual(report["summary"]["same_side_conflicts"], 3)
            result = self.run_module(
                "verification.audit_pcb_courtyards", path, "--allow-pair", "U3:J16"
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual(report["summary"]["same_side_conflicts"], 2)
            self.assertEqual(report["summary"]["intentional_same_side_colocations"], 1)

    def test_power_audit_accepts_an_explicit_contract_for_another_board(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            board = pcbnew.BOARD()
            footprint = pcbnew.FOOTPRINT(board)
            footprint.SetReference("J99")
            board.Add(footprint)
            for index, name in enumerate(("SUPPLY", "RETURN"), start=1):
                net = pcbnew.NETINFO_ITEM(board, name)
                board.Add(net)
                pad = pcbnew.PAD(footprint)
                pad.SetNumber(str(index))
                pad.SetSize(pcbnew.VECTOR2I(500_000, 500_000))
                pad.SetPosition(pcbnew.VECTOR2I(index * 1_000_000, 0))
                pad.SetLayerSet(pcbnew.LSET.FrontMask())
                pad.SetNet(net)
                footprint.Add(pad)
            board_path = root / "different.kicad_pcb"
            pcbnew.SaveBoard(str(board_path), board)
            original = board_path.read_bytes()
            contract = root / "contract.json"
            contract.write_text(
                json.dumps(
                    {
                        "terminals": {
                            "SUPPLY": [["J99", "1"]],
                            "RETURN": [["J99", "2"]],
                        },
                        "separations": [
                            {
                                "name": "supply_return",
                                "first": ["J99", "1"],
                                "second": ["J99", "2"],
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            result = self.run_module(
                "verification.audit_pcb_power_terminals",
                board_path,
                "--contract",
                contract,
                "--json",
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads(result.stdout)
            self.assertTrue(report["static_contract_passed"])
            self.assertTrue(report["domain_separation"]["supply_return"])
            self.assertIsNone(report["native_drc_open_edges_by_power_domain"])
            self.assertEqual(
                report["source_sha256"], hashlib.sha256(original).hexdigest()
            )
            self.assertEqual(board_path.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
