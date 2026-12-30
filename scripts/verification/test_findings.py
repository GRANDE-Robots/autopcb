"""test_findings.py: check the list of findings that the desktop shows.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from datetime import datetime
import unittest

from autopcb.findings import Finding, LastCheck, VerificationFindings


class LastCheckTests(unittest.TestCase):
    """Tests of the age of a verdict."""

    def test_a_verdict_tells_its_age_and_whether_it_is_of_the_board_on_screen(self):
        check = LastCheck("Not checked yet")
        self.assertEqual(check(), "Not checked yet")
        self.assertEqual(check(running=True), "Checking…")
        native = {"findings": [], "open_connections": 0, "passed": True}
        report = {"native": native, "inputs": {"amp.kicad_pcb": "1"}}
        check.found(report, datetime(2026, 12, 30, 11, 5))
        told = "KiCad's checks pass · checked 2026-12-30 11:05"
        self.assertEqual((check(), check.newer), (told, False))
        self.assertEqual(
            check(running=True), "Checking… The list is that of 2026-12-30 11:05."
        )
        check.loaded = {"amp.kicad_pcb": "2"}
        self.assertTrue(check.newer)
        self.assertEqual(check(), f"{told} · The files have changed since this check")
        check.loaded = {"amp.kicad_pcb": "1"}
        self.assertEqual((check(), check.newer), (told, False))


class VerificationFindingsTests(unittest.TestCase):
    """Tests of the grouped findings of a verification report."""

    @staticmethod
    def finding(check, description, severity, *places):
        """A finding of KiCad's checks at some (x, y) places in mm."""
        return {
            "check": check,
            "description": description,
            "severity": severity,
            "positions_mm": [{"x": x, "y": y} for x, y in places],
        }

    def report(self, *findings, opens=0, **more):
        """A verification report with some findings of KiCad's checks."""
        native = {
            "findings": list(findings),
            "open_connections": opens,
            "passed": not findings,
        }
        return {"native": native, **more}

    def test_one_message_at_many_places_is_one_row_and_errors_come_first(self):
        report = self.report(
            self.finding("violations", "Text too small", "warning", (1, 2)),
            self.finding("violations", "Text too small", "warning", (3, 4)),
            self.finding("erc", "Pin not driven", "error", (5, 6)),
            self.finding("unconnected_items", "Missing connection", "error", (7, 8)),
            opens=1,
        )
        found = VerificationFindings(report)
        self.assertEqual(
            [(row.check, row.places, row.on_board) for row in found.rows()],
            [
                ("Schematic", [("", (5, 6))], False),
                ("Open connection", [("", (7, 8))], True),
                ("Board", [("", (1, 2)), ("", (3, 4))], True),
            ],
        )
        self.assertEqual(
            found.summary(), "1 open connection · 1 other error · 2 warnings"
        )

    def test_a_row_says_how_serious_it_is(self):
        self.assertEqual(
            [
                Finding(check, "", severity).label
                for check, severity in (
                    ("Board", "error"),
                    ("Schematic", "warning"),
                    ("Board", "blocked"),
                    ("Return path", "review"),
                )
            ],
            [
                "Error · Board",
                "Warning · Schematic",
                "Switched off · Board",
                "Review · Return path",
            ],
        )

    def test_only_open_connections_make_the_errors_other_ones(self):
        report = self.report(self.finding("erc", "Pin not driven", "error", (5, 6)))
        self.assertEqual(
            VerificationFindings(report).summary(), "0 open connections · 1 error"
        )
        report = self.report(
            self.finding("violations", "Text too small", "warning", (1, 2)),
            electrical_review_blocker="No review",
        )
        found = VerificationFindings(report)
        self.assertEqual(
            found.summary(),
            "0 open connections · 0 errors · 1 warning · 1 point to review",
        )
        self.assertEqual([row.severity for row in found.rows()], ["warning", "review"])

    def test_a_board_that_passes_may_still_need_a_review(self):
        screen = {
            "blockers": [],
            "findings": [
                {
                    "type": "sampled_reference_gap",
                    "net": "USB_D+",
                    "signal_layer": "F.Cu",
                    "reference_layer": "B.Cu",
                    "gap_spans": [
                        {
                            "position_mm": {"x": 1, "y": 2},
                            "endpoint_pads": [{"reference": "J1", "pad": "A6"}],
                        }
                    ],
                }
            ],
        }
        blocker = "A person has to review the circuit."
        found = VerificationFindings(
            self.report(reference_screen=screen, electrical_review_blocker=blocker)
        )
        self.assertEqual(found.summary(), "KiCad's checks pass · 2 points to review")
        gap, review = found.rows()
        self.assertEqual(gap.message, "USB_D+ on F.Cu · Gap on B.Cu at J1.A6")
        self.assertEqual(gap.places, [("", (1, 2))])
        self.assertEqual((review.message, review.places), (blocker, [("", None)]))


if __name__ == "__main__":
    unittest.main()
