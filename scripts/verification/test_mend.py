"""test_mend.py: check that tracks join the pours that a round cuts apart.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

import pcbnew

from pcb.footprint_pose import native_pose_change
from pcb.move_scope import MoveScope
from pcb.net_routing.batch import BatchCopper, preview_round
from pcb.net_routing.mend import mend_pours, settled
from pcb.net_routing.native import Snapshot
from pcb.route_optimizer import mm
from verification import test_net_routing as nets
from verification.test_culprits import PouredBoardCase


class MendTests(PouredBoardCase):
    """Tests of rounds whose tracks part the GND pads J7 and J8."""

    def setUp(self):
        """Prepare a search for GND over the whole board on both copper layers."""
        super().setUp()
        base = nets.NativeNetRoutingTests.config()
        self.search = {
            **base,
            "shared": {
                **base["shared"],
                "bounds_mm": [0, 0, 30, 8],
                "layers": ["F.Cu", "B.Cu"],
            },
            "nets": [{"name": "THIRD"}, {"name": "GND"}],
            "joint": True,
        }

    def copper(self, snapshot: Snapshot, search: dict | None, **paths) -> BatchCopper:
        """The copper of a round with a track for each net, given by its corners."""
        return BatchCopper(snapshot, [self.proposal(paths)], MoveScope(), search)

    def test_a_round_that_only_cuts_a_pour_is_kept_whole(self):
        with Snapshot(self.source) as snapshot:
            copper = self.copper(
                snapshot, self.search, SIGNAL=self.DIRECT, OTHER=self.LOOP
            )
            evidence = copper.evidence(copper.everything)
            self.assertEqual(evidence["status"], "rejected")
            whole = copper.whole(evidence)
        self.assertEqual(whole["status"], "no_new_drc_violations")
        self.assertEqual(whole["candidate_unconnected"], 0)
        self.assertEqual(copper.mended_nets, ("GND",))

    def test_a_pad_that_a_cut_leaves_short_of_spokes_is_no_other_fault(self):
        with Snapshot(self.source) as snapshot:
            copper = self.copper(snapshot, self.search, OTHER=self.LOOP)
            evidence = copper.evidence(copper.everything)
            pads = {
                pad.GetNetname(): pad.m_Uuid.AsString()
                for pad in pcbnew.LoadBoard(str(self.source)).GetPads()
            }

            def whole(kind, net, **more):
                """Mend the round when a finding on the pad of a net comes on top."""
                found = {"type": kind, "items": [{"uuid": pads[net]}]}
                return copper.whole({**evidence, "new_violations": [found], **more})

            self.assertIsNone(whole("clearance", "GND"))
            self.assertIsNone(whole("starved_thermal", "GND", new_via_in_pad=["J1.1"]))
            self.assertIsNone(whole("starved_thermal", "SIGNAL"))
            self.assertIsNotNone(whole("starved_thermal", "GND"))

    def link(self) -> dict:
        """A plan for OTHER, which cuts J7 off, and for GND, which joins it to J8."""
        proposal = self.proposal({"OTHER": self.LOOP, "GND": ((12, 4), (17, 4))})
        proposal["unvalidated_campaign_changes"][-1:] = [
            *self.tracks("GND", ((12, 4), (13, 4))),
            self.via("GND", (13, 4)),
            *self.tracks("GND", ((13, 4), (15.5, 4)), "B.Cu"),
            self.via("GND", (15.5, 4)),
            *self.tracks("GND", ((15.5, 4), (17, 4))),
        ]
        return proposal

    def test_a_planned_link_stays_when_a_faulty_net_goes(self):
        proposal = self.link()
        beside_j7 = ((2, 2), (4, 4), (11.6, 4), (10.6, 5), (8, 5))
        faulty = self.proposal({"SIGNAL": beside_j7})
        with Snapshot(self.source) as snapshot:
            copper = BatchCopper(snapshot, [faulty, proposal], MoveScope(), cut=True)
            share, evidence = copper.salvage(copper.evidence(copper.everything))
        self.assertEqual(evidence["status"], "no_new_drc_violations")
        self.assertEqual((share.names, share.cut), (("OTHER", "GND"), frozenset()))

    def test_a_net_whose_cut_is_joined_stays_when_another_cut_is_not(self):
        ends = ((27.5, 0.9), (27.5, 7.1))
        self.pads(
            ("J9", (28.7, 4), "GND"),
            *((part, at, "THIRD") for part, at in zip(("J10", "J11"), ends)),
        )
        proposal, cutting = self.link(), self.proposal({"THIRD": ends})
        with Snapshot(self.source) as snapshot:
            copper = BatchCopper(snapshot, [cutting, proposal], MoveScope(), cut=True)
            evidence = copper.evidence(copper.everything)
            share, evidence = copper.salvage(evidence)
        self.assertEqual(evidence["status"], "no_new_drc_violations")
        self.assertEqual((share.names, share.cut), (("OTHER", "GND"), frozenset()))

    def test_a_round_is_planned_again_with_the_pieces_of_the_pours_it_cuts(self):
        self.search["shared"]["assume_zone_refill"] = True
        request = {**self.search, "nets": [{"name": "OTHER"}], "mend": self.search}
        first = {**self.proposal({"OTHER": self.LOOP}), "search": {}, "trials": []}
        first["status"] = "geometric_candidate_only"
        with patch("pcb.net_routing.batch._search", return_value=first):
            with patch("pcb.net_routing.batch.mend_pours", return_value=None):
                result = preview_round(self.folder, [request], workers=1)
                failed = {**first, "status": "no_complete_candidate_found"}
                fewer = {**first, **self.proposal({"SIGNAL": self.LOOP})}
                for second in (failed, fewer):
                    with patch(
                        "pcb.net_routing.batch.plan_nets", return_value=second
                    ) as planned:
                        kept = preview_round(self.folder, [request], workers=1)
                    self.assertEqual(planned.call_count, 1)
                    self.assertEqual(kept["status"], "rejected")
        self.assertEqual(result["status"], "validated_preview", result)
        self.assertEqual(result["nets"], ["OTHER", "GND"])
        self.assertEqual(result["validation"]["candidate_unconnected"], 1)

    def replanned(self, first: dict, second, **mend) -> dict:
        """The result of a round whose two searches find the given plans.

        Inputs:
            first: tracks of the first plan, by net, as corners.
            second: tracks of the second plan, or the error that ends its search.
            mend: more values of the search that joins the pours.
        """
        request = {
            **self.search,
            "nets": [{"name": name} for name in first],
            "mend": {**self.search, **mend},
        }
        found = {"status": "geometric_candidate_only", "search": {}, "trials": []}
        plan = (
            {"side_effect": second}
            if isinstance(second, Exception)
            else {"return_value": {**self.proposal(second), **found}}
        )
        with (
            patch(
                "pcb.net_routing.batch._search",
                return_value={**self.proposal(first), **found},
            ),
            patch("pcb.net_routing.batch.plan_nets", **plan) as planned,
        ):
            result = preview_round(self.folder, [request], workers=1)
        self.assertEqual(planned.call_count, 1)
        return result

    def test_the_plan_wins_that_keeps_more_once_the_faulty_tracks_are_gone(self):
        ends = ((10, 1.5), (10, 6.5))
        self.pads(
            *((part, at, "FOURTH") for part, at in zip(("J9", "J10"), ends)),
            ("J11", (6, 3.5), "THIRD"),
            ("J12", (9, 4), "THIRD"),
        )
        self.search["shared"].update(assume_zone_refill=True, layers=["F.Cu"])
        clear = {"OTHER": self.LOOP, "FOURTH": ends}
        around = {
            "OTHER": ((20, 2), (23, 2), (26, 5)),
            "FOURTH": ((10, 1.5), (9.5, 2), (9.5, 6), (10, 6.5)),
        }
        # The first plan has more open connections before its faulty track is left out.
        cases = (
            (
                {"SIGNAL": ((2, 2), (2, 3), (4, 5), (8, 5)), **clear},
                {"SIGNAL": ((2, 2), (4, 4), (7.5, 4), (8, 4.5), (8, 5)), **around},
            ),
            ({**clear, "SIGNAL": ((2, 2), (4, 4), (8, 4), (8, 5))}, around),
        )
        for first, second in cases:
            alone = self.replanned(first, RuntimeError("No time left"))
            both = self.replanned(first, second)
            with self.subTest(first=first):
                self.assertLessEqual(
                    both["validation"]["candidate_unconnected"],
                    alone["validation"]["candidate_unconnected"],
                )

    def test_a_plan_is_not_repaired_when_the_other_leaves_nothing_open(self):
        around = ((20, 2), (23, 2), (26, 5))
        with patch.object(BatchCopper, "salvage") as salvage:
            result = self.replanned(
                {
                    "OTHER": self.LOOP,
                    "SIGNAL": ((2, 2), (4, 4), (12, 4), (11, 5), (8, 5)),
                },
                {"OTHER": around, "SIGNAL": self.DIRECT},
            )
        salvage.assert_not_called()
        self.assertEqual(result["validation"]["candidate_unconnected"], 0)

    def test_a_round_whose_second_plan_cannot_be_made_keeps_the_first(self):
        over_a_pad = ((2, 2), (4, 4), (12, 4), (11, 5), (8, 5))
        first = {"OTHER": self.LOOP, "SIGNAL": over_a_pad}
        for error in (
            ValueError("Grid exceeds max_cells"),
            RuntimeError("No access to an existing GND island"),
        ):
            result = self.replanned(first, error)
            self.assertEqual(result["status"], "validated_preview", result)
            self.assertEqual(result["nets"], ["OTHER", "GND"])

    def test_a_round_whose_pour_cannot_be_joined_keeps_the_other_nets(self):
        error = ValueError("No access to an existing GND island")
        with patch("pcb.net_routing.mend.plan_nets", side_effect=error):
            result = self.replanned(
                {"OTHER": self.LOOP, "SIGNAL": ((2, 2), (5, 5), (8, 5))}, error
            )
        self.assertEqual(result["status"], "validated_preview", result)
        self.assertEqual(result["nets"], ["SIGNAL"])

    def test_the_note_on_a_pour_that_other_tracks_join_does_not_call_it_left_out(self):
        self.pads(("J9", (28, 1), "GND"))
        self.search["shared"]["assume_zone_refill"] = True
        over_a_pad = ((2, 2), (4, 4), (12, 4), (11, 5), (8, 5))
        across_other = ((28, 1), (28, 3), (26, 5), (17, 5), (17, 4))
        result = self.replanned(
            {"SIGNAL": over_a_pad, "OTHER": self.LOOP},
            {"SIGNAL": self.DIRECT, "OTHER": self.LOOP, "GND": across_other},
            nets=[{"name": "GND"}],
        )
        self.assertEqual(result["nets"], ["SIGNAL", "OTHER", "GND"])
        for attempt in result["attempts"]:
            for rejected in attempt.get("rejected_candidates", []):
                self.assertNotIn("GND", rejected["nets"])

    def test_a_plan_that_cannot_beat_the_other_gives_up_without_a_check(self):
        over_a_pad = ((2, 2), (4, 4), (12, 4), (11, 5), (8, 5))
        with Snapshot(self.source) as snapshot:
            copper = self.copper(snapshot, self.search, SIGNAL=over_a_pad)
            found = copper.evidence(copper.everything)
            with patch.object(copper, "evidence") as check:
                share, evidence = copper.salvage(found, found["candidate_unconnected"])
        self.assertEqual((share.names, evidence, check.call_count), ((), None, 0))

    def test_the_same_copper_is_checked_once(self):
        with Snapshot(self.source) as snapshot:
            copper = self.copper(
                snapshot, self.search, SIGNAL=self.DIRECT, OTHER=self.LOOP
            )
            with patch.object(copper, "_checked", wraps=copper._checked) as check:
                first = copper.evidence(copper.everything)
                self.assertEqual(copper.evidence(copper.everything), first)
                copper.evidence(copper.nets(("SIGNAL",)))
        self.assertEqual(check.call_count, 2)

    def test_a_faulty_net_goes_and_the_pour_is_joined_around_the_others(self):
        over_a_pad = ((2, 2), (4, 4), (12, 4), (11, 5), (8, 5))
        with Snapshot(self.source) as snapshot:
            copper = self.copper(
                snapshot, self.search, OTHER=self.LOOP, SIGNAL=over_a_pad
            )
            share, evidence = copper.salvage(copper.evidence(copper.everything))
        self.assertEqual(evidence["status"], "no_new_drc_violations")
        self.assertEqual((share.names, copper.mended_nets), (("OTHER",), ("GND",)))

    def test_tracks_left_beside_a_split_saved_track_go_before_a_pour_is_joined(self):
        self.edited(
            lambda board: nets.NativeNetRoutingTests.add_pad(board, "J9", (12, 2))
        )
        self.saved_tracks("SIGNAL", self.DIRECT[:2])
        (split,) = self.saved_tracks("SIGNAL", self.DIRECT[1:])
        # The way to J9 crosses the pad J7 of GND.
        proposal = self.proposal(
            {"OTHER": self.LOOP, "SIGNAL": ((12, 2), (12, 4), (7, 4))}
        )
        proposal["route_contracts"][-1]["end"] = [mm(8), mm(5)]
        proposal["unvalidated_campaign_changes"] += [
            self.removal(split),
            *self.tracks("SIGNAL", ((5, 5), (6, 5), (8, 5))),
            *self.tracks("SIGNAL", ((6, 5), (7, 4), (8, 5))),
        ]
        with Snapshot(self.source) as snapshot:
            copper = BatchCopper(snapshot, [proposal], MoveScope(), self.search)
            share, evidence = copper.salvage(copper.evidence(copper.everything))
        self.assertEqual(evidence["status"], "no_new_drc_violations")
        self.assertEqual((share.names, copper.mended_nets), (("OTHER",), ("GND",)))

    def test_a_pour_may_be_joined_at_a_saved_track_that_a_faulty_branch_split(self):
        self.pads(("J9", (19, 3), "GND"), connection=pcbnew.ZONE_CONNECTION_NONE)
        self.pads(("J11", (17.3, 2.9), "THIRD"))
        (split,) = self.saved_tracks("GND", ((15.5, 2.5), (15.5, 5.5)))
        self.saved_tracks("GND", ((15.5, 5.5), (17, 4)))
        self.edited(lambda board: None)
        # The way from J9 crosses the pad J11 of THIRD.
        proposal = self.proposal({"GND": ((19, 3), (15.5, 3)), "OTHER": self.LOOP})
        proposal["unvalidated_campaign_changes"] += [
            self.removal(split),
            *self.tracks("GND", ((15.5, 2.5), (15.5, 3), (15.5, 5.5))),
        ]
        with Snapshot(self.source) as snapshot:
            copper = BatchCopper(snapshot, [proposal], MoveScope(), self.search)
            share, evidence = copper.salvage(copper.evidence(copper.everything))
        self.assertEqual(evidence["status"], "no_new_drc_violations")
        self.assertEqual((share.names, copper.mended_nets), (("OTHER",), ("GND",)))
        self.assertIn(self.removal(split), copper.mended)

    def test_a_pour_that_no_track_can_join_costs_the_net_that_cuts_it(self):
        self.search["shared"]["layers"] = ["F.Cu"]
        for search in (self.search, None):
            with self.subTest(search=bool(search)), Snapshot(self.source) as snapshot:
                copper = self.copper(
                    snapshot, search, SIGNAL=self.DIRECT, OTHER=self.LOOP
                )
                evidence = copper.evidence(copper.everything)
                with patch(
                    "pcb.net_routing.batch.mend_pours", wraps=mend_pours
                ) as searches:
                    self.assertIsNone(copper.whole(evidence))
                    share, evidence = copper.salvage(evidence)
                self.assertEqual(searches.call_count, 1 if search else 0)
                self.assertEqual((share.names, copper.mended_nets), (("SIGNAL",), ()))
                self.assertEqual(evidence["status"], "no_new_drc_violations")

    def edited(self, edit) -> None:
        """Change the saved board with a function, and fill its pours again."""
        board = pcbnew.LoadBoard(str(self.source))
        edit(board)
        pcbnew.ZONE_FILLER(board).Fill(board.Zones())
        pcbnew.SaveBoard(str(self.source), board)

    @staticmethod
    def area(board, corners, layer) -> pcbnew.ZONE:
        """Add an area without a net to a board, given by its corners in mm."""
        zone = pcbnew.ZONE(board)
        zone.SetLayer(layer)
        zone.AddPolygon(
            pcbnew.VECTOR_VECTOR2I([pcbnew.VECTOR2I(mm(x), mm(y)) for x, y in corners])
        )
        board.Add(zone)
        return zone

    def test_a_pad_that_was_open_before_may_stay_open(self):
        def fence_in_a_pad(board):
            """Add a GND pad on the back that no track or via may reach."""
            nets.NativeNetRoutingTests.add_pad(
                board, "J9", (28, 3), bottom=True, net_name="GND"
            )
            corners = ((26, 1), (30, 1), (30, 5), (26, 5))
            fence = self.area(board, corners, pcbnew.B_Cu)
            fence.SetIsRuleArea(True)
            fence.SetDoNotAllowTracks(True)
            fence.SetDoNotAllowVias(True)
            fence.SetDoNotAllowPads(False)

        self.edited(fence_in_a_pad)
        with Snapshot(self.source) as snapshot:
            copper = self.copper(snapshot, self.search, OTHER=self.LOOP)
            whole = copper.whole(copper.evidence(copper.everything))
        self.assertEqual(whole["status"], "no_new_drc_violations")
        self.assertEqual(copper.mended_nets, ("GND",))
        self.assertNotIn("whole_net_copper_connectivity", whole)

    def test_a_pour_is_joined_at_the_pads_of_a_moved_part(self):
        with Snapshot(self.source) as snapshot:
            proposal = self.proposal({"OTHER": self.LOOP})
            move = native_pose_change(snapshot.board_path, "J7", 12, 5, 0)
            proposal["placement"] = {"J7": [12, 5, 0]}
            proposal["unvalidated_campaign_changes"].insert(0, move)
            copper = BatchCopper(snapshot, [proposal], MoveScope(), self.search)
            whole = copper.whole(copper.evidence(copper.everything))
        self.assertEqual(whole["status"], "no_new_drc_violations")
        self.assertEqual(whole["footprint_moves"], ["J7"])

    def test_a_pour_may_be_joined_where_a_track_lost_an_arm(self):
        self.pads(
            *((part, (15.5, y), "GND") for part, y in (("J9", 2.5), ("J10", 5.5))),
            ("J11", (19, 4), "GND"),
            connection=pcbnew.ZONE_CONNECTION_NONE,
        )
        # The arm to J11 crosses this pad, and OTHER parts the pour.
        self.pads(("J12", (16.5, 5), "THIRD"))
        proposal = self.proposal(
            {"GND": ((15.5, 2.5), (15.5, 4), (15.5, 5.5)), "OTHER": self.LOOP}
        )
        proposal["scope"] = "checkpoint"
        contract = proposal["route_contracts"][0]
        proposal["route_contracts"].insert(1, {**contract, "end": [mm(19), mm(4)]})
        proposal["unvalidated_campaign_changes"] += self.tracks(
            "GND", ((15.5, 4), (17, 5.5), (17.5, 5.5), (19, 4))
        )
        with Snapshot(self.source) as snapshot:
            copper = BatchCopper(snapshot, [proposal], MoveScope(), self.search)
            share, evidence = copper.salvage(copper.evidence(copper.everything))
        self.assertEqual((share.names, share.cut), (("GND", "OTHER"), {"GND"}))
        self.assertEqual(copper.mended_nets, ("GND",))
        self.assertEqual(evidence["status"], "no_new_drc_violations")

    def test_tracks_that_cut_another_pour_are_dropped_again(self):
        def add_a_strip(board):
            """Join two THIRD pads on the back by a pour that parts the board."""
            board.Add(pcbnew.NETINFO_ITEM(board, "THIRD"))
            for part, y in (("J9", 0.7), ("J10", 7.3)):
                nets.NativeNetRoutingTests.add_pad(
                    board, part, (14, y), bottom=True, net_name="THIRD"
                )
            corners = ((13, 0.2), (15, 0.2), (15, 7.8), (13, 7.8))
            strip = self.area(board, corners, pcbnew.B_Cu)
            strip.SetNet(board.FindNet("THIRD"))

        self.edited(add_a_strip)
        self.search["shared"]["assume_zone_refill"] = True
        with Snapshot(self.source) as snapshot:
            copper = self.copper(
                snapshot, self.search, SIGNAL=self.DIRECT, OTHER=self.LOOP
            )
            evidence = copper.evidence(copper.everything)
            self.assertIsNone(copper.whole(evidence))
            share, evidence = copper.salvage(evidence)
        self.assertEqual((share.names, copper.mended_nets), (("SIGNAL",), ()))
        self.assertEqual(evidence["status"], "no_new_drc_violations")

    def test_changes_to_new_copper_become_part_of_the_first_changes(self):
        def insert(uuid):
            """A change that adds a track."""
            return {"op": "insert", "expression": f'(segment (uuid "{uuid}"))'}

        def remove(uuid):
            """A change that removes a track."""
            return {"op": "remove", "target": {"kind": "segment", "uuid": uuid}}

        move = {"op": "set", "target": {"kind": "footprint", "uuid": "part"}}
        self.assertEqual(
            settled(
                [move, insert("a"), insert("b"), remove("old")],
                [remove("b"), remove("saved"), insert("b1"), insert("b2")],
                {"old", "saved"},
            ),
            [
                move,
                insert("a"),
                remove("old"),
                remove("saved"),
                insert("b1"),
                insert("b2"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
