"""test_culprits.py: check which nets a failed native check of a round points at.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import tempfile
import unittest
import uuid
from pathlib import Path
from unittest import mock

import pcbnew

from core.kicad_campaign import CampaignPlanner
from pcb.move_scope import MoveScope
from pcb.net_routing import batch
from pcb.net_routing.culprits import Culprits
from pcb.net_routing.native import Snapshot
from pcb.route_optimizer import mm
from verification import test_autoroute_batch as batches
from verification import test_net_routing as nets


class PouredBoardCase(unittest.TestCase):
    """A 30 mm by 8 mm board whose GND pour joins pads J7 and J8."""

    # Goes around J8, which leaves the pour no way to J7.
    LOOP = (
        (20, 2),
        (18.65, 0.65),
        (14.65, 0.65),
        (14, 1.3),
        (14, 6.7),
        (14.65, 7.35),
        (23.65, 7.35),
        (26, 5),
    )
    DIRECT = ((2, 2), (5, 5), (8, 5))

    def setUp(self):
        """Save the board with its pour, beside its project and schematic."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.source = batches.CombinedBatchTests().project(self.folder)
        board = pcbnew.LoadBoard(str(self.source))
        for name in ("GND", "THIRD"):
            board.Add(pcbnew.NETINFO_ITEM(board, name))
        for part, at in (("J7", (12, 4)), ("J8", (17, 4))):
            nets.NativeNetRoutingTests.add_pad(board, part, at, net_name="GND")
        pour = pcbnew.ZONE(board)
        pour.SetLayer(pcbnew.F_Cu)
        pour.SetNet(board.FindNet("GND"))
        pour.AddPolygon(
            pcbnew.VECTOR_VECTOR2I(
                [
                    pcbnew.VECTOR2I(mm(x), mm(y))
                    for x, y in ((0, 0), (30, 0), (30, 8), (0, 8))
                ]
            )
        )
        board.Add(pour)
        pcbnew.ZONE_FILLER(board).Fill(board.Zones())
        pcbnew.SaveBoard(str(self.source), board)

    @staticmethod
    def tracks(name: str, corners) -> list[dict]:
        """The changes that add a net's track on the front copper.

        Inputs:
            name: net name.
            corners: corners of the track in mm.
        """
        return [
            {
                "document": "pcb",
                "target": {"kind": "root"},
                "op": "insert",
                "path": [],
                "expression": f"(segment (start {first[0]} {first[1]})"
                f' (end {last[0]} {last[1]}) (width 0.2) (layer "F.Cu")'
                f' (net "{name}") (uuid "{uuid.uuid4()}"))',
            }
            for first, last in zip(corners, corners[1:])
        ]

    def proposal(self, paths: dict) -> dict:
        """The planner's result for tracks that join the pads of some nets.

        Inputs:
            paths: corners in mm of the track of each net, in routing order.
        """
        return {
            "order": list(paths),
            "scope": "whole_net",
            "route_contracts": [
                {
                    "net": name,
                    "start": [mm(value) for value in corners[0]],
                    "start_layer": "F.Cu",
                    "end": [mm(value) for value in corners[-1]],
                    "end_layer": "F.Cu",
                }
                for name, corners in paths.items()
            ],
            "unvalidated_campaign_changes": [
                change
                for name, corners in paths.items()
                for change in self.tracks(name, corners)
            ],
        }


class CulpritTests(PouredBoardCase):
    """Tests of the nets that a failed check points at."""

    NOTHING = {
        "new_style_nets": [],
        "new_violations": [],
        "broken_existing_connections": [],
    }

    def route(self, **paths) -> Culprits:
        """The search over the board with new tracks, given by the corners of each net."""
        changes = [c for name, path in paths.items() for c in self.tracks(name, path)]
        candidate = self.folder / "candidate" / self.source.name
        candidate.parent.mkdir()
        candidate.write_bytes(CampaignPlanner(self.folder).plan("pcb", changes).after)
        return Culprits(self.source, candidate)

    def test_only_the_net_that_cuts_a_pour_has_to_go(self):
        broken = {**self.NOTHING, "broken_existing_connections": [{"net": "GND"}]}
        culprits = self.route(SIGNAL=self.DIRECT, OTHER=self.LOOP)
        for names in (("SIGNAL", "OTHER"), ("OTHER", "SIGNAL")):
            self.assertEqual(culprits(names, broken), set())
            self.assertEqual(culprits.cutting(names), {"OTHER"})

    def test_one_of_two_nets_that_cut_a_pour_together_stays(self):
        culprits = self.route(
            OTHER=((14, 0.65), (14, 4)), THIRD=((14.4, 3.5), (14.4, 7.35))
        )
        for names in (("OTHER", "THIRD"), ("THIRD", "OTHER")):
            self.assertEqual(culprits.cutting(names), {names[-1]})

    def test_a_finding_on_new_copper_names_the_net_routed_last(self):
        culprits = self.route(SIGNAL=self.DIRECT, OTHER=self.LOOP)
        items = [{"uuid": identifier} for identifier in culprits.nets]
        found = {**self.NOTHING, "new_violations": [{"type": "x", "items": items}]}
        self.assertEqual(culprits(("SIGNAL", "OTHER"), found), {"OTHER"})
        self.assertEqual(culprits(("OTHER", "SIGNAL"), found), {"SIGNAL"})
        found["new_violations"][0]["items"] = [{"uuid": "a part of the saved board"}]
        self.assertEqual(culprits(("SIGNAL", "OTHER"), found), set())

    def test_a_pad_short_of_spokes_names_the_nearest_other_net(self):
        culprits = self.route(
            GND=((17, 4), (18, 4)), SIGNAL=self.DIRECT, OTHER=self.LOOP
        )
        pads = {
            pad.GetParentFootprint().GetReference(): pad.m_Uuid.AsString()
            for pad in culprits.original.GetPads()
        }
        for part, nearest in (("J8", "OTHER"), ("J3", "GND")):
            starved = {"type": "starved_thermal", "items": [{"uuid": pads[part]}]}
            with self.subTest(part=part):
                self.assertEqual(
                    culprits(
                        ("GND", "SIGNAL", "OTHER"),
                        {**self.NOTHING, "new_violations": [starved]},
                    ),
                    {nearest},
                )

    def salvage(self, **paths) -> tuple[tuple[str, ...], dict | None, int]:
        """Check a round that proposes tracks and leave out nets until it passes.

        Inputs:
            paths: corners in mm of the track of each net, in routing order.
        Outputs:
            The nets kept, the evidence for them and the number of further checks.
        """
        with Snapshot(self.source) as snapshot:
            copper = batch.BatchCopper(snapshot, [self.proposal(paths)], MoveScope())
            evidence = copper.evidence(copper.names)
            self.assertEqual(evidence["status"], "rejected")
            self.assertEqual(evidence["new_violations"], [])
            with mock.patch.object(
                batch, "validate_routes", side_effect=batch.validate_routes
            ) as checked:
                return *copper.salvage(evidence), checked.call_count

    def test_a_round_that_cuts_a_pour_keeps_the_other_nets_with_one_more_check(self):
        names, evidence, checks = self.salvage(SIGNAL=self.DIRECT, OTHER=self.LOOP)
        self.assertEqual((names, checks), (("SIGNAL",), 1))
        self.assertEqual(evidence["status"], "no_new_drc_violations")

    def test_a_round_whose_nets_all_have_to_go_keeps_none(self):
        self.assertEqual(self.salvage(OTHER=self.LOOP), ((), None, 0))

    def test_style_issues_name_their_nets(self):
        culprits = self.route(SIGNAL=self.DIRECT, OTHER=self.LOOP)
        found = {**self.NOTHING, "new_style_nets": ["SIGNAL", "a saved net"]}
        self.assertEqual(culprits(("SIGNAL", "OTHER"), found), {"SIGNAL"})


if __name__ == "__main__":
    unittest.main()
