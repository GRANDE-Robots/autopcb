"""test_copper_clearance.py: check the clearance screens of proposed copper.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import unittest

import pcbnew

from pcb.board_copper import Trace
from pcb.copper_clearance import (
    native_shortcut_obstacles,
    shortcut_clearance_checker,
)


class CopperClearanceTests(unittest.TestCase):
    """Checks which existing copper and holes a proposed track must avoid."""

    def test_shortcut_screen_respects_layers_and_same_net_contacts(self):
        from pcb.grid.obstacle import Obstacle
        from pcb.grid.points import Point

        obstacles = (
            Obstacle(
                Point(400_000, -100_000), Point(600_000, 100_000), ("F.Cu",), "B", "pad"
            ),
            Obstacle(
                Point(400_000, -100_000),
                Point(600_000, 100_000),
                ("B.Cu",),
                "A",
                "copper",
            ),
        )
        check = shortcut_clearance_checker(obstacles)
        top = Trace("A", "F.Cu", 200_000, (0, 0), (1_000_000, 0))
        bottom = Trace("A", "B.Cu", 200_000, (0, 0), (1_000_000, 0))
        self.assertFalse(check((top,)))
        self.assertTrue(check((bottom,)))

    def test_native_shortcut_screen_covers_drilled_holes_on_all_copper_layers(self):
        board = pcbnew.BOARD()
        board.SetCopperLayerCount(4)
        footprint = pcbnew.FOOTPRINT(board)
        pad = pcbnew.PAD(footprint)
        pad.SetAttribute(pcbnew.PAD_ATTRIB_NPTH)
        pad.SetShape(pcbnew.PAD_SHAPE_CIRCLE)
        pad.SetLayerSet(pcbnew.LSET.AllCuMask())
        pad.SetSize(pcbnew.VECTOR2I(800_000, 800_000))
        pad.SetDrillSize(pcbnew.VECTOR2I(800_000, 800_000))
        pad.SetPosition(pcbnew.VECTOR2I(500_000, 0))
        footprint.Add(pad)
        board.Add(footprint)
        check = shortcut_clearance_checker(native_shortcut_obstacles(board))
        for layer in ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu"):
            with self.subTest(layer=layer):
                self.assertFalse(
                    check((Trace("A", layer, 200_000, (0, 0), (1_000_000, 0)),))
                )


if __name__ == "__main__":
    unittest.main()
