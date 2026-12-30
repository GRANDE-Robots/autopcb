"""test_pair_leg.py: check the search for one coupled leg on hand-made obstacles.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import math
import unittest
from dataclasses import replace

from pcb.net_routing.pair_geometry import coupled_gap, segments_near
from pcb.net_routing.pair_leg import (
    Couple,
    LegRoom,
    PairBlocked,
    PairCopper,
    PairLeg,
    PairRules,
    PairVias,
)
from pcb.net_routing.pair_tree import pair_tree
from pcb.grid.copper import Segment
from pcb.grid.obstacle import Obstacle
from pcb.grid.points import Point
from pcb.grid.router import GridRouter
from pcb.grid.units import mm

FRONT, BACK = "F.Cu", "B.Cu"
P, N = "D+", "D-"


class PairLegTests(unittest.TestCase):
    """Legs between parts with the pads of real packages; positions in mm."""

    VIAS = PairVias(mm(0.6), mm(0.3), mm(0.2), mm(0.8), mm(0.5))
    RULES = PairRules((P, N), mm(0.2), mm(0.15), mm(0.15), mm(0.2), VIAS)
    WINDOW = Point(mm(0), mm(8)), Point(mm(35), mm(24))
    CHIP = 18.0

    @staticmethod
    def point(x, y) -> Point:
        """A point in nm from mm."""
        return Point(mm(round(x, 6)), mm(round(y, 6)))

    @classmethod
    def box(cls, x, y, width, height, net="K", layers=(FRONT,), **more) -> Obstacle:
        """A rectangle of copper around a centre."""
        lower = cls.point(x - width / 2, y - height / 2)
        upper = cls.point(x + width / 2, y + height / 2)
        return Obstacle(lower, upper, layers, net, "pad", **more)

    @classmethod
    def protector(cls, x, y):
        """An ESD part in SOT-23-6 with ground between the pads of the pair."""
        nets = {-0.95: P, 0: "GND", 0.95: N}
        pads = [cls.box(x, y + at, 1.325, 0.6, net) for at, net in nets.items()]
        ends = cls.point(x, y - 0.95), cls.point(x, y + 0.95)
        return pads, Couple("U1", (FRONT,), ends, mm(0.3))

    @classmethod
    def chip(cls, swapped=False, layer=FRONT):
        """One side of a chip with pads 0.5 mm apart, seen from the left."""
        nets = {8: N, 9: P} if swapped else {8: P, 9: N}
        pads = [
            cls.box(30, 14 + 0.5 * pin, 1.5, 0.3, nets.get(pin, f"IO{pin}"), (layer,))
            for pin in range(12)
        ]
        places = cls.point(30, 18), cls.point(30, 18.5)
        ends = places[::-1] if swapped else places
        return pads, Couple("U2", (layer,), ends, mm(0.15))

    def room(self, obstacles, layers=(FRONT,), rules=RULES):
        """The room for a leg among obstacles."""
        return LegRoom(rules, obstacles, layers, self.WINDOW, mm(0.1))

    def across(self, *walls, swapped=False, side=FRONT, **options):
        """The leg from the ESD part to the chip past some walls."""
        pads, first = self.protector(13.1375, 16)
        pins, last = self.chip(swapped, side)
        room = self.room([*pads, *pins, *walls], **options)
        return PairLeg(room)([first], [last])

    def lengths(self, copper) -> list[float]:
        """The length of each track in mm, once both are joined and side by side."""
        for track, vias in zip(copper.tracks, copper.vias):
            changes = []
            for part, following in zip(track, track[1:]):
                self.assertEqual(part.end, following.start)
                if part.layer != following.layer:
                    changes.append(part.end)
            self.assertEqual(changes, list(vias))
        first, second = copper.tracks
        self.assertFalse(
            any(
                a.layer == b.layer and segments_near(a, b, self.RULES.pitch - 2)
                for a in first
                for b in second
            )
        )
        return [
            sum(
                math.dist((part.start.x, part.start.y), (part.end.x, part.end.y))
                for part in track
            )
            / 1e6
            for track in copper.tracks
        ]

    def test_a_connector_and_the_part_behind_it_get_a_short_leg(self):
        nets = {-1.25: "SBU", -0.75: N, -0.25: P, 0.25: N, 0.75: P, 1.25: "SBU2"}
        connector = [self.box(5, 15 + y, 1.15, 0.3, net) for y, net in nets.items()]
        ends = self.point(5, 14.75), self.point(5, 15.25)
        inner = Couple("J1", (FRONT,), ends, mm(0.15))
        for shift, longest in ((0, 4.33), (0.4, 4.5)):
            with self.subTest(shift=shift):
                pads, last = self.protector(9, 15 + shift)
                copper = PairLeg(self.room([*connector, *pads]))([inner], [last])
                self.assertLess(max(self.lengths(copper)), longest)

    def test_a_leg_goes_around_a_part_also_when_the_pins_are_swapped(self):
        wall = self.box(20, 12, 3, 9)
        for swapped, longest in ((False, 19), (True, 26)):
            with self.subTest(swapped=swapped):
                copper = self.across(wall, swapped=swapped)
                self.assertLess(max(self.lengths(copper)), longest)
                ends = self.chip(swapped)[1].ends
                self.assertEqual(tuple(track[-1].end for track in copper.tracks), ends)

    def turned(self, distance, width, rules, *walls):
        """The leg between two rows of pads that do not face each other, and the widest
        gap in mm that KiCad measures on it.

        Inputs:
            distance, width: between the pads of a row and of a pad, in mm.
        """
        pads, couples = [], []
        for name, x, y in (("U1", 5, 12), ("U2", 15, 18)):
            sides = (P, y - distance / 2), (N, y + distance / 2)
            pads += [self.box(x, at, 1.4, width, net) for net, at in sides]
            ends = tuple(self.point(x, at) for _, at in sides)
            couples.append(Couple(name, (FRONT,), ends, mm(width / 2) - LegRoom.RIM))
        copper = PairLeg(self.room([*pads, *walls], rules=rules))(
            *([one] for one in couples)
        )
        measured = [
            [
                part
                for part in track
                if not any(
                    GridRouter._intersects_box(part.start, part.start, pad, 0)
                    and GridRouter._intersects_box(part.end, part.end, pad, 0)
                    for pad in pads
                )
            ]
            for track in copper.tracks
        ]
        return (
            coupled_gap(tuple(measured), rules.width, [], 0, lambda line: False) / 1e6
        )

    def test_a_turn_beside_the_pads_keeps_the_largest_gap(self):
        free = PairRules((P, N), mm(0.15), mm(0.2), mm(0.2), mm(0.15), self.VIAS)
        tight = replace(free, widest=mm(0.25))
        # Copper that leaves the first row no room to go straight on.
        ahead = self.box(7.3, 12, 0.4, 1.2), self.box(3.9, 12, 0.4, 4)
        for distance, walls in ((0.5, ahead), (0.65, ()), (0.8, ())):
            with self.subTest(distance=distance):
                gap = self.turned(distance, 0.3, free, *walls)
                self.assertAlmostEqual(gap, distance - 0.15, delta=1e-5)
                self.assertLess(self.turned(distance, 0.3, tight, *walls), 0.2505)

    def test_pads_too_near_for_the_largest_gap_are_refused_with_the_rule(self):
        near = PairRules((P, N), mm(0.125), mm(0.21), mm(0.21), mm(0.2), self.VIAS)
        self.assertAlmostEqual(self.turned(0.4, 0.25, near), 0.275, delta=1e-5)
        with self.assertRaisesRegex(
            PairBlocked,
            "away from the pads of U1; a custom rule allows a gap of 0.25 mm at most, "
            "and some ways need 0.275 mm",
        ):
            self.turned(0.4, 0.25, replace(near, widest=mm(0.25)))

    def test_a_pad_or_via_between_two_tracks_parts_them(self):
        tracks = tuple(
            (Segment(self.point(10, y), self.point(14, y), FRONT),) for y in (15, 17)
        )
        rules = replace(self.RULES, widest=mm(0.2))
        along = self.box(12, 16, 5, 0.4)
        for name, wall, parted in (
            ("a pad beside all of it", along, True),
            ("a pad at one end", self.box(10, 16, 1, 0.4), False),
            ("a pad on the other side", replace(along, layers=(BACK,)), False),
            # KiCad looks for pads, vias and tracks, not for pours.
            ("a pour", replace(along, kind="shape"), False),
            ("the box around an arc", replace(along, kind="copper"), False),
            (
                "an opening in the solder mask",
                replace(
                    along,
                    kind="copper",
                    centerline=(self.point(9.7, 16), self.point(14.3, 16)),
                    copper_radius=mm(0.2),
                    boundary_only=True,
                ),
                False,
            ),
        ):
            with self.subTest(name):
                room = self.room([wall], (FRONT, BACK), rules)
                self.assertEqual(room(PairCopper(tracks)), parted)
        # Vias of the pair beside both ends, on tracks of the other layer.
        for off, parted in ((0.2, True), (0.8, False)):
            with self.subTest("vias of the pair", off=off):
                vias = tuple((self.point(x, 16),) for x in (10 - off, 14 + off))
                room = self.room([], (FRONT, BACK), rules)
                self.assertEqual(room(PairCopper(tracks, vias)), parted)
        # A via beside the line between two diagonal tracks, which its square meets.
        tracks = tuple(
            (Segment(self.point(x, y), self.point(x + 0.05, y + 0.05), FRONT),)
            for x, y in ((12, 15), (13.4, 13.6))
        )
        for x, parted in ((12.85, True), (12.975, False)):
            with self.subTest("a via beside diagonal tracks", x=x):
                via = replace(self.box(x, x + 1.6, 0.6, 0.6), kind="via")
                room = self.room([via], rules=rules)
                self.assertEqual(room(PairCopper(tracks)), parted)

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
        wide = PairRules((P, N), mm(0.8), mm(0.5), mm(0.2), mm(0.2), self.VIAS)
        with self.assertRaisesRegex(
            PairBlocked, "0.8 mm with a gap of 0.5 mm away from the pads of U"
        ) as refused:
            self.across(rules=wide)
        self.assertEqual(str(refused.exception)[-2:], refused.exception.part)

    def test_a_leg_starts_between_pads_far_apart(self):
        # A terminal block beside the edge of the board and a chip off its axis.
        pads = [self.box(5, 9.6, 2, 2, P), self.box(5, 17.22, 2, 2, N)]
        edge = self.box(0, 16, 1, 16)
        ends = self.point(5, 9.6), self.point(5, 17.22)
        pins, last = self.chip()
        copper = PairLeg(self.room([*pads, *pins, edge]))(
            [Couple("J1", (FRONT,), ends, mm(1))], [last]
        )
        self.assertLess(max(self.lengths(copper)), 30)

    def test_a_search_that_gave_up_does_not_claim_that_there_is_no_way(self):
        pads, first = self.protector(13.1375, 16)
        pins, last = self.chip()
        wall = self.box(20, 12, 3, 9)
        room = self.room([*pads, *pins, wall])
        room.body.max_expansions = 10
        leg = PairLeg(room)
        leg.FIRST_EXPANSIONS = 5
        with self.assertRaisesRegex(PairBlocked, "within the search limits"):
            leg([first], [last])

    def test_a_drilled_pad_of_the_other_net_keeps_its_hole_clearance(self):
        pads, first = self.protector(13.1375, 16)
        pins, last = self.chip()
        room = self.room([*pads, *pins])
        tracks = PairLeg(room)([first], [last])
        self.assertTrue(room(tracks))
        drilled = [
            replace(pad, min_track_clearance=mm(2)) if pad.net == N else pad
            for pad in pads
        ]
        room = self.room([*drilled, *pins])
        self.assertFalse(room(tracks))

    def test_another_net_keeps_the_clearance_of_its_own_class(self):
        near = self.box(20, 17.1, 1, 0.5)
        tracks = self.across(near)
        apart = replace(near, min_track_clearance=mm(3))
        pads = [*self.protector(13.1375, 16)[0], *self.chip()[0]]
        room = self.room([*pads, apart])
        self.assertFalse(room(tracks))
        self.assertTrue(room(self.across(apart)))

    def test_a_leg_changes_layers_to_a_part_on_the_other_side(self):
        wall = self.box(20, 12, 3, 9, layers=(FRONT, BACK))
        copper = self.across(wall, side=BACK, layers=(FRONT, BACK))
        self.assertLess(max(self.lengths(copper)), 19)
        self.assertEqual([len(vias) for vias in copper.vias], [1, 1])
        first, second = (vias[0] for vias in copper.vias)
        apart = math.dist((first.x, first.y), (second.x, second.y))
        self.assertAlmostEqual(apart, self.RULES.via_pitch, delta=3)
        self.assertEqual(
            tuple(track[-1].end for track in copper.tracks), self.chip()[1].ends
        )

    def test_a_leg_dives_under_a_wall_and_comes_back(self):
        wall = self.box(20, 16, 1, 16)
        with self.assertRaisesRegex(PairBlocked, "side by side on F.Cu$"):
            self.across(wall)
        copper = self.across(wall, layers=(FRONT, BACK))
        self.assertEqual([len(vias) for vias in copper.vias], [2, 2])
        self.assertLess(max(self.lengths(copper)), 20)

    def test_a_pair_folds_back_below_a_part_that_has_the_nets_the_other_way(self):
        # Ground behind the pads leaves only one way out of the ESD part.
        pads = [
            self.box(13, 15.5, 0.6, 0.5, P),
            self.box(13, 16.5, 0.6, 0.5, N),
            self.box(14.3, 16, 0.6, 0.5, "GND"),
            *self.chip(layer=BACK)[0],
        ]
        ends = self.point(13, 15.5), self.point(13, 16.5)
        first = Couple("D1", (FRONT,), ends, mm(0.25))
        room = self.room(pads, (FRONT, BACK))
        copper = PairLeg(room)([first], [self.chip(layer=BACK)[1]])
        self.assertLess(max(self.lengths(copper)), 21)
        way_out, way_back = (
            GridRouter._direction(part.start, part.end)
            for part in (
                next(p for p in reversed(copper.tracks[0]) if p.layer == FRONT),
                next(p for p in copper.tracks[0] if p.layer == BACK),
            )
        )
        self.assertIn((way_back - way_out) % 8, {3, 4, 5})

    def test_a_bend_on_a_pad_of_the_net_does_not_complete_a_dogleg(self):
        # The check of a saved board follows a track only from pad to pad.
        corners = (10, 17), (10, 16.6), (10.6, 16), (12, 16), (13, 15), (13, 12)
        track = tuple(
            Segment(self.point(*start), self.point(*end), FRONT)
            for start, end in zip(corners, corners[1:])
        )
        for size, clear in ((0.6, True), (1.2, False)):
            pad = self.box(10, 17, size, size, P)
            with self.subTest(size=size):
                room = self.room([pad])
                self.assertEqual(room(PairCopper((track, ()))), clear)

    def test_an_opening_drawn_in_the_solder_mask_is_no_earlier_track(self):
        """It has the net of the pad that it lays bare, at any angle."""
        ends = self.point(14, 15.9), self.point(15, 16.1)
        opening = Obstacle(
            self.point(13.9, 15.8),
            self.point(15.1, 16.2),
            (FRONT,),
            P,
            centerline=ends,
            copper_radius=mm(0.05),
            boundary_only=True,
        )
        track = Segment(self.point(14, 16), self.point(16, 16), FRONT)
        for widest in (None, mm(0.2)):
            room = self.room([opening], rules=replace(self.RULES, widest=widest))
            self.assertTrue(room(PairCopper(((track,), ()))))

    def test_a_leg_does_not_run_along_the_track_of_an_earlier_one(self):
        def track(*ends):
            """A level track of D+."""
            start, end = (self.point(x, 16) for x in ends)
            return Segment(start, end, FRONT)

        first = pair_tree._obstacles(
            self.RULES, PairCopper(((track(10, 14),), ())), (FRONT,)
        )
        for ends, clear in (((14, 18), True), ((13, 18), False)):
            with self.subTest(ends=ends):
                copper = PairCopper(((track(*ends),), ()))
                self.assertEqual(self.room(first)(copper), clear)

    def test_all_vias_of_a_leg_keep_their_distance(self):
        # The vias of two layer changes can come as near as those of one.
        room = self.room([], (FRONT, BACK))
        for distance, clear in ((0.79, False), (0.8, True)):
            first, second = self.point(10, 16), self.point(10 + distance, 16)
            for vias in (((first,), (second,)), ((first, second), ())):
                with self.subTest(distance=distance, vias=vias):
                    self.assertEqual(room(PairCopper(vias=vias)), clear)

    def test_the_tracks_stay_side_by_side_up_to_the_vias(self):
        plane = self.box(20, 16, 10, 14, layers=("In1.Cu",))
        copper = self.across(plane, side=BACK, layers=(FRONT, BACK))
        steps, loose = 50, 0
        for part in copper.tracks[0]:
            length = math.dist((part.start.x, part.start.y), (part.end.x, part.end.y))
            for step in range(steps):
                spot = Point(
                    part.start.x + (part.end.x - part.start.x) * step // steps,
                    part.start.y + (part.end.y - part.start.y) * step // steps,
                )
                # Between the exits of the two parts.
                if mm(17) < spot.x < mm(28) and not any(
                    segments_near(replace(part, start=spot, end=spot), mate, mm(0.36))
                    for mate in copper.tracks[1]
                    if mate.layer == part.layer
                ):
                    loose += length / steps
        self.assertLess(loose, mm(2.6))

    def test_vias_keep_their_distance_to_the_other_track_and_to_other_nets(self):
        obstacles = [*self.protector(13.1375, 16)[0], *self.chip(layer=BACK)[0]]
        copper = self.across(side=BACK, layers=(FRONT, BACK))
        self.assertTrue(self.room(obstacles, (FRONT, BACK))(copper))
        far = replace(self.RULES, vias=replace(self.VIAS, to_mate=mm(0.75)))
        self.assertFalse(self.room(obstacles, (FRONT, BACK), far)(copper))
        # Copper on a layer that the leg does not use still blocks a through via, the
        # outer one of the two as well.
        for via in (via for vias in copper.vias for via in vias):
            for distance, clear in ((0.49, False), (0.51, True)):
                x = via.x / 1e6 + distance + 0.1
                near = self.box(x, via.y / 1e6, 0.2, 0.2, layers=("In1.Cu",))
                room = self.room([*obstacles, near], (FRONT, BACK))
                with self.subTest(via=via, distance=distance):
                    self.assertEqual(room(copper), clear)
        # The hole may ask for more room than the copper around it.
        holes = replace(self.RULES, vias=replace(self.VIAS, clearance=mm(0.25)))
        self.assertFalse(self.room([*obstacles, near], (FRONT, BACK), holes)(copper))


if __name__ == "__main__":
    unittest.main()
