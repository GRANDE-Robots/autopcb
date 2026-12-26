"""test_mend.py: check that tracks join the pours that a round cuts apart.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import unittest

import pcbnew

from pcb.move_scope import MoveScope
from pcb.net_routing.batch import BatchCopper
from pcb.net_routing.mend import settled
from pcb.net_routing.native import Snapshot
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
            evidence = copper.evidence(copper.names)
            self.assertEqual(evidence["status"], "rejected")
            whole = copper.whole(evidence)
        self.assertEqual(whole["status"], "no_new_drc_violations")
        self.assertEqual(whole["candidate_unconnected"], 0)
        self.assertEqual(copper.mended_nets, ("GND",))

    def test_a_pad_that_a_cut_leaves_short_of_spokes_is_no_other_fault(self):
        with Snapshot(self.source) as snapshot:
            copper = self.copper(snapshot, self.search, OTHER=self.LOOP)
            evidence = copper.evidence(copper.names)
            pads = {
                pad.GetNetname(): pad.m_Uuid.AsString()
                for pad in pcbnew.LoadBoard(str(self.source)).GetPads()
            }

            def whole(kind, net):
                """Mend the round when a finding on the pad of a net comes on top."""
                found = {"type": kind, "items": [{"uuid": pads[net]}]}
                return copper.whole({**evidence, "new_violations": [found]})

            self.assertIsNone(whole("clearance", "GND"))
            self.assertIsNone(whole("starved_thermal", "SIGNAL"))
            self.assertIsNotNone(whole("starved_thermal", "GND"))

    def test_a_faulty_net_goes_and_the_pour_is_joined_around_the_others(self):
        over_a_pad = ((2, 2), (4, 4), (12, 4), (11, 5), (8, 5))
        with Snapshot(self.source) as snapshot:
            copper = self.copper(
                snapshot, self.search, OTHER=self.LOOP, SIGNAL=over_a_pad
            )
            names, evidence = copper.salvage(copper.evidence(copper.names))
        self.assertEqual(evidence["status"], "no_new_drc_violations")
        self.assertEqual((names, copper.mended_nets), (("OTHER",), ("GND",)))

    def test_a_pour_that_no_track_can_join_costs_the_net_that_cuts_it(self):
        self.search["shared"]["layers"] = ["F.Cu"]
        for search in (self.search, None):
            with self.subTest(search=bool(search)), Snapshot(self.source) as snapshot:
                copper = self.copper(
                    snapshot, search, SIGNAL=self.DIRECT, OTHER=self.LOOP
                )
                evidence = copper.evidence(copper.names)
                self.assertIsNone(copper.whole(evidence))
                names, evidence = copper.salvage(evidence)
                self.assertEqual((names, copper.mended_nets), (("SIGNAL",), ()))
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
