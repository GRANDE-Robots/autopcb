"""test_branches.py: check how the new copper of a net divides into branches.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import unittest

from pcb.net_routing.branches import NetBranches, NewTrack, NewVia


class BranchTests(unittest.TestCase):
    """Tests of branches between saved islands named by capital letters."""

    @staticmethod
    def copper(tracks: str, vias=(), **islands) -> NetBranches:
        """The branches of a net drawn on a grid of single digits.

        Inputs:
            tracks: words such as ``f12-34``, a track on the front from (1, 2) to
                (3, 4); ``b`` stands for the back. Each word is the track's UUID.
            vias: positions such as ``12``, which are also the UUIDs.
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
        return NetBranches(
            "NET",
            [
                NewTrack(word, place(word[0], word[1:3]), place(word[0], word[4:]), 2)
                for word in tracks.split()
            ],
            [NewVia(at, int(at[0]), int(at[1]), ("f", "b")) for at in vias],
            saved.get,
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
        ((pieces, *ends),) = net.straightened(kept)
        self.assertEqual({p.uuid for p in pieces}, {"f11-21", "f21-31", "f31-41"})
        self.assertEqual(set(ends), {(1, 1, "f"), (4, 1, "f")})
        self.assertEqual(net.straightened(net.branches), [])
        tied = net.straightened(kept, tied=[(2, 1, "f")])
        self.assertEqual([len(pieces) for pieces, *_ in tied], [2])

    def test_the_pieces_of_a_saved_track_that_no_branch_meets_become_one(self):
        net = self.copper("f21-22 f31-32", A="f21 f31", B="f22", C="f32")
        split = [
            tuple(NewTrack(str(x), (x, 1, "f"), (x + 1, 1, "f"), 2) for x in (1, 2, 3))
        ]
        self.assertEqual(net.straightened(net.branches, split), [])
        kept = [b for b in net.branches if b.items == {"f31-32"}]
        ((pieces, *ends),) = net.straightened(kept, split)
        self.assertEqual({p.uuid for p in pieces}, {"1", "2"})
        self.assertEqual(set(ends), {(1, 1, "f"), (3, 1, "f")})

    def test_a_corner_and_two_widths_stay_in_pieces(self):
        net = self.copper("f11-21 f21-22", A="f11", B="f22")
        self.assertEqual(net.straightened(net.branches), [])
        wide = NewTrack("wide", (2, 1, "f"), (3, 1, "f"), 5)
        net = NetBranches("NET", [net.tracks[0], wide], [], lambda place: None)
        self.assertEqual(net.straightened(net.branches), [])

    def test_a_ring_beside_an_island_ends(self):
        net = self.copper("f11-21 f21-22 f22-11", A="f55")
        self.assertEqual(self.named(net.branches), {"f11-21 f21-22 f22-11"})


if __name__ == "__main__":
    unittest.main()
