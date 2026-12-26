"""test_branches.py: check how the new copper of a net divides into branches.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import unittest

from pcb.net_routing.branches import NetBranches, NewTrack, NewVia


class BranchTests(unittest.TestCase):
    """Tests of branches between saved islands named by capital letters."""

    @staticmethod
    def copper(
        tracks: str, vias=(), pour: str = "", piece: str = "", **islands
    ) -> NetBranches:
        """The branches of a net drawn on a grid of single digits.

        Inputs:
            tracks: words such as ``f12-34``, a track on the front from (1, 2) to
                (3, 4); ``b`` stands for the back. Each word is the track's UUID.
            vias: positions such as ``12``, which are also the UUIDs.
            pour: the places of islands where only a pour is.
            piece: the places on a piece of a pour that touches no saved copper.
            islands: the places of each island, written like the ends of a track.
        """

        def place(layer, digits):
            """The place at two digits on a layer."""
            return int(digits[0]), int(digits[1]), layer

        saved = {
            place(word[0], word[1:]): name
            for name, words in islands.items()
            for word in words.split()
        }
        poured = {place(word[0], word[1:]) for word in pour.split()}
        return NetBranches(
            "NET",
            [
                NewTrack(word, place(word[0], word[1:3]), place(word[0], word[4:]), 2)
                for word in tracks.split()
            ],
            [NewVia(at, int(at[0]), int(at[1]), ("f", "b")) for at in vias],
            saved.get,
            dict.fromkeys((place(word[0], word[1:]) for word in piece.split()), 0).get,
            poured.__contains__,
        )

    @staticmethod
    def named(branches) -> set[str]:
        """The items of each branch as one sorted line."""
        return {" ".join(sorted(branch.items)) for branch in branches}

    def test_a_run_through_a_via_is_one_branch(self):
        net = self.copper("f11-21 f21-31 b31-41", ["31"], A="f11", B="b41")
        self.assertEqual(self.named(net.branches), {"31 b31-41 f11-21 f21-31"})
        self.assertEqual(net.joining(net.branches), net.branches)
        self.assertEqual(net.joined(net.branches), [("A", "B")])

    def test_new_copper_that_ends_on_the_same_piece_of_a_pour_is_joined(self):
        net = self.copper(
            "f11-21 f41-51", ["21", "41"], piece="b21 b41", A="f11", B="f51"
        )
        self.assertEqual(net.joining(net.branches), net.branches)
        self.assertEqual(net.joined(net.branches), [("A", "B")])
        # One end on the piece leads nowhere.
        net = self.copper("f11-21", ["21"], piece="b21", A="f11")
        self.assertEqual(net.joining(net.branches), ())

    def test_copper_divides_at_forks_and_at_saved_copper(self):
        net = self.copper(
            "f11-21 f21-31 f21-22 f31-41", A="f11", B="f31", C="f22", D="f41"
        )
        self.assertEqual(
            self.named(net.branches), {"f11-21", "f21-31", "f21-22", "f31-41"}
        )
        self.assertEqual(net.joined(net.branches), [("A", "B"), ("A", "C"), ("A", "D")])

    def test_what_leads_nowhere_goes_with_a_branch_that_is_left_out(self):
        # A and B lie on one side of the run from (2, 1) to (4, 1), C and D on the other.
        net = self.copper(
            "f11-21 f22-21 f21-41 f41-51 f41-42 f51-61",
            A="f11",
            B="f22",
            C="f51",
            D="f42",
            E="f61",
        )
        middle = next(b for b in net.branches if b.items == {"f21-41"})
        kept = net.joining(set(net.branches) - {middle})
        self.assertEqual(
            self.named(kept), {"f11-21", "f22-21", "f41-51", "f41-42", "f51-61"}
        )
        self.assertEqual(net.joined(kept), [("A", "B"), ("C", "D"), ("C", "E")])
        first = next(b for b in net.branches if b.items == {"f11-21"})
        kept = net.joining(set(net.branches) - {middle, first})
        self.assertEqual(self.named(kept), {"f41-51", "f41-42", "f51-61"})

    def test_what_is_left_beside_one_island_goes(self):
        net = self.copper("f11-21 f22-21 f21-31", A="f11 f22", B="f31")
        self.assertEqual(net.joining(net.branches), net.branches)
        beside = [b for b in net.branches if b.items != {"f21-31"}]
        self.assertEqual(net.joining(beside), ())

    def test_a_via_at_a_fork_stays_while_two_of_its_branches_do(self):
        net = self.copper("f11-21 f21-31 b21-22", ["21"], A="f11", B="f31", C="b22")
        self.assertEqual(self.named(net.branches), {"f11-21", "f21-31", "21 b21-22"})
        back = next(b for b in net.branches if "21" in b.items)
        kept = net.joining(set(net.branches) - {back})
        self.assertEqual(self.named(kept), {"f11-21", "f21-31"})
        net = self.copper("f11-21 b21-22", ["21"], A="f11", B="b22", C="b21")
        self.assertEqual(self.named(net.branches), {"21 f11-21", "b21-22"})

    def test_a_via_between_two_islands_is_a_branch(self):
        net = self.copper("", ["21"], A="f21", B="b21")
        self.assertEqual(self.named(net.branches), {"21"})
        self.assertEqual(net.joined(net.branches), [("A", "B")])

    def test_a_via_between_two_pours_that_saved_copper_joins_is_a_branch(self):
        net = self.copper("f11-22 b22-33", ["22", "33"], "f22 b22 b33 f33", A="f11")
        self.assertEqual(self.named(net.branches), {"22 33 b22-33 f11-22"})
        net = self.copper(
            "f11-22 b22-33",
            ["22", "33"],
            "f22 b22 b33 f33",
            A="f11",
            B="f22 b22 b33 f33",
        )
        self.assertEqual(self.named(net.branches), {"f11-22", "22", "b22-33", "33"})
        self.assertEqual(net.joining(net.branches), net.branches)

    def test_the_rest_of_an_arm_in_a_pour_goes_with_its_end(self):
        net = self.copper(
            "f11-21 f21-31 f21-22 f22-23 f23-33",
            pour="f21 f22 f23",
            A="f11",
            B="f31",
            C="f33",
            P="f21 f22 f23",
        )
        left = [branch for branch in net.branches if branch.items != {"f23-33"}]
        self.assertEqual(self.named(net.joining(left)), {"f11-21", "f21-31"})
        # With a saved pad or track at its end, it may join a piece that others cut off.
        net = self.copper("f11-21 f21-22", pour="f21", A="f11", P="f21 f22")
        self.assertEqual(net.joining(net.branches), net.branches)

    def test_a_track_whose_forks_are_gone_becomes_one_piece(self):
        net = self.copper(
            "f11-21 f21-31 f31-41 f41-51 f21-22 f31-32 f41-42 b11-12",
            ["41"],
            A="f11",
            B="f51",
            C="f22",
            D="f32",
            E="f42",
        )
        kept = [b for b in net.branches if b.items.isdisjoint({"f21-22", "f31-32"})]
        ((pieces, way),) = net.redrawn(kept)
        self.assertEqual({p.uuid for p in pieces}, {"f11-21", "f21-31", "f31-41"})
        self.assertEqual(set(way), {(1, 1, "f"), (4, 1, "f")})
        self.assertEqual(net.redrawn(net.branches), [])
        tied = net.redrawn(kept, tied=[(2, 1, "f")])
        self.assertEqual([len(pieces) for pieces, _ in tied], [2])

    def test_the_pieces_of_a_saved_track_that_no_branch_meets_become_one(self):
        net = self.copper("f21-22 f31-32", A="f21 f31", B="f22", C="f32")
        split = [
            tuple(NewTrack(str(x), (x, 1, "f"), (x + 1, 1, "f"), 2) for x in (1, 2, 3))
        ]
        self.assertEqual(net.redrawn(net.branches, split), [])
        kept = [b for b in net.branches if b.items == {"f31-32"}]
        ((pieces, way),) = net.redrawn(kept, split)
        self.assertEqual({p.uuid for p in pieces}, {"1", "2"})
        self.assertEqual(set(way), {(1, 1, "f"), (3, 1, "f")})

    def test_a_right_angle_that_a_fork_leaves_loses_its_corner(self):
        def line(name, *ends, width=2):
            """A track on the front between two places."""
            return NewTrack(name, *((*end, "f") for end in ends), width)

        def ways(*tracks, **options):
            """The ways that take the place of tracks, without their layer."""
            net = NetBranches("NET", tracks, [], {}.get, {}.get, set().__contains__)
            found = net.redrawn(net.branches, **options)
            return [[place[:2] for place in way] for _, way in found]

        east, north = line("east", (0, 0), (30, 0)), line("north", (30, 0), (30, 30))
        self.assertEqual(ways(east, north), [[(0, 0), (28, 0), (30, 2), (30, 30)]])
        self.assertEqual(ways(east, north, tied=[(30, 0, "f")]), [])
        # The way before the corner is in two pieces and the one after it short.
        first, second = line("first", (0, 0), (9, 0)), line("second", (9, 0), (30, 0))
        short = line("short", (30, 0), (30, 3))
        self.assertEqual(
            ways(first, second, short), [[(0, 0), (29, 0), (30, 1), (30, 3)]]
        )
        # Two corners in a row leave a part of the way between them.
        back = line("back", (30, 6), (0, 6), width=9)
        up = line("up", (30, 0), (30, 6), width=9)
        east = line("east", (0, 0), (30, 0), width=9)
        self.assertEqual(
            ways(east, up, back),
            [[(0, 0), (28, 0), (30, 2), (30, 4), (28, 6), (0, 6)]],
        )
        slope, down = line("slope", (0, 0), (9, 9)), line("down", (9, 9), (18, 0))
        self.assertEqual(ways(slope, down), [[(0, 0), (7, 7), (11, 7), (18, 0)]])

    def test_a_corner_with_a_side_of_a_nanometre_leaves_no_empty_track(self):
        for side, cut in ((1, (10, 1)), (2, (10, 1)), (3, (10, 1))):
            with self.subTest(side=side):
                tracks = (
                    NewTrack("first", (0, 0, "f"), (10, 0, "f"), 2),
                    NewTrack("other", (10, 0, "f"), (10, side, "f"), 2),
                )
                net = NetBranches("NET", tracks, [], {}.get, {}.get, set().__contains__)
                ((_, way),) = net.redrawn(net.branches)
                places = [(0, 0), (9, 0), cut, *([(10, side)] if side > 1 else [])]
                self.assertEqual(way, tuple((*at, "f") for at in places))

    def test_other_bends_and_two_widths_stay_in_pieces(self):
        for corner, width in (
            ((20, 10), 2),
            ((10, 20), 2),
            ((20, 0), 5),
            ((15, 30), 2),
        ):
            with self.subTest(corner=corner, width=width):
                tracks = (
                    NewTrack("first", (0, 0, "f"), (10, 0, "f"), 2),
                    NewTrack("other", (10, 0, "f"), (*corner, "f"), width),
                )
                net = NetBranches("NET", tracks, [], {}.get, {}.get, set().__contains__)
                square = corner == (10, 20)
                self.assertEqual(len(net.redrawn(net.branches)), square)

    def test_a_ring_beside_an_island_ends(self):
        net = self.copper("f11-21 f21-22 f22-11", A="f55")
        self.assertEqual(self.named(net.branches), {"f11-21 f21-22 f22-11"})


if __name__ == "__main__":
    unittest.main()
