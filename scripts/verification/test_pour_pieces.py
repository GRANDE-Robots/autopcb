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
from pcb.route_optimizer import mm
from verification import test_net_routing as nets
from verification.test_culprits import PouredBoardCase


class PourPiecesTests(PouredBoardCase):
    """Tests of the plated pad J9, which a track cuts off from the pour of GND."""

    def setUp(self):
        """Read the board with the pad alone on its piece."""
        super().setUp()
        self.empty = self.source.read_bytes()
        self.fenced()

    def fenced(self, *fence) -> None:
        """Save and read the board anew.

        Inputs:
            fence: as for PouredBoardCase.fence.
        """
        self.source.write_bytes(self.empty)
        self.fence(*fence)
        self.board = load_board(self.source, refill_zones=True)

    def sites(self, *layers: str, via: float = 0.6) -> set[str]:
        """The layers on which a round over some layers reaches the pad.

        Inputs:
            layers: the layers that the round may use.
            via: diameter in mm of its vias, which keep 0.2 mm clear.
        """
        net = discover(
            self.board,
            "GND",
            layers,
            Budget(Limits()),
            include_zone_access=True,
            zone_via_margin=round((via / 2 + 0.2) * 1e6),
        ).net
        at = self.pad("J9").m_Uuid.AsString()
        (island,) = (i for i in net.islands if at in i.pad_ids)
        return {site.layer for site in island.sites}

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
        self.assertEqual(self.sites("F.Cu", "B.Cu"), {"F.Cu"})
        self.assertEqual(self.sites("B.Cu"), {"B.Cu"})

    def test_a_piece_without_room_for_a_via_leaves_the_other_layers_open(self):
        self.assertEqual(self.sites("F.Cu", "B.Cu", via=2.6), {"F.Cu", "B.Cu"})

    def test_a_piece_too_small_for_a_via_beside_its_pad_leaves_the_other_layers_open(
        self,
    ):
        self.source.write_bytes(self.empty)
        self.plate("J7", "J8")
        board = pcbnew.LoadBoard(str(self.source))
        for pour in board.Zones():
            pour.SetLocalClearance(mm(0.2))
            pour.SetThermalReliefGap(mm(0.2))
        pcbnew.SaveBoard(str(self.source), board)
        self.empty = self.source.read_bytes()
        self.fenced(1.3)
        self.assertEqual(self.sites("F.Cu", "B.Cu"), {"F.Cu", "B.Cu"})
        self.assertEqual(self.round()["status"], "validated_preview")

    def test_copper_on_another_layer_takes_the_room_of_a_via(self):
        self.plate("J7", "J8")
        # They leave a lane for a track from J8, and no place for a via beside J9.
        around = ((18.4, 0.55), (24.9, 0.55), (25.2, 0.85), (27.05, 0.85), (27.05, 0))
        self.saved(
            *(
                track
                for side in (-1, 1)
                for corners in (around, ((18.4, 1.4), (27.6, 1.4)))
                for track in self.tracks(
                    "THIRD", [(x, 4 + side * y) for x, y in corners], "B.Cu"
                )
            )
        )
        self.board = load_board(self.source, refill_zones=True)
        self.assertEqual(self.sites("F.Cu", "B.Cu"), {"F.Cu", "B.Cu"})
        self.assertEqual(self.round()["status"], "validated_preview")

    def test_a_pad_without_spokes_is_reached_on_every_layer(self):
        self.fenced(1.05, pcbnew.ZONE_CONNECTION_FULL)
        self.assertEqual(PourPieces(self.board, "GND").alone(self.pad("J9")), set())
        self.assertEqual(self.sites("F.Cu", "B.Cu"), {"F.Cu", "B.Cu"})
        self.assertEqual(self.round()["status"], "validated_preview")

    def test_a_round_joins_a_pad_that_is_alone_on_its_piece(self):
        self.assertEqual(self.round()["status"], "validated_preview")

    def round(self) -> dict:
        """Route the net of the pour on both layers and check it natively."""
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
        return batch.preview_round(self.folder, [request], workers=1)


if __name__ == "__main__":
    unittest.main()
