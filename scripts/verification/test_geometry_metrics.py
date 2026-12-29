"""test_geometry_metrics.py: check the routing geometry measured from a KiCad board.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import unittest

import pcbnew

from review.geometry_metrics import measure_board


class GeometryMetricsTests(unittest.TestCase):
    """Tests of the track length, via count and joint count of a board."""

    def test_real_kicad_tracks_and_via(self):
        board = pcbnew.BOARD()
        for a, z in (((0, 0), (1, 0)), ((1, 0), (2, 1))):
            trace = pcbnew.PCB_TRACK(board)
            trace.SetStart(pcbnew.VECTOR2I(*(pcbnew.FromMM(n) for n in a)))
            trace.SetEnd(pcbnew.VECTOR2I(*(pcbnew.FromMM(n) for n in z)))
            trace.SetLayer(pcbnew.B_Cu)
            trace.SetWidth(pcbnew.FromMM(0.25))
            board.Add(trace)
        via = pcbnew.PCB_VIA(board)
        via.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(9), pcbnew.FromMM(9)))
        board.Add(via)
        measured = measure_board(board)
        self.assertAlmostEqual(measured.track_length_mm, 2.414214, places=6)
        self.assertEqual(measured.via_count, 1)
        self.assertEqual(measured.degree_two_joints, 1)


if __name__ == "__main__":
    unittest.main()
