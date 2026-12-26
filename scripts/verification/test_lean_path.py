"""test_lean_path.py: check which copper of a new path its net needs.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import unittest

from pcb.net_routing.lean_path import lean_path
from pcb.net_routing.net_parts import NetParts
from pcb.route_optimizer import Via
from verification.test_net_routing import make_net, route, segment, site


class LeanPathTests(unittest.TestCase):
    """Tests of paths beside a track from (0, 0) to (10, 0) and pads at (5, 5), (5, 9)
    and, on the back, (8, 0), in mm."""

    LAYERS = ("F.Cu", "B.Cu")

    def lean(self, *segments, vias=()):
        """Cut a path down beside the track.

        Inputs:
            segments: its tracks.
            vias: places of its vias in mm.
        Outputs:
            The path, and what is left of it.
        """
        net = make_net("A", [(0, 0), (10, 0), (5, 5), (5, 9), (8, 0, "B.Cu")])
        track = route(segment((0, 0), (10, 0)))
        parts = NetParts.apart(net)
        parts = parts.joined(parts.of(0), 1, track, track)
        path = route(
            *segments, vias=tuple(Via(site(*at).point, *self.LAYERS) for at in vias)
        )
        return path, lean_path(path, net, parts.trees)

    def test_a_path_without_a_loop_stays_as_it_is(self):
        for name, path in (
            ("from the pad", (segment((0, 0), (5, 5)),)),
            ("from the track", (segment((5, 0), (5, 9)),)),
            ("past a pad", (segment((0, 0), (5, 5)), segment((5, 5), (5, 9)))),
        ):
            with self.subTest(name):
                before, after = self.lean(*path)
                self.assertIs(after, before)

    def test_a_path_starts_where_it_meets_the_track_last(self):
        _, left = self.lean(
            segment((0, 0), (0, -2)),
            segment((0, -2), (5, -2)),
            segment((5, -2), (5, 5)),
        )
        self.assertEqual(left.segments, (segment((5, 0), (5, 5)),))

    def test_a_pad_met_on_a_loop_stays_joined(self):
        _, left = self.lean(
            segment((10, 0), (10, 9)),
            segment((10, 9), (5, 9)),
            segment((5, 9), (2, 9)),
            segment((2, 9), (2, -3)),
            segment((2, -3), (5, -3)),
            segment((5, -3), (5, 5)),
        )
        self.assertEqual(
            left.segments,
            (
                segment((5, 9), (2, 9)),
                segment((2, 9), (2, 0)),
                segment((5, 0), (5, 5)),
            ),
        )

    def test_a_loop_of_the_path_itself_is_dropped(self):
        _, left = self.lean(
            segment((5, 9), (5, 5)),
            segment((5, 5), (8, 5)),
            segment((8, 5), (8, 7)),
            segment((8, 7), (6, 7)),
            segment((6, 7), (6, 0)),
        )
        self.assertEqual(
            left.segments,
            (
                segment((5, 9), (5, 5)),
                segment((5, 5), (6, 5)),
                segment((6, 5), (6, 0)),
            ),
        )

    def test_the_vias_of_a_loop_are_dropped(self):
        tracks = (
            segment((0, 0), (0, 2)),
            segment((0, 2), (4, 2), "B.Cu"),
            segment((4, 2), (4, -1)),
            segment((4, -1), (5, -1)),
        )
        _, left = self.lean(*tracks, segment((5, -1), (5, 5)), vias=((0, 2), (4, 2)))
        self.assertEqual((left.segments, left.vias), ((segment((5, 0), (5, 5)),), ()))

    def test_a_via_on_the_track_joins_a_path_below_it(self):
        _, left = self.lean(
            segment((0, 0), (0, -2), "B.Cu"),
            segment((0, -2), (5, -2), "B.Cu"),
            segment((5, -2), (5, 5), "B.Cu"),
            vias=((0, 0), (5, 0), (5, 5)),
        )
        self.assertEqual(left.segments, (segment((5, 0), (5, 5), "B.Cu"),))
        self.assertEqual(
            [via.at for via in left.vias], [site(5, 0).point, site(5, 5).point]
        )

    def test_a_via_joins_the_tracks_of_every_layer(self):
        path, left = self.lean(
            segment((0, 0), (0, 5), "In1.Cu"),
            segment((0, 5), (5, 5), "In1.Cu"),
            vias=((0, 0), (5, 5)),
        )
        self.assertIs(left, path)

    def test_a_via_joins_the_track_to_a_pad_below_it(self):
        _, left = self.lean(
            segment((0, 0), (0, 2)),
            segment((0, 2), (8, 2)),
            segment((8, 2), (8, 0)),
            vias=((8, 0),),
        )
        self.assertEqual(
            (left.segments, left.vias), ((), (Via(site(8, 0).point, *self.LAYERS),))
        )
