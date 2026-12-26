"""test_culprits.py: check which new tracks a failed native check of a round points at.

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
from pcb.net_routing.mend import added
from pcb.net_routing.culprits import Culprits, SavedIslands
from pcb.net_routing.native import Snapshot, load_board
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

    def pads(self, *pads, connection=None) -> None:
        """Save more pads on the board and fill its pours again.

        Inputs:
            pads: reference, position in mm and net name of each.
            connection: how a pour joins them, when not as usual.
        """
        board = pcbnew.LoadBoard(str(self.source))
        for part, at, name in pads:
            if board.FindNet(name) is None:
                board.Add(pcbnew.NETINFO_ITEM(board, name))
            added_part = nets.NativeNetRoutingTests.add_pad(
                board, part, at, net_name=name
            )
            if connection is not None:
                for pad in added_part.Pads():
                    pad.SetLocalZoneConnection(connection)
        pcbnew.ZONE_FILLER(board).Fill(board.Zones())
        pcbnew.SaveBoard(str(self.source), board)

    def fence(self, reach: float = 2, connection=None) -> None:
        """Save the plated pad J9 of GND alone on a piece of the pour.

        A track of THIRD around it cuts the piece off.

        Inputs:
            reach: distance in mm from the middle of the pad to the track.
            connection: how the pour joins the pad, when not as usual.
        """
        self.pads(("J9", (26, 4), "GND"), connection=connection)
        self.plate("J9")
        corners = ((-1, -1), (1, -1), (1, 1), (-1, 1), (-1, -1))
        self.saved_tracks(
            "THIRD", [(26 + reach * x, 4 + reach * y) for x, y in corners]
        )

    def pour_on(self, layer: int) -> None:
        """Save a copy of the pour on another copper layer."""
        board = pcbnew.LoadBoard(str(self.source))
        pour = pcbnew.ZONE(next(iter(board.Zones())))
        pour.ResetUuid()
        pour.SetLayer(layer)
        board.Add(pour)
        pcbnew.ZONE_FILLER(board).Fill(board.Zones())
        pcbnew.SaveBoard(str(self.source), board)

    def plate(self, *parts: str) -> None:
        """Save the pads of some parts as plated ones of 1 mm with a 0.5 mm hole."""
        board = pcbnew.LoadBoard(str(self.source))
        for part in parts:
            for pad in board.FindFootprintByReference(part).Pads():
                pad.SetAttribute(pcbnew.PAD_ATTRIB_PTH)
                pad.SetLayerSet(pcbnew.PAD.PTHMask())
                pad.SetSize(pcbnew.VECTOR2I(mm(1), mm(1)))
                pad.SetDrillSize(pcbnew.VECTOR2I(mm(0.5), mm(0.5)))
        pcbnew.SaveBoard(str(self.source), board)

    @staticmethod
    def insertion(name: str, item: str) -> dict:
        """The change that adds a track or via.

        Inputs:
            name: net name.
            item: its KiCad expression without the net, the UUID and the last bracket.
        """
        return {
            "document": "pcb",
            "target": {"kind": "root"},
            "op": "insert",
            "path": [],
            "expression": f'{item} (net "{name}") (uuid "{uuid.uuid4()}"))',
        }

    @staticmethod
    def tracks(name: str, corners, layer: str = "F.Cu") -> list[dict]:
        """The changes that add a net's track.

        Inputs:
            name: net name.
            corners: corners of the track in mm.
            layer: its copper layer.
        """
        return [
            PouredBoardCase.insertion(
                name,
                f"(segment (start {first[0]} {first[1]}) (end {last[0]} {last[1]})"
                f' (width 0.2) (layer "{layer}")',
            )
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

    @staticmethod
    def via(name: str, at) -> dict:
        """The change that adds a via through a two-layer board at a place in mm."""
        return PouredBoardCase.insertion(
            name,
            f'(via (at {at[0]} {at[1]}) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu")',
        )

    def saved(self, *changes: dict) -> list[str]:
        """Save tracks and vias on the board and return their UUIDs."""
        plan = CampaignPlanner(self.folder).plan("pcb", list(changes))
        self.source.write_bytes(plan.after)
        return list(added(changes))

    def saved_tracks(self, name: str, corners) -> list[str]:
        """Save tracks on the board and return their UUIDs."""
        return self.saved(*self.tracks(name, corners))

    @staticmethod
    def removal(track: str) -> dict:
        """The change that removes a saved track.

        Inputs:
            track: its UUID.
        """
        return {
            "document": "pcb",
            "target": {"kind": "segment", "uuid": track},
            "op": "remove",
            "path": [],
        }


class CulpritTests(PouredBoardCase):
    """Tests of the tracks that a failed check points at."""

    NOTHING = {
        "new_style_tracks": [],
        "new_violations": [],
        "broken_existing_connections": [],
    }

    def route(self, **paths) -> Culprits:
        """The search over the board with new tracks, given by the corners of each net."""
        changes = [c for name, path in paths.items() for c in self.tracks(name, path)]
        return self.search(changes, *paths)

    def search(self, changes: list[dict], *names: str) -> Culprits:
        """The search over the board with some changes to the copper of some nets."""
        candidate = self.folder / "candidate" / self.source.name
        candidate.parent.mkdir()
        candidate.write_bytes(CampaignPlanner(self.folder).plan("pcb", changes).after)
        return Culprits(self.source, candidate, names)

    @staticmethod
    def of(culprits: Culprits, *names: str) -> tuple:
        """The branches of some nets, those of the first net first."""
        return tuple(b for name in names for b in culprits.nets[name].branches)

    @staticmethod
    def nets(branches) -> set[str]:
        """The nets of some branches."""
        return {branch.net for branch in branches}

    def test_only_the_net_that_cuts_a_pour_has_to_go(self):
        broken = {**self.NOTHING, "broken_existing_connections": [{"net": "GND"}]}
        culprits = self.route(SIGNAL=self.DIRECT, OTHER=self.LOOP)
        for names in (("SIGNAL", "OTHER"), ("OTHER", "SIGNAL")):
            branches = self.of(culprits, *names)
            self.assertEqual(culprits(branches, broken), set())
            self.assertEqual(self.nets(culprits.cutting(branches)), {"OTHER"})

    def test_one_of_two_nets_that_cut_a_pour_together_stays(self):
        culprits = self.route(
            OTHER=((14, 0.65), (14, 4)), THIRD=((14.4, 3.5), (14.4, 7.35))
        )
        for names in (("OTHER", "THIRD"), ("THIRD", "OTHER")):
            cutting = culprits.cutting(self.of(culprits, *names))
            self.assertEqual(self.nets(cutting), {names[-1]})

    def test_a_cut_through_a_pour_that_joined_nothing_drops_no_branch(self):
        board = pcbnew.LoadBoard(str(self.source))
        next(iter(board.Zones())).SetLayer(pcbnew.B_Cu)
        pcbnew.SaveBoard(str(self.source), board)
        self.pads(("J9", (12, 1), "GND"), ("J10", (17, 1), "GND"))
        changes = self.tracks("THIRD", ((14.5, 0.3), (14.5, 7.7)), "B.Cu")
        for pad, via in ((12, 11), (17, 18)):
            for y in (4, 1):
                changes += self.tracks("GND", ((pad, y), (via, y)))
                changes.append(self.via("GND", (via, y)))
            changes += self.tracks("GND", ((via, 4), (via, 1)), "B.Cu")
        culprits = self.search(changes, "GND", "THIRD")
        self.assertEqual(culprits.cutting(culprits.branches), set())

    def test_a_finding_on_new_copper_names_the_net_routed_last(self):
        culprits = self.route(SIGNAL=self.DIRECT, OTHER=self.LOOP)
        items = [{"uuid": identifier} for identifier in culprits.copper]
        found = {**self.NOTHING, "new_violations": [{"type": "x", "items": items}]}
        for names in (("SIGNAL", "OTHER"), ("OTHER", "SIGNAL")):
            faulty = culprits(self.of(culprits, *names), found)
            self.assertEqual(self.nets(faulty), {names[-1]})
        found["new_violations"][0]["items"] = [{"uuid": "a part of the saved board"}]
        self.assertEqual(culprits(culprits.branches, found), set())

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
                faulty = culprits(
                    culprits.branches, {**self.NOTHING, "new_violations": [starved]}
                )
                self.assertEqual(self.nets(faulty), {nearest})

    def test_a_pad_alone_on_its_piece_of_a_pour_gives_up_its_own_track(self):
        self.fence()
        # KiCad counts the first bend, which is above the piece, as the only spoke.
        joined = [
            *self.tracks("GND", ((26, 4), (27, 5), (27, 7), (22, 7)), "B.Cu"),
            self.via("GND", (22, 7)),
        ]
        proposal = self.proposal({"GND": ((26, 4), (17, 4)), "SIGNAL": self.DIRECT})
        proposal["scope"] = "checkpoint"
        changes = [*joined, *self.tracks("SIGNAL", self.DIRECT)]
        proposal["unvalidated_campaign_changes"] = changes
        with Snapshot(self.source) as snapshot:
            copper = batch.BatchCopper(snapshot, [proposal], MoveScope())
            evidence = copper.evidence(copper.everything)
        self.assertEqual(
            [found["type"] for found in evidence["new_violations"]], ["starved_thermal"]
        )
        share, evidence, _ = self.salvaged(proposal)
        self.assertEqual(evidence["status"], "no_new_drc_violations")
        self.assertEqual(share.names, ("SIGNAL",))

    def test_a_track_that_ends_beside_the_lone_piece_of_its_pad_is_not_at_fault(self):
        self.fence()
        self.pads(("J10", (22, 4), "GND"))
        self.plate("J10")
        self.pour_on(pcbnew.B_Cu)
        # The front pour has no copper in the middle of the pad where this one ends.
        beside = ((26.9, 1.2), (26.9, 4.4), (26.4, 4.9), (23, 4.9))
        own = ((26, 4), (22, 4))
        culprits = self.search(
            [
                *self.tracks("GND", own, "B.Cu"),
                *self.tracks("OTHER", beside, "B.Cu"),
            ],
            "GND",
            "OTHER",
        )
        (pad,) = culprits.original.FindFootprintByReference("J9").Pads()
        starved = {
            "type": "starved_thermal",
            "items": [{"uuid": pad.m_Uuid.AsString()}],
        }
        faulty = culprits(
            culprits.branches, {**self.NOTHING, "new_violations": [starved]}
        )
        self.assertEqual(self.nets(faulty), {"OTHER"})

    def test_a_track_that_joins_a_pour_leaves_the_blame_to_the_nearest_other_net(self):
        self.fence()
        culprits = self.route(SIGNAL=self.DIRECT)
        joint = self.folder / "mended.kicad_pcb"
        plan = CampaignPlanner(self.folder).plan(
            "pcb", mended := self.tracks("GND", ((26, 4), (27, 5)), "B.Cu")
        )
        joint.write_bytes(plan.after)
        culprits.hold(joint, frozenset(added(mended)), frozenset())
        (pad,) = culprits.original.FindFootprintByReference("J9").Pads()
        items = [{"uuid": pad.m_Uuid.AsString()}]
        starved = {"type": "starved_thermal", "items": items}
        faulty = culprits(
            culprits.branches, {**self.NOTHING, "new_violations": [starved]}
        )
        self.assertEqual(self.nets(faulty), {"SIGNAL"})

    def test_new_copper_one_nanometre_beside_a_divided_track_is_no_piece_of_it(self):
        (split,) = self.saved_tracks("SIGNAL", ((2, 2), (5, 5)))
        beside = 2.000001
        changes = [
            self.removal(split),
            *self.tracks("SIGNAL", ((2, 2), (4, 4), (5, 5))),
            *self.tracks("SIGNAL", ((2, beside), (4, 2 + beside), (4, 6), (8, 5))),
        ]
        culprits = self.search(changes, "SIGNAL")
        self.assertTrue(culprits.splits)
        self.assertEqual(len(culprits.copper), 3)

    def test_a_track_on_another_layer_takes_no_spoke_of_a_pad(self):
        self.pour_on(pcbnew.B_Cu)
        changes = [
            *self.tracks("SIGNAL", ((14, 4), (20, 4)), "B.Cu"),
            *self.tracks("OTHER", self.LOOP),
        ]
        culprits = self.search(changes, "SIGNAL", "OTHER")
        pad = next(iter(culprits.original.FindFootprintByReference("J8").Pads()))
        starved = {
            "type": "starved_thermal",
            "items": [{"uuid": pad.m_Uuid.AsString()}],
        }
        found = {**self.NOTHING, "new_violations": [starved]}
        self.assertEqual(self.nets(culprits(culprits.branches, found)), {"OTHER"})
        # A track that joins a pour and lies nearer takes the blame from the round.
        joint = self.folder / "mended.kicad_pcb"
        plan = CampaignPlanner(self.folder).plan(
            "pcb", mended := self.tracks("THIRD", ((16, 3), (18, 3)))
        )
        joint.write_bytes(plan.after)
        culprits.hold(joint, frozenset(added(mended)), frozenset())
        self.assertEqual(culprits(culprits.branches, found), set())

    def salvage(self, **paths) -> tuple[tuple[str, ...], dict | None, int]:
        """Check a round that proposes tracks and leave out nets until it passes.

        Inputs:
            paths: corners in mm of the track of each net, in routing order.
        Outputs:
            The nets kept, the evidence for them and the number of further checks.
        """
        with Snapshot(self.source) as snapshot:
            copper = batch.BatchCopper(snapshot, [self.proposal(paths)], MoveScope())
            evidence = copper.evidence(copper.everything)
            self.assertEqual(evidence["status"], "rejected")
            self.assertEqual(evidence["new_violations"], [])
            with mock.patch.object(
                batch, "validate_routes", side_effect=batch.validate_routes
            ) as checked:
                share, evidence = copper.salvage(evidence)
        return share.names, evidence, checked.call_count

    def test_a_round_that_cuts_a_pour_keeps_the_other_nets_with_one_more_check(self):
        names, evidence, checks = self.salvage(SIGNAL=self.DIRECT, OTHER=self.LOOP)
        self.assertEqual((names, checks), (("SIGNAL",), 1))
        self.assertEqual(evidence["status"], "no_new_drc_violations")

    def test_a_net_that_connects_through_a_pour_stays_or_goes_by_routing_order(self):
        board = pcbnew.LoadBoard(str(self.source))
        nets.NativeNetRoutingTests.add_pad(board, "J9", (28, 4), net_name="GND")
        for part in ("J8", "J9"):
            for pad in board.FindFootprintByReference(part).Pads():
                pad.SetLocalZoneConnection(pcbnew.ZONE_CONNECTION_NONE)
        pcbnew.ZONE_FILLER(board).Fill(board.Zones())
        pcbnew.SaveBoard(str(self.source), board)
        ways = {"GND": ((28, 4), (24, 4)), "OTHER": self.LOOP}
        for names in (("GND", "OTHER"), ("OTHER", "GND")):
            proposal = self.proposal({name: ways[name] for name in names})
            proposal["scope"] = "checkpoint"
            contracts = {item["net"]: item for item in proposal["route_contracts"]}
            contracts["GND"]["end"] = [mm(12), mm(4)]
            with self.subTest(names=names), Snapshot(self.source) as snapshot:
                copper = batch.BatchCopper(snapshot, [proposal], MoveScope())
                evidence = copper.evidence(copper.everything)
                self.assertEqual(evidence["broken_existing_connections"], [])
                self.assertEqual(evidence["unjoined_nets"], ["GND"])
                share, evidence = copper.salvage(evidence)
                self.assertEqual(share.names, names[:1])
                self.assertEqual(evidence["status"], "no_new_drc_violations")

    def test_a_connection_with_a_part_beside_the_pours_counts_when_one_is_cut(self):
        board = pcbnew.LoadBoard(str(self.source))
        # Tracks on the back join these pads at a via into the pour.
        for part, at in (("J9", (28, 2)), ("J10", (28, 6))):
            nets.NativeNetRoutingTests.add_pad(
                board, part, at, bottom=True, net_name="GND"
            )
        for pad in board.FindFootprintByReference("J8").Pads():
            pad.SetLocalZoneConnection(pcbnew.ZONE_CONNECTION_NONE)
        pcbnew.ZONE_FILLER(board).Fill(board.Zones())
        pcbnew.SaveBoard(str(self.source), board)
        proposal = self.proposal({"GND": ((28, 2),), "OTHER": self.LOOP})
        proposal["scope"] = "checkpoint"
        ground, other = proposal["route_contracts"]
        ground["start_layer"], ground["end"] = "B.Cu", [mm(12), mm(4)]
        second = {**ground, "start": [mm(28), mm(6)]}
        proposal["route_contracts"] = [ground, second, other]
        proposal["unvalidated_campaign_changes"] += [
            *self.tracks("GND", ((28, 2), (26, 4), (28, 6)), "B.Cu"),
            self.insertion(
                "GND", '(via (at 26 4) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu")'
            ),
        ]
        with Snapshot(self.source) as snapshot:
            copper = batch.BatchCopper(snapshot, [proposal], MoveScope())
            evidence = copper.evidence(copper.everything)
            self.assertEqual(evidence["unjoined_nets"], ["GND"])
            with mock.patch.object(batch, "passing_nets") as halving:
                share, evidence = copper.salvage(evidence)
        halving.assert_not_called()
        self.assertEqual(evidence["status"], "no_new_drc_violations")
        self.assertEqual((share.names, share.cut), (("GND",), frozenset()))

    def test_only_the_branch_of_a_net_that_breaks_a_rule_goes(self):
        board = pcbnew.LoadBoard(str(self.source))
        nets.NativeNetRoutingTests.add_pad(board, "J9", (5, 7))
        nets.NativeNetRoutingTests.add_pad(board, "J10", (14, 2))
        pcbnew.ZONE_FILLER(board).Fill(board.Zones())
        pcbnew.SaveBoard(str(self.source), board)
        # The last way crosses the pad J7 of GND.
        ways = (
            ((2, 2), (5, 5), (6, 5), (8, 5)),
            ((5, 5), (5, 7)),
            ((6, 5), (7, 4), (12, 4), (14, 2)),
        )
        parts = [self.proposal({"SIGNAL": way}) for way in ways]
        for part in parts[1:]:
            part["route_contracts"][0]["start"] = [mm(2), mm(2)]
        proposal = {
            **parts[0],
            "route_contracts": [c for part in parts for c in part["route_contracts"]],
            "unvalidated_campaign_changes": [
                c for part in parts for c in part["unvalidated_campaign_changes"]
            ],
        }
        with Snapshot(self.source) as snapshot:
            copper = batch.BatchCopper(snapshot, [proposal], MoveScope())
            share, evidence = copper.salvage(copper.evidence(copper.everything))
            changes = copper.part(share)
        self.assertEqual(evidence["status"], "no_new_drc_violations")
        self.assertEqual((share.names, share.cut), (("SIGNAL",), {"SIGNAL"}))
        self.assertEqual(len(share.contracts), 2)
        self.assertNotIn("whole_net_copper_connectivity", evidence)
        # The two pieces beside the fork at (6, 5) are one track again.
        self.assertEqual(len(changes), 3)
        self.assertEqual(
            sum("(start 5 5) (end 8 5)" in c["expression"] for c in changes), 1
        )

    def test_a_branch_from_a_saved_track_stays_when_another_net_goes(self):
        board = pcbnew.LoadBoard(str(self.source))
        nets.NativeNetRoutingTests.add_pad(board, "J9", (5, 7))
        pcbnew.SaveBoard(str(self.source), board)
        self.saved_tracks("SIGNAL", ((2, 2), (5, 5)))
        (split,) = self.saved_tracks("SIGNAL", ((5, 5), (8, 5)))
        ways = {"SIGNAL": ((5, 7), (6, 6), (6, 5)), "OTHER": self.LOOP}
        proposal = self.proposal(ways)
        proposal["unvalidated_campaign_changes"] += [
            self.removal(split),
            *self.tracks("SIGNAL", ((5, 5), (6, 5), (8, 5))),
        ]
        with Snapshot(self.source) as snapshot:
            copper = batch.BatchCopper(snapshot, [proposal], MoveScope())
            with mock.patch.object(batch, "passing_nets") as halving:
                share, evidence = copper.salvage(copper.evidence(copper.everything))
        halving.assert_not_called()
        self.assertEqual(evidence["status"], "no_new_drc_violations")
        self.assertEqual((share.names, share.cut), (("SIGNAL",), frozenset()))

    def test_a_saved_track_stays_whole_when_the_branch_that_splits_it_goes(self):
        board = pcbnew.LoadBoard(str(self.source))
        nets.NativeNetRoutingTests.add_pad(board, "J9", (5, 7))
        nets.NativeNetRoutingTests.add_pad(board, "J10", (14, 2))
        pcbnew.ZONE_FILLER(board).Fill(board.Zones())
        pcbnew.SaveBoard(str(self.source), board)
        self.saved_tracks("SIGNAL", ((2, 2), (5, 5)))
        (split,) = self.saved_tracks("SIGNAL", ((5, 5), (8, 5)))
        good, bad = (
            self.proposal({"SIGNAL": way})
            for way in (((5, 7), (5, 5)), ((14, 2), (12, 4), (7, 4), (6, 5)))
        )
        proposal = {
            **good,
            "route_contracts": [*good["route_contracts"], *bad["route_contracts"]],
            "unvalidated_campaign_changes": [
                *good["unvalidated_campaign_changes"],
                *bad["unvalidated_campaign_changes"],
                self.removal(split),
                *self.tracks("SIGNAL", ((5, 5), (6, 5), (8, 5))),
            ],
        }
        with Snapshot(self.source) as snapshot:
            copper = batch.BatchCopper(snapshot, [proposal], MoveScope())
            with mock.patch.object(batch, "passing_nets") as halving:
                share, evidence = copper.salvage(copper.evidence(copper.everything))
            changes = copper.part(share)
        halving.assert_not_called()
        self.assertEqual(evidence["status"], "no_new_drc_violations")
        self.assertEqual(changes, good["unvalidated_campaign_changes"])

    def parts(self, name: str, *ways, ends=()) -> dict:
        """The planner's result for a net with several ways, checked as a part of it.

        Inputs:
            name: net name.
            ways: corners of the tracks in mm.
            ends: the two ends in mm of each connection.
        """
        proposal = self.proposal({name: ways[0]})
        (contract,) = proposal["route_contracts"]
        return {
            **proposal,
            "scope": "checkpoint",
            "route_contracts": [
                {**contract, "start": list(map(mm, a)), "end": list(map(mm, b))}
                for a, b in ends
            ],
            "unvalidated_campaign_changes": [
                change for way in ways for change in self.tracks(name, way)
            ],
        }

    def salvaged(self, proposal: dict) -> tuple[batch.Share, dict | None, list[dict]]:
        """What stays of a round, the evidence for it and its changes.

        Fails when the search has to try groups of whole nets.
        """
        with Snapshot(self.source) as snapshot:
            copper = batch.BatchCopper(snapshot, [proposal], MoveScope())
            with mock.patch.object(batch, "passing_nets") as halving:
                share, evidence = copper.salvage(copper.evidence(copper.everything))
            halving.assert_not_called()
            return share, evidence, copper.part(share)

    def test_a_fork_in_a_pour_of_its_own_net_leaves_one_track(self):
        self.pads(
            *((part, at, "GND") for part, at in (("J9", (24, 4)), ("J10", (28, 4)))),
            ("J11", (26, 7), "GND"),
            connection=pcbnew.ZONE_CONNECTION_NONE,
        )
        # The way down crosses the pad of OTHER at (26, 5).
        proposal = self.parts(
            "GND",
            ((24, 4), (26, 4), (28, 4)),
            ((26, 4), (26, 7)),
            ends=(((24, 4), (28, 4)), ((24, 4), (26, 7))),
        )
        share, evidence, changes = self.salvaged(proposal)
        self.assertEqual(evidence["status"], "no_new_drc_violations")
        (track,) = changes
        self.assertIn("(start 24 4) (end 28 4)", track["expression"])

    def test_the_corner_that_a_fork_without_an_arm_leaves_is_cut_off(self):
        self.pads(
            ("J9", (22, 3), "THIRD"),
            ("J10", (24, 6.8), "THIRD"),
            ("J11", (28, 5), "THIRD"),
        )
        # The way to J11 crosses the pad of OTHER at (26, 5).
        proposal = self.parts(
            "THIRD",
            ((22, 3), (24, 3), (24, 6.8)),
            ((24, 3), (24.5, 3), (26.5, 5), (28, 5)),
            ends=(((22, 3), (24, 6.8)), ((22, 3), (28, 5))),
        )
        share, evidence, changes = self.salvaged(proposal)
        self.assertEqual(evidence["status"], "no_new_drc_violations")
        self.assertEqual((share.names, share.cut), (("THIRD",), {"THIRD"}))
        self.assertEqual(
            [c["expression"][9:].split(" (width")[0] for c in changes],
            [
                "(start 22 3) (end 23.8 3)",
                "(start 23.8 3) (end 24 3.2)",
                "(start 24 3.2) (end 24 6.8)",
            ],
        )

    def test_saved_tracks_that_meet_at_a_pad_both_stay_whole(self):
        self.pads(
            ("J20", (11, 5), "SIGNAL"),
            ("J9", (5, 7), "SIGNAL"),
            ("J10", (12.5, 2), "SIGNAL"),
        )
        self.saved_tracks("SIGNAL", ((2, 2), (5, 5)))
        saved = self.saved_tracks("SIGNAL", ((5, 5), (8, 5), (11, 5)))
        # The way to J10 leaves both of them and crosses the pad J7 of GND.
        good = ((5, 7), (5, 5))
        proposal = self.parts(
            "SIGNAL",
            good,
            ((6, 5), (8, 3), (11, 3), (12, 4), (12.5, 3.5), (12.5, 2)),
            ((10, 5), (11, 4), (12, 4)),
            ends=(good, ((12.5, 2), (6, 5))),
        )
        proposal["unvalidated_campaign_changes"] += [
            *map(self.removal, saved),
            *self.tracks("SIGNAL", ((5, 5), (6, 5), (8, 5), (10, 5), (11, 5))),
        ]
        share, evidence, changes = self.salvaged(proposal)
        self.assertEqual(evidence["status"], "no_new_drc_violations")
        self.assertEqual(changes, proposal["unvalidated_campaign_changes"][:1])

    def test_a_pour_that_only_vias_reach_belongs_to_their_island(self):
        board = pcbnew.LoadBoard(str(self.source))
        next(iter(board.Zones())).SetLayer(pcbnew.B_Cu)
        pcbnew.SaveBoard(str(self.source), board)
        self.saved(
            *self.tracks("GND", ((12, 4), (12, 5))),
            self.via("GND", (12, 5)),
        )
        islands = SavedIslands(load_board(self.source, refill_zones=True), "GND")
        front, back = (mm(12), mm(4), "F.Cu"), (mm(28), mm(5), "B.Cu")
        self.assertIsNotNone(islands(back))
        self.assertEqual(islands(back), islands(front))
        self.assertTrue(islands.poured(back))
        self.assertFalse(islands.poured(front))

    def test_a_saved_arc_names_a_place_on_its_copper(self):
        self.pads(("J9", (5, 7), "SIGNAL"), ("J10", (14, 2), "SIGNAL"))
        arc = self.insertion(
            "SIGNAL",
            '(arc (start 2 2) (mid 2.878680 4.121320) (end 5 5) (width 0.2) (layer "F.Cu")',
        )
        lowest = "00000000-0000-4000-8000-000000000001"
        arc["expression"] = arc["expression"].replace(*added([arc]), lowest)
        changes = [arc, *self.tracks("SIGNAL", ((5, 5), (8, 5)))]
        self.source.write_bytes(CampaignPlanner(self.folder).plan("pcb", changes).after)
        # The way to J10 crosses the pad J7 of GND.
        proposal = self.parts(
            "SIGNAL",
            ((5, 7), (6, 7), (8, 5)),
            ((8, 5), (9, 4), (12, 4), (14, 2)),
            ends=(((5, 7), (8, 5)), ((14, 2), (8, 5))),
        )
        share, evidence, _ = self.salvaged(proposal)
        self.assertEqual(evidence["status"], "no_new_drc_violations")
        self.assertEqual((share.names, share.cut), (("SIGNAL",), {"SIGNAL"}))

    def test_a_preview_tells_which_nets_it_joins_in_full(self):
        self.pads(("J9", (5, 7), "SIGNAL"), ("J10", (14, 2), "SIGNAL"))
        # The way to J10 crosses the pad J7 of GND.
        proposal = {
            **self.parts(
                "SIGNAL",
                ((2, 2), (5, 5), (6, 5), (8, 5)),
                ((5, 5), (5, 7)),
                ((6, 5), (7, 4), (12, 4), (14, 2)),
                ends=(((2, 2), end) for end in ((8, 5), (5, 7), (14, 2))),
            ),
            "scope": "whole_net",
            "status": "geometric_candidate_only",
        }
        request = {
            "shared": {"bounds_mm": [0, 0, 30, 8], "layers": ["F.Cu"]},
            "nets": [{"name": "SIGNAL"}],
            "joint": True,
        }
        with mock.patch.object(batch, "_search", return_value=proposal):
            result = batch.preview_round(self.folder, [request], workers=1)
        self.assertEqual(result["status"], "validated_preview")
        self.assertEqual(result["scope"], "partial_net_checkpoint")

    def test_a_check_that_finds_a_pad_open_does_not_call_its_net_joined(self):
        self.pads(("J9", (5, 7), "SIGNAL"))
        with Snapshot(self.source) as snapshot:
            proposal = self.proposal({"SIGNAL": self.DIRECT})
            copper = batch.BatchCopper(snapshot, [proposal], MoveScope())
            evidence = copper.evidence(copper.everything)
        self.assertEqual(evidence["unjoined_nets"], ["SIGNAL"])
        self.assertNotIn("whole_net_copper_connectivity", evidence)

    def test_a_round_whose_nets_all_have_to_go_keeps_none(self):
        self.assertEqual(self.salvage(OTHER=self.LOOP), ((), None, 0))

    def test_a_style_issue_names_the_branch_of_its_tracks(self):
        culprits = self.route(SIGNAL=self.DIRECT, OTHER=self.LOOP)
        (branch,) = self.of(culprits, "SIGNAL")
        tracks = [[min(branch.items), "a saved track"], ["another saved track"]]
        found = {**self.NOTHING, "new_style_tracks": tracks}
        self.assertEqual(culprits(culprits.branches, found), {branch})


if __name__ == "__main__":
    unittest.main()
