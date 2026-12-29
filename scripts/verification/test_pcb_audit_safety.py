"""test_pcb_audit_safety.py: tests of PCB audit safety.

The routing audit measures tracks, arcs and vias and never changes the board.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import pcbnew


class PcbAuditSafetyTests(unittest.TestCase):
    """Tests what the routing audit measures and that it leaves the board as it is."""

    def board(self, folder: Path) -> Path:
        """Save an empty board ``v4.1.kicad_pcb`` in a folder that is created if needed.

        Outputs:
            Path of the saved board.
        """
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "v4.1.kicad_pcb"
        pcbnew.SaveBoard(str(path), pcbnew.BOARD())
        return path

    def run_module(self, module, *arguments):
        """Run a Python module in a subprocess with the given arguments.

        Outputs:
            The completed process with its text output captured.
        """
        return subprocess.run(
            [sys.executable, "-B", "-m", module, *map(str, arguments)],
            text=True,
            capture_output=True,
        )

    def test_routing_metrics_report_length_joints_and_vias_without_writes(self):
        with tempfile.TemporaryDirectory(prefix="autopcb-audit-test-") as directory:
            board_path = self.board(Path(directory) / "project")
            board = pcbnew.LoadBoard(str(board_path))
            for start, end in (
                ((0, 0), (1_000_000, 0)),
                ((1_000_000, 0), (2_000_000, 0)),
            ):
                track = pcbnew.PCB_TRACK(board)
                track.SetStart(pcbnew.VECTOR2I(*start))
                track.SetEnd(pcbnew.VECTOR2I(*end))
                track.SetLayer(pcbnew.F_Cu)
                track.SetWidth(250_000)
                board.Add(track)
            via = pcbnew.PCB_VIA(board)
            via.SetPosition(pcbnew.VECTOR2I(5_000_000, 5_000_000))
            via.SetWidth(600_000)
            via.SetDrill(300_000)
            board.Add(via)
            pcbnew.SaveBoard(str(board_path), board)
            original = board_path.read_bytes()
            result = self.run_module(
                "verification.audit_pcb_routing_style", board_path, "--json"
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual(report["metrics"]["track_segments"], 2)
            self.assertAlmostEqual(report["metrics"]["track_length_mm"], 2.0)
            self.assertEqual(report["metrics"]["vias"], 1)
            self.assertEqual(len(report["collinear_merge_candidates"]), 1)
            self.assertEqual(board_path.read_bytes(), original)
            self.assertEqual(list(board_path.parent.glob("*.json")), [])

    def test_routing_does_not_treat_arc_chords_as_straight_segments(self):
        with tempfile.TemporaryDirectory(prefix="autopcb-audit-test-") as directory:
            board_path = self.board(Path(directory) / "project")
            board = pcbnew.LoadBoard(str(board_path))
            arc = pcbnew.PCB_ARC(board)
            arc.SetStart(pcbnew.VECTOR2I(0, 0))
            arc.SetMid(pcbnew.VECTOR2I(1_000_000, 1_000_000))
            arc.SetEnd(pcbnew.VECTOR2I(3_000_000, 2_000_000))
            arc.SetWidth(250_000)
            arc.SetLayer(pcbnew.F_Cu)
            board.Add(arc)
            pcbnew.SaveBoard(str(board_path), board)
            result = self.run_module(
                "verification.audit_pcb_routing_style", board_path, "--json"
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual(report["metrics"]["arc_segments"], 1)
            self.assertEqual(report["metrics"]["straight_segments"], 0)
            self.assertGreater(report["metrics"]["track_length_mm"], 3.6)
            self.assertEqual(report["non_45_segments"], [])

    def test_routing_report_cannot_overwrite_the_board(self):
        with tempfile.TemporaryDirectory(prefix="autopcb-audit-test-") as directory:
            board = self.board(Path(directory) / "project")
            original = board.read_bytes()
            result = self.run_module(
                "verification.audit_pcb_routing_style", board, "--out", board
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(board.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
