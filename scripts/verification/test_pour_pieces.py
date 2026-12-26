"""test_pour_pieces.py: check pads that stand alone on their pieces of a pour.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import unittest

import pcbnew

from pcb.net_routing import batch
from pcb.net_routing.model import Budget, Limits
from pcb.net_routing.native import discover, load_board
from pcb.net_routing.pour_pieces import PourPieces
from verification import test_net_routing as nets
from verification.test_culprits import PouredBoardCase


class PourPiecesTests(PouredBoardCase):
    """Tests of the plated pad J9, which a track cuts off from the pour of GND."""

    def setUp(self):
        """Save the pad alone on its piece and read the board."""
        super().setUp()
        self.fence()
        self.board = load_board(self.source, refill_zones=True)

    def pad(self, part: str):
        """The pad of a part."""
        return next(iter(self.board.FindFootprintByReference(part).Pads()))

    def test_only_a_pad_whose_pieces_touch_nothing_else_is_alone(self):
        pieces = PourPieces(self.board, "GND")
        self.assertEqual(pieces.alone(self.pad("J9")), {pcbnew.F_Cu})
        self.assertEqual(pieces.alone(self.pad("J8")), set())

    def test_a_via_on_its_piece_ends_the_isolation_of_a_pad(self):
        self.saved(self.via("GND", (27, 5)))
        self.board = load_board(self.source, refill_zones=True)
        self.assertEqual(PourPieces(self.board, "GND").alone(self.pad("J9")), set())

    def test_a_pad_alone_on_its_piece_is_reached_on_the_layer_of_the_pour(self):
        self.plate("J7", "J8")
        self.board = load_board(self.source, refill_zones=True)
        at = self.pad("J9").m_Uuid.AsString()
        for layers, reached in (
            (("F.Cu", "B.Cu"), {"F.Cu"}),
            (("B.Cu",), {"B.Cu"}),
        ):
            with self.subTest(layers=layers):
                net = discover(self.board, "GND", layers, Budget(Limits())).net
                (island,) = (i for i in net.islands if at in i.pad_ids)
                self.assertEqual({site.layer for site in island.sites}, reached)

    def test_a_round_joins_a_pad_that_is_alone_on_its_piece(self):
        base = nets.NativeNetRoutingTests.config()
        request = {
            **base,
            "shared": {
                **base["shared"],
                "bounds_mm": [0, 0, 30, 8],
                "layers": ["F.Cu", "B.Cu"],
                "assume_zone_refill": True,
                "max_expansions": 40000,
            },
            "nets": [{"name": "GND"}],
        }
        result = batch.preview_round(self.folder, [request], workers=1)
        self.assertEqual(result["status"], "validated_preview", result)


if __name__ == "__main__":
    unittest.main()
