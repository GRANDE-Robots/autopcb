"""test_pair_tracks.py: check which routed nets are reported as an uncoupled pair.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import unittest

from pcb.pair_tracks import pair_tracks


class PairTracksTests(unittest.TestCase):
    """What the names and the new tracks of a board tell about its pairs."""

    @staticmethod
    def board(*nets, kind="segment") -> bytes:
        """A board with one track for each net; its UUID is made of the net's name."""
        tracks = "".join(
            f'({kind} (start 0 0) (end 1 1) (net "{net}") (uuid "u{net}"))'
            for net in nets
        )
        return f"(kicad_pcb (version 20260206) {tracks})".encode()

    def test_names_of_a_pair_are_known_by_their_signs(self):
        for nets in (
            ("/USB_D+", "/USB_D-"),
            ("USB_DP", "USB_DN"),
            ("USB_DP", "USB_DM"),
            ("usb_dp", "usb_dm"),
            ("TX+_1", "TX-_1"),
            ("CLK_P2", "CLK_N2"),
        ):
            with self.subTest(nets=nets):
                routed = self.board("GND", *nets)
                self.assertEqual(pair_tracks(self.board(), routed), [list(nets)])

    def test_nets_without_a_mate_are_no_pair(self):
        for nets in (("STEP", "SCL"), ("A+", "B-"), ("P1", "N2"), ("CANH", "CANL")):
            with self.subTest(nets=nets):
                self.assertEqual(pair_tracks(self.board(), self.board(*nets)), [])

    def test_a_pair_drawn_before_is_not_reported(self):
        routed = self.board("D+", "D-", "SCL")
        self.assertEqual(pair_tracks(self.board("D+", "D-"), routed), [])
        self.assertEqual(pair_tracks(self.board("D+"), routed), [["D+", "D-"]])

    def test_a_pair_drawn_side_by_side_is_not_reported(self):
        routed = self.board("D+", "D-", "A+", "A-")
        found = pair_tracks(self.board(), routed, {"D+", "D-"})
        self.assertEqual(found, [["A+", "A-"]])

    def test_arcs_count_as_tracks(self):
        routed = self.board("D+", "D-", kind="arc")
        self.assertEqual(pair_tracks(self.board(), routed), [["D+", "D-"]])


if __name__ == "__main__":
    unittest.main()
