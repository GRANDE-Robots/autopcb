"""test_net_parts.py: check which parts of a net a new connection joins.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import unittest

from pcb.net_routing.model import NetPlan
from pcb.net_routing.net_parts import NetParts
from pcb.route_optimizer import Via
from verification.test_net_routing import make_net, route, segment, site


class NetPartsTests(unittest.TestCase):
    """Tests of the parts after a second connection beside a first one."""

    @staticmethod
    def parts(path, first=route(segment((5, 0), (5, 10)))):
        """Join two pads by one route and two others by another.

        Inputs:
            path: copper from the pad at (0, 5) to the pad at (10, 5) in mm.
            first: copper from the pad at (5, 0) to the pad at (5, 10).
        Outputs:
            The groups of joined pads.
        """
        parts = NetParts.apart(make_net("A", [(5, 0), (5, 10), (0, 5), (10, 5)]))
        for start, end, copper in ((0, 1, first), (2, 3, path)):
            parts = parts.joined(parts.of(start), end, copper, copper)
        return parts.islands

    def test_a_path_joins_the_parts_that_its_copper_meets(self):
        layers = ("F.Cu", "B.Cu")
        for name, path in (
            ("crossing", route(segment((0, 5), (10, 5)))),
            ("overlap", route(segment((0, 5), (5, 5)), segment((5, 5), (5, 8)))),
            ("end on the track", route(segment((5, 5), (10, 5)))),
            (
                "via on the track",
                route(
                    segment((0, 5), (5, 5), "B.Cu"),
                    segment((5, 5), (10, 5), "B.Cu"),
                    vias=(Via(site(5, 5).point, *layers),),
                ),
            ),
        ):
            with self.subTest(name):
                self.assertEqual(self.parts(path), ())

    def test_the_parts_of_a_plan_have_their_own_copper(self):
        net = make_net("A", [(0, 0), (4, 0), (0, 5), (4, 5), (0, 9)])
        lower = (segment((0, 0), (3, 0)), segment((3, 0), (4, 0), "B.Cu"))
        upper = (segment((0, 5), (4, 5)),)
        via = Via(site(3, 0).point, "F.Cu", "B.Cu")
        plan = NetPlan(
            "A", route(*lower, *upper, vias=(via,)), parts=({2, 3}, {0, 1}, {4})
        )
        parts = NetParts.planned(net, plan)
        self.assertEqual(parts.islands, ({0, 1}, {2, 3}, {4}))
        self.assertEqual(parts.route, plan.route)
        self.assertEqual(
            [(set(t.route.segments), t.route.vias) for t in parts.trees],
            [(set(lower), (via,)), (set(upper), ()), (set(), ())],
        )

    def test_parts_of_a_plan_whose_copper_meets_are_one(self):
        net = make_net("A", [(0, 0), (4, 0), (2, 0), (0, 5)])
        plan = NetPlan("A", route(segment((0, 0), (4, 0))), parts=({0, 1}, {2}, {3}))
        self.assertEqual(NetParts.planned(net, plan).islands, ({0, 1, 2}, {3}))

    def test_a_via_of_another_part_is_met(self):
        first = route(
            segment((5, 0), (5, 5)),
            segment((5, 5), (5, 10), "B.Cu"),
            vias=(Via(site(5, 5).point, "F.Cu", "B.Cu"),),
        )
        path = route(segment((0, 5), (10, 5), "In1.Cu"))
        self.assertEqual(self.parts(path, first), ())

    def test_parts_whose_copper_does_not_meet_stay_apart(self):
        for path in (
            route(segment((0, 5), (10, 5), "B.Cu")),
            route(segment((0, 5), (4, 5)), segment((4, 5), (4, 9))),
        ):
            with self.subTest(path=path):
                self.assertEqual(self.parts(path), ({2, 3}, {0, 1}))


if __name__ == "__main__":
    unittest.main()
