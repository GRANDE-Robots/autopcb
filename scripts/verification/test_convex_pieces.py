"""test_convex_pieces.py: test the splitting of polygons into convex ones.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import math
import random
import time
import unittest

from pcb.convex_pieces import convex_pieces
from pcb.grid.obstacle import Obstacle
from pcb.grid.points import Point


class ConvexPiecesTests(unittest.TestCase):
    """The pieces of a polygon are convex and cover it exactly."""

    @staticmethod
    def area(corners) -> float:
        """Area of a polygon, positive for one way round and negative for the other."""
        following = [*corners[1:], corners[0]]
        return sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(corners, following)) / 2

    @staticmethod
    def inside(corners, x: float, y: float) -> bool:
        """Whether a position is inside a polygon, by counting the edges beside it."""
        result = False
        for (ax, ay), (bx, by) in zip(corners, [*corners[1:], corners[0]]):
            if (ay > y) != (by > y) and x < ax + (bx - ax) * (y - ay) / (by - ay):
                result = not result
        return result

    def check(self, corners) -> list:
        """Split a polygon, check the pieces against it and return them."""
        pieces = convex_pieces(list(corners))
        self.assertEqual(
            sum(abs(self.area(piece)) for piece in pieces), abs(self.area(corners))
        )
        xs, ys = zip(*corners)
        generator = random.Random(1)
        for _ in range(200):
            x = generator.uniform(min(xs), max(xs)) + 1 / 7
            y = generator.uniform(min(ys), max(ys)) + 1 / 7
            self.assertEqual(
                sum(self.inside(piece, x, y) for piece in pieces),
                self.inside(corners, x, y),
            )
        for piece in pieces:
            # An obstacle only accepts a convex outline without straight corners.
            xs, ys = zip(*piece)
            Obstacle(
                Point(min(xs), min(ys)),
                Point(max(xs), max(ys)),
                ("F.Cu",),
                outline=tuple(Point(*corner) for corner in piece),
            )
        return pieces

    def test_a_convex_polygon_stays_whole(self):
        square = [(0, 0), (50, 0), (100, 0), (100, 100), (0, 100)]
        for corners in (square, square[::-1]):
            (piece,) = self.check(corners)
            self.assertEqual(len(piece), 4)

    def test_an_l_takes_two_pieces(self):
        corners = [(0, 0), (100, 0), (100, 20), (20, 20), (20, 100), (0, 100)]
        self.assertEqual(len(self.check(corners)), 2)

    def test_a_hole_joined_by_a_slit_stays_open(self):
        ring = [(0, 0), (90, 0), (90, 90), (0, 90)]
        hole = [(30, 30), (30, 60), (60, 60), (60, 30)]
        corners = [*ring, ring[0], *hole, hole[0]]
        pieces = self.check(corners)
        self.assertFalse(any(self.inside(piece, 45, 45) for piece in pieces))

    def test_corners_that_touch_leave_the_ground_between_them_open(self):
        arms = [(24, 8), (20, 8), (4, 12), (12, 16), (20, 20), (24, 20), (4, 12)]
        square = [(0, 0), (90, 0), (90, 90), (0, 90)]
        corner = [(20, 40), (40, 20), (0, 0)]
        for corners in (arms, [square[0], *corner, *square[1:]]):
            for ring in (corners, corners[::-1]):
                with self.subTest(ring=ring):
                    self.check([(x * 1000, y * 1000) for x, y in ring])

    def test_a_round_outline_of_a_thousand_corners_is_split_within_seconds(self):
        turns = [2 * math.pi * step / 1000 for step in range(1000)]
        corners = [(round(3e7 * math.cos(t)), round(3e7 * math.sin(t))) for t in turns]
        started = time.process_time()
        self.assertEqual(len(convex_pieces(corners)), 1)
        self.assertLess(time.process_time() - started, 5)

    def test_random_stars_are_covered_exactly(self):
        generator = random.Random(9)
        for _ in range(60):
            count = generator.randrange(4, 40)
            corners = []
            for step in range(count):
                angle = 2 * math.pi * step / count
                reach = generator.randrange(200, 100_000)
                corners.append(
                    (round(reach * math.cos(angle)), round(reach * math.sin(angle)))
                )
            self.check(corners)

    def test_what_cannot_be_cut_up_is_covered_by_its_hull(self):
        bow_tie = [(0, 0), (100, 100), (100, 0), (0, 100)]
        pieces = convex_pieces(bow_tie)
        for x, y in ((5, 50), (95, 50)):
            self.assertTrue(any(self.inside(piece, x, y) for piece in pieces))
