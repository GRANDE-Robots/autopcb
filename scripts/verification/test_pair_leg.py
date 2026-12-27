"""test_pair_leg.py: check the search for one coupled leg on hand-made obstacles.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import math
import unittest
from dataclasses import replace

from pcb.net_routing.pair_geometry import segments_near
from pcb.net_routing.pair_leg import Couple, LegRoom, PairBlocked, PairLeg, PairRules
from pcb.route_optimizer import Obstacle, Point, mm

LAYER = "F.Cu"
P, N = "D+", "D-"


class PairLegTests(unittest.TestCase):
    """Legs between parts with the pads of real packages; positions in mm."""

    RULES = PairRules((P, N), mm(0.2), mm(0.15), mm(0.15), mm(0.2))
    WINDOW = Point(mm(0), mm(8)), Point(mm(35), mm(24))
    CHIP = 18.0

    @staticmethod
    def point(x, y) -> Point:
        """A point in nm from mm."""
        return Point(mm(round(x, 6)), mm(round(y, 6)))

    @classmethod
    def box(cls, x, y, width, height, net="K", kind="pad", **more) -> Obstacle:
        """A rectangle of copper around a centre."""
        lower = cls.point(x - width / 2, y - height / 2)
        upper = cls.point(x + width / 2, y + height / 2)
        return Obstacle(lower, upper, (LAYER,), net, kind, **more)

    @classmethod
    def protector(cls, x, y):
        """An ESD part in SOT-23-6 with ground between the pads of the pair."""
        nets = {-0.95: P, 0: "GND", 0.95: N}
        pads = [cls.box(x, y + at, 1.325, 0.6, net) for at, net in nets.items()]
        ends = cls.point(x, y - 0.95), cls.point(x, y + 0.95)
        return pads, Couple("U1", ends, mm(0.3))

    @classmethod
    def chip(cls, swapped=False):
        """One side of a chip with pads 0.5 mm apart, seen from the left."""
        nets = {8: N, 9: P} if swapped else {8: P, 9: N}
        pads = [
            cls.box(30, 14 + 0.5 * pin, 1.5, 0.3, nets.get(pin, f"IO{pin}"))
            for pin in range(12)
        ]
        places = cls.point(30, 18), cls.point(30, 18.5)
        ends = places[::-1] if swapped else places
        return pads, Couple("U2", ends, mm(0.15))

    def route(self, obstacles, first, last, rules=RULES):
        """The leg between two couples of pads."""
        room = LegRoom(rules, obstacles, LAYER, self.WINDOW, mm(0.1))
        return PairLeg(room)([first], [last])

    def across(self, *walls, swapped=False, rules=RULES):
        """The leg from the ESD part to the chip past some walls."""
        pads, first = self.protector(13.1375, 16)
        pins, last = self.chip(swapped)
        return self.route([*pads, *pins, *walls], first, last, rules)

    def lengths(self, tracks) -> list[float]:
        """The length of each track in mm, once both are joined and side by side."""
        for track in tracks:
            for part, following in zip(track, track[1:]):
                self.assertEqual(part.end, following.start)
        spacing = self.RULES.pitch - 2
        self.assertFalse(
            any(segments_near(a, b, spacing) for a in tracks[0] for b in tracks[1])
        )
        return [
            sum(
                math.dist((part.start.x, part.start.y), (part.end.x, part.end.y))
                for part in track
            )
            / 1e6
            for track in tracks
        ]

    def test_a_connector_and_the_part_behind_it_get_a_short_leg(self):
        nets = {-1.25: "SBU", -0.75: N, -0.25: P, 0.25: N, 0.75: P, 1.25: "SBU2"}
        connector = [self.box(5, 15 + y, 1.15, 0.3, net) for y, net in nets.items()]
        ends = self.point(5, 14.75), self.point(5, 15.25)
        inner = Couple("J1", ends, mm(0.15), inner=True)
        for shift, longest in ((0, 4.33), (0.4, 4.5)):
            with self.subTest(shift=shift):
                pads, last = self.protector(9, 15 + shift)
                tracks = self.route([*connector, *pads], inner, last)
                self.assertLess(max(self.lengths(tracks)), longest)

    def test_a_leg_goes_around_a_part_also_when_the_pins_are_swapped(self):
        wall = self.box(20, 12, 3, 9)
        for swapped, longest in ((False, 19), (True, 26)):
            with self.subTest(swapped=swapped):
                tracks = self.across(wall, swapped=swapped)
                self.assertLess(max(self.lengths(tracks)), longest)
                ends = self.chip(swapped)[1].ends
                self.assertEqual(tuple(track[-1].end for track in tracks), ends)

    def test_a_leg_needs_a_gap_that_is_wide_enough_for_both_tracks(self):
        def walls(gap):
            """Two walls with a gap in mm around y = 16."""
            return [
                self.box(20, 16 + side * (gap / 2 + 3.8), 1, 7.6) for side in (1, -1)
            ]

        self.assertTrue(self.across(*walls(1.0)))
        with self.assertRaisesRegex(PairBlocked, "both tracks side by side on F.Cu"):
            self.across(*walls(0.7))

    def test_tracks_too_wide_for_the_pads_are_refused_with_the_part(self):
        wide = PairRules((P, N), mm(0.8), mm(0.5), mm(0.2), mm(0.2))
        with self.assertRaisesRegex(PairBlocked, "0.8 mm .* 0.5 mm do not fit .* U"):
            self.across(rules=wide)

    def test_a_search_that_gave_up_does_not_claim_that_there_is_no_way(self):
        pads, first = self.protector(13.1375, 16)
        pins, last = self.chip()
        wall = self.box(20, 12, 3, 9)
        room = LegRoom(self.RULES, [*pads, *pins, wall], LAYER, self.WINDOW, mm(0.1))
        room.body.max_expansions = 10
        leg = PairLeg(room)
        leg.FIRST_EXPANSIONS = 5
        with self.assertRaisesRegex(PairBlocked, "within the search limits"):
            leg([first], [last])

    def test_a_drilled_pad_of_the_other_net_keeps_its_hole_clearance(self):
        pads, first = self.protector(13.1375, 16)
        pins, last = self.chip()
        room = LegRoom(self.RULES, [*pads, *pins], LAYER, self.WINDOW, mm(0.1))
        tracks = PairLeg(room)([first], [last])
        self.assertTrue(room(tracks))
        drilled = [
            replace(pad, min_track_clearance=mm(1)) if pad.net == N else pad
            for pad in pads
        ]
        room = LegRoom(self.RULES, [*drilled, *pins], LAYER, self.WINDOW, mm(0.1))
        self.assertFalse(room(tracks))

    def test_another_net_keeps_the_clearance_of_its_own_class(self):
        near = self.box(20, 17.5, 1, 0.5)
        tracks = self.across(near)
        apart = replace(near, min_track_clearance=mm(1.5))
        pads = [*self.protector(13.1375, 16)[0], *self.chip()[0]]
        room = LegRoom(self.RULES, [*pads, apart], LAYER, self.WINDOW, mm(0.1))
        self.assertFalse(room(tracks))
        self.assertTrue(room(self.across(apart)))


if __name__ == "__main__":
    unittest.main()
