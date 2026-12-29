"""test_pcb_power_terminals.py: check the power terminal audit.

The power audit never reports missing DRC evidence as a clean result.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from verification import audit_pcb_power_terminals as power


class PowerAuditTests(unittest.TestCase):
    """Tests for the power terminal audit and its handling of missing evidence."""

    CONTRACT = {
        "terminals": {
            "LAMP_MINUS": [["J2", "1"], ["Q1", "5"]],
            "MOTOR_MINUS": [["J2", "2"]],
        },
        "separations": [
            {"name": "lamp_is_not_ground", "first": ["J2", "1"], "other_net": "GND"},
            {
                "name": "lamp_and_motor_are_distinct",
                "first": ["J2", "1"],
                "second": ["J2", "2"],
            },
        ],
    }

    def pads(self):
        """Return a dictionary from (reference, pin) to net that satisfies CONTRACT."""
        return {
            tuple(terminal): net
            for net, terminals in self.CONTRACT["terminals"].items()
            for terminal in terminals
        }

    def run_audit(self, pads, arguments=()):
        """Run the audit's main on a temporary board and CONTRACT and parse its JSON.

        Board loading and the pad map are replaced, so the audit sees the given pads.

        Inputs:
            pads: dictionary from (reference, pin) to net.
            arguments: extra command line arguments after --json.
        Outputs:
            A tuple (exit code, parsed JSON report).
        """
        output = io.StringIO()
        with (
            tempfile.TemporaryDirectory(prefix="power-board-test-") as directory,
            mock.patch.object(power.pcbnew, "LoadBoard", return_value=object()),
            mock.patch.object(power, "pad_map", return_value=pads),
            contextlib.redirect_stdout(output),
        ):
            board = Path(directory) / "board.kicad_pcb"
            board.write_text("saved board", encoding="utf-8")
            contract = Path(directory) / "contract.json"
            contract.write_text(json.dumps(self.CONTRACT), encoding="utf-8")
            code = power.main(
                [str(board), "--json", "--contract", str(contract), *arguments]
            )
        return code, json.loads(output.getvalue())

    def test_no_drc_report_is_unknown(self):
        code, data = self.run_audit(self.pads())
        self.assertEqual(code, 0)
        self.assertIsNone(data["native_drc_open_edges_by_power_domain"])
        self.assertEqual(data["drc_report_status"], "not supplied")

    def test_a_missing_pad_cannot_pass_separation(self):
        pads = self.pads()
        del pads[("J2", "1")]
        code, data = self.run_audit(pads)
        self.assertEqual(code, 2)
        self.assertEqual(
            data["domain_separation"],
            {"lamp_is_not_ground": False, "lamp_and_motor_are_distinct": False},
        )

    def test_an_audit_without_a_contract_says_what_is_missing(self):
        messages = io.StringIO()
        with (
            contextlib.redirect_stderr(messages),
            self.assertRaises(SystemExit) as stopped,
        ):
            power.main(["board.kicad_pcb"])
        self.assertEqual(stopped.exception.code, 2)
        self.assertIn("--contract", messages.getvalue().splitlines()[-1])

    def test_an_unreadable_contract_is_named_without_a_traceback(self):
        with tempfile.TemporaryDirectory() as folder:
            board = Path(folder) / "board.kicad_pcb"
            board.write_text("(kicad_pcb)", encoding="utf-8")
            contract = Path(folder) / "contract.json"
            for text, reason in (
                (None, "No such file"),
                ('{"terminals": {}}', "terminals and separations"),
            ):
                if text:
                    contract.write_text(text, encoding="utf-8")
                messages = io.StringIO()
                with (
                    self.subTest(text=text),
                    mock.patch.object(power.pcbnew, "LoadBoard", return_value=object()),
                    mock.patch.object(power, "pad_map", return_value={}),
                    contextlib.redirect_stderr(messages),
                    self.assertRaises(SystemExit) as stopped,
                ):
                    power.main([str(board), "--contract", str(contract)])
                self.assertEqual(stopped.exception.code, 2)
                self.assertIn(reason, messages.getvalue().splitlines()[-1])

    def test_supplied_report_is_counted_with_unverified_source(self):
        with tempfile.TemporaryDirectory(prefix="autopcb-power-test-") as td:
            report = Path(td) / "drc.json"
            report.write_text(
                json.dumps(
                    {
                        "unconnected_items": [
                            {"items": [{"description": "Pad [LAMP_MINUS]"}]}
                        ]
                    }
                )
            )
            code, data = self.run_audit(self.pads(), ["--drc-json", str(report)])
            self.assertEqual(code, 0)
            self.assertEqual(
                data["native_drc_open_edges_by_power_domain"],
                {"LAMP_MINUS": 1, "MOTOR_MINUS": 0},
            )
            self.assertEqual(
                data["drc_report_status"], "supplied; source-board match not verified"
            )

    def test_missing_drc_open_list_is_not_zero(self):
        with tempfile.TemporaryDirectory(prefix="autopcb-power-test-") as td:
            report = Path(td) / "drc.json"
            report.write_text("{}")
            with self.assertRaisesRegex(ValueError, "open connections are unknown"):
                power.drc_open_counts(report, {"GND"})

    def test_unclassifiable_drc_edge_is_not_reported_as_zero(self):
        with tempfile.TemporaryDirectory(prefix="power-drc-test-") as directory:
            report = Path(directory) / "drc.json"
            report.write_text(
                json.dumps(
                    {"unconnected_items": [{"items": [{"description": "Pad 1"}]}]}
                ),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "unclassified"):
                power.drc_open_counts(report, {"GND"})


if __name__ == "__main__":
    unittest.main()
