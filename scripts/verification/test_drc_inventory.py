"""test_drc_inventory.py: check that a capped width report is completed.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import re
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest import mock

import pcbnew

from pcb import drc_inventory
from pcb.drc_inventory import expand_width_report


class WidthReportTests(unittest.TestCase):
    """Tests with a stand-in for KiCad's check that reports three items at most."""

    LIMIT = 3

    def setUp(self):
        """Save a board of seven tracks and lower the reporting cap."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.board = Path(folder.name) / "board.kicad_pcb"
        board = pcbnew.BOARD()
        for index in range(7):
            track = pcbnew.PCB_TRACK(board)
            track.SetStart(pcbnew.VECTOR2I(0, index * 1_000_000))
            track.SetEnd(pcbnew.VECTOR2I(5_000_000, index * 1_000_000))
            track.SetWidth(100_000)
            board.Add(track)
        self.tracks = {item.m_Uuid.AsString() for item in board.GetTracks()}
        pcbnew.SaveBoard(str(self.board), board)
        limit = mock.patch.object(drc_inventory, "WIDTH_LIMIT", self.LIMIT)
        limit.start()
        self.addCleanup(limit.stop)
        self.checked = []

    def check(self, board, _output=None):
        """Report the first tracks outside the board's group, as KiCad would."""
        self.checked.append(board)
        text = board.read_text(encoding="utf-8")
        group = re.search(r"\(members ([^)]*)\)", text)
        excluded = set(re.findall(r'"([^"]+)"', group.group(1))) if group else set()
        left = sorted(self.tracks - excluded)[: self.LIMIT]
        return {"violations": [self.finding(track) for track in left]}

    @staticmethod
    def finding(track):
        """A width finding on one track."""
        return {"type": "track_width", "items": [{"uuid": track}]}

    def test_every_narrow_track_is_found_and_the_board_is_not_changed(self):
        before = self.board.read_bytes()
        other = {"type": "clearance", "items": []}
        report = self.check(self.board)
        report["violations"].insert(0, other)
        complete = expand_width_report(self.board, report, self.check)
        found = [
            item["items"][0]["uuid"]
            for item in complete["violations"]
            if item["type"] == "track_width"
        ]
        self.assertEqual(found, sorted(self.tracks))
        self.assertIn(other, complete["violations"])
        self.assertEqual(complete["width_inventory"]["passes"], 3)
        self.assertEqual(self.board.read_bytes(), before)
        self.assertNotIn(self.board, self.checked[1:])

    def test_a_report_below_the_cap_is_returned_unchecked(self):
        report = {"violations": [self.finding("a")] * (self.LIMIT - 1)}
        self.assertIs(expand_width_report(self.board, report, self.check), report)
        self.assertEqual(self.checked, [])

    def test_a_finding_that_cannot_be_excluded_stops_the_inventory(self):
        unknown = {"violations": [self.finding(str(uuid.uuid4()))] * self.LIMIT}
        with self.assertRaisesRegex(RuntimeError, "cannot identify"):
            expand_width_report(self.board, unknown, self.check)
        repeated = self.check(self.board)
        with self.assertRaisesRegex(RuntimeError, "already checked"):
            expand_width_report(self.board, repeated, lambda *_: repeated)


if __name__ == "__main__":
    unittest.main()
