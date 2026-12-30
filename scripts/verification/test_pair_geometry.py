"""test_pair_geometry.py: check the exact geometry of two tracks side by side.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import math
import random
import unittest

from pcb.net_routing.pair_geometry import (
    Lane,
    Launch,
    coupled_gap,
    coupled_tracks,
    segments_near,
)
from pcb.grid.copper import Segment
from pcb.grid.headings import DIRECTIONS
from pcb.grid.points import Point
from pcb.grid.router import GridRouter
from pcb.grid.units import mm


class LaneTests(unittest.TestCase):
    """The arithmetic of directed lines at multiples of 45 degrees."""

    def test_a_positive_distance_lies_to_the_right_of_every_heading(self):
        for heading, (dx, dy) in enumerate(DIRECTIONS):
            with self.subTest(heading=heading):
                lane = Lane.through(Point(0, 0), heading)
                foot = lane.beside(mm(1)).foot(Point(0, 0))
                # With y down, the right of (dx, dy) is (-dy, dx).
                self.assertGreater(foot.x * -dy + foot.y * dx, 0)
                self.assertAlmostEqual(math.hypot(foot.x, foot.y), mm(1), delta=2)

    def test_crossings_and_feet_lie_exactly_on_their_lanes(self):
        chance = random.Random(1)
        for _ in range(500):
            place, other = (
                Point(chance.randrange(10**8), chance.randrange(10**8))
                for _ in range(2)
            )
            heading, distance = chance.randrange(8), chance.randrange(1, 10**7)
            lane = Lane.through(place, heading)
            crossing = Lane.through(other, (heading + chance.choice((1, 7))) % 8)
            meet = lane.meet(crossing)
            self.assertEqual(Lane.through(meet, lane.heading), lane)
            self.assertEqual(Lane.through(meet, crossing.heading), crossing)
            self.assertEqual(Lane.through(lane.foot(other), heading), lane)
            self.assertEqual(lane.reverse().reverse(), lane)
            foot = lane.beside(distance).foot(place)
            apart = math.dist((foot.x, foot.y), (place.x, place.y))
            self.assertGreaterEqual(apart, distance)
            self.assertLess(apart, distance + 1.5)


class CoupledTracksTests(unittest.TestCase):
    """The two tracks that are drawn along a centre line."""

    HALF = mm(0.175)

    @staticmethod
    def launch(spacing, heading=0, reach=0, room=0):
        """A launch from two pads above each other at x = 0; ``spacing`` in mm."""
        ends = Point(0, mm(spacing / 2)), Point(0, -mm(spacing / 2))
        return Launch(ends, "F.Cu", room, heading, reach)

    def far(self, spacing=0.5):
        """A launch at x = 20 mm that looks back at the other one."""
        ends = Point(mm(20), mm(spacing / 2)), Point(mm(20), -mm(spacing / 2))
        return Launch(ends, "F.Cu", 0, 4)

    def assert_side_by_side(self, tracks, gap=2 * HALF):
        """Both tracks are joined, at 45-degree angles and ``gap`` nm apart."""
        for track in tracks:
            for part in track:
                GridRouter._direction(part.start, part.end)
            for part, following in zip(track, track[1:]):
                self.assertEqual(part.end, following.start)
        self.assertFalse(
            any(segments_near(a, b, gap - 2) for a in tracks[0] for b in tracks[1])
        )

    def test_a_bend_in_the_launch_is_no_staircase_at_any_pad_spacing(self):
        for spacing in (0.4, 0.5, 0.65, 1.27, 1.9, 2.54):
            with self.subTest(spacing=spacing):
                start = Lane.through(Point(mm(2), 0), 1)
                tracks = coupled_tracks.start(
                    self.launch(spacing), start, self.HALF, Point(mm(5), mm(3))
                )
                self.assert_side_by_side(tracks)
                for track in tracks:
                    self.assertEqual(GridRouter.staircase_count(list(track)), 0)

    def test_a_taper_leads_from_wide_pads_to_a_straight_lane(self):
        lane = Lane.through(Point(0, 0), 0)
        for reach, runs in ((0, 3), (mm(0.5), 5)):
            with self.subTest(reach=reach):
                first = self.launch(1.9, reach=reach)
                last = Launch(self.far(1.9).ends, "F.Cu", 0, 4, reach)
                tracks = coupled_tracks(first, [lane], last, self.HALF)
                self.assertEqual([len(track) for track in tracks], [runs, runs])
                self.assert_side_by_side(tracks)
                self.assertEqual(tracks[0][0].start, first.ends[0])
                self.assertEqual(tracks[0][-1].end, last.ends[0])

    def test_a_track_starts_beside_the_centre_of_a_pad_that_has_the_room(self):
        lane = Lane.through(Point(0, 0), 0)
        ends = (
            self.launch(0.5, room=mm(0.1)),
            Launch(self.far().ends, "F.Cu", mm(0.1), 4),
        )
        tracks = coupled_tracks(ends[0], [lane], ends[1], self.HALF)
        self.assertEqual([len(track) for track in tracks], [1, 1])
        self.assertEqual(tracks[0][0].start, Point(0, self.HALF))

    def test_a_run_that_would_go_backwards_is_refused(self):
        lane = Lane.through(Point(0, 0), 0)
        close = Launch(
            tuple(Point(mm(0.5), p.y) for p in self.far(1.9).ends), "F.Cu", 0, 4
        )
        self.assertIsNone(coupled_tracks(self.launch(1.9), [lane], close, self.HALF))

    def test_any_centre_line_keeps_the_gap_and_the_angles(self):
        chance, drawn = random.Random(7), 0
        for _ in range(400):
            half = chance.randrange(mm(0.1), mm(0.3))
            heading, place, body = 0, Point(mm(3), 0), []
            for run in range(chance.randrange(1, 6)):
                heading = (heading + (chance.choice((1, 7)) if run else 0)) % 8
                body.append(Lane.through(place, heading))
                place = body[-1].ahead(place, chance.randrange(mm(0.8), mm(5)))
            back = Lane.through(place, (heading + 4) % 8)
            pads = [back.beside(side * mm(0.95)).foot(place) for side in (-1, 1)]
            tracks = coupled_tracks(
                self.launch(1.9),
                body,
                Launch(tuple(pads), "F.Cu", 0, back.heading),
                half,
            )
            if tracks:
                drawn += 1
                self.assert_side_by_side(tracks, 2 * half)
        self.assertGreater(drawn, 200)


class CoupledGapTests(unittest.TestCase):
    """The gap that KiCad's check of a pair measures, on tracks 0.15 mm wide."""

    @staticmethod
    def gap(firsts, seconds) -> float:
        """The gap in mm between two nets, each given as lines of (x, y) in mm."""
        tracks = [
            [Segment(*(Point(mm(x), mm(y)) for x, y in ends), "F.Cu") for ends in net]
            for net in (firsts, seconds)
        ]
        return coupled_gap(tuple(tracks), mm(0.15), [], 0, lambda line: False) / 1e6

    def test_only_parallel_tracks_that_lie_side_by_side_are_measured(self):
        for name, first, second, gap in (
            ("beside", ((0, 0), (5, 0)), ((8, 0.65), (3, 0.65)), 0.5),
            ("far away", ((0, 0), (5, 0)), ((3, 9.15), (8, 9.15)), 9),
            ("diagonal", ((0, 0), (5, 5)), ((4, 2), (6, 4)), math.sqrt(2) - 0.15),
            ("one after the other", ((0, 0), (5, 0)), ((5, 0.65), (8, 0.65)), 0),
            ("in one line", ((0, 0), (5, 0)), ((6, 0), (8, 0)), 0),
            ("converging", ((0, 0), (1, 1)), ((0, 3), (1, 2)), 0),
        ):
            with self.subTest(name):
                self.assertAlmostEqual(self.gap([first], [second]), gap, delta=2e-6)

    def test_a_track_between_two_others_parts_them(self):
        outer, far = ((0, 0), (5, 0)), ((0, 0.9), (5, 0.9))
        self.assertAlmostEqual(self.gap([outer], [((0, 0.3), (5, 0.3)), far]), 0.15)
        # KiCad may look at the end that this one leaves open.
        self.assertAlmostEqual(self.gap([outer], [((1, 0.3), (5, 0.3)), far]), 0.75)
        # A track that meets one of the two there does not part them.
        self.assertAlmostEqual(self.gap([outer], [((0, -1), (0, 0.3)), far]), 0.75)


class SegmentsNearTests(unittest.TestCase):
    """The distance between the centre lines of two segments."""

    def test_crossing_and_close_segments_are_near(self):
        def line(*places) -> Segment:
            """A segment between two places in mm."""
            return Segment(*(Point(mm(x), mm(y)) for x, y in places), "F.Cu")

        base = line((0, 0), (4, 0))
        self.assertTrue(segments_near(base, line((1, -1), (1, 1)), 0))
        self.assertTrue(segments_near(base, line((5, 0), (6, 0)), mm(1)))
        self.assertFalse(segments_near(base, line((5, 0), (6, 0)), mm(1) - 1))


if __name__ == "__main__":
    unittest.main()
