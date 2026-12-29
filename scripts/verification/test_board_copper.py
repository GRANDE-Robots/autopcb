"""test_board_copper.py: check the copper read from a saved board.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import tempfile
import unittest
from pathlib import Path


class BoardCopperTests(unittest.TestCase):
    """Checks which copper can be planned and which can only be compared."""

    def test_arcs_and_special_vias_can_be_compared_but_not_routed(self):
        import pcbnew
        from pcb.board_copper import FixedCopper, read_copper
        from pcb.route_optimizer import mm
        from verification.test_route_optimizer import RouteOptimizerTests

        with tempfile.TemporaryDirectory() as folder:
            source = RouteOptimizerTests.make_board(Path(folder))
            board = pcbnew.LoadBoard(str(source))
            arc = pcbnew.PCB_ARC(board)
            arc.SetStart(pcbnew.VECTOR2I(mm(3), mm(6)))
            arc.SetMid(pcbnew.VECTOR2I(mm(4), mm(7)))
            arc.SetEnd(pcbnew.VECTOR2I(mm(5), mm(6)))
            arc.SetWidth(mm(0.2))
            via = pcbnew.PCB_VIA(board)
            via.SetViaType(pcbnew.VIATYPE_BLIND)
            via.SetPosition(pcbnew.VECTOR2I(mm(3), mm(6)))
            via.SetWidth(mm(0.6))
            via.SetDrill(mm(0.3))
            for item in (arc, via):
                item.SetNetCode(board.FindNet("SIGNAL").GetNetCode())
                board.Add(item)
            pcbnew.SaveBoard(str(source), board)
            with self.assertRaises(ValueError):
                read_copper(source)
            copper = read_copper(source, compare=True)
            self.assertEqual([type(item) for item in copper], [FixedCopper] * 2)
            self.assertEqual(copper, read_copper(source, compare=True))
            for change in (
                lambda: arc.SetMid(pcbnew.VECTOR2I(mm(4), mm(6.5))),
                lambda: via.SetDrill(mm(0.2)),
            ):
                change()
                pcbnew.SaveBoard(str(source), board)
                changed = read_copper(source, compare=True)
                self.assertNotEqual(set(copper), set(changed))
                copper = changed


if __name__ == "__main__":
    unittest.main()
