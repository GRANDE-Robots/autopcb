"""test_cut_certificate.py: tests of the cut count that certifies unroutable nets.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import dataclasses
import itertools
import json
import math
import random
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pcbnew

from autopcb.native_worker import PlacementLimits
from pcb.board_cuts import BoardCuts, CutRelief
from pcb.cut_certificate import (
    Box,
    CutCertificate,
    CutCount,
    CutFamily,
    CutProblem,
    CutWeights,
)
from pcb.route_optimizer import mm
from pcb.routability import Routability
from verification import test_route_optimizer as boards


class Grid:
    """A one-layer test grid with blocked cells and two-pad nets on single cells."""

    def __init__(self, nx, ny, blocked, nets, *, pitch_steps=1):
        """Build the problem.

        Inputs:
            nx, ny: Grid size in cells.
            blocked: Blocked cells as (x, y).
            nets: Net name to its two pad cells.
            pitch_steps: Track centre spacing in grid steps.
        """
        self.nx, self.ny, self.blocked, self.nets = nx, ny, set(blocked), nets
        self.pitch_steps = pitch_steps
        self.problem = CutProblem(
            nx,
            ny,
            1,
            100,
            100 * pitch_steps,
            lambda net, layer, x, y: (x, y) not in self.blocked,
            {
                name: tuple(Box(x, y, x, y) for x, y in cells)
                for name, cells in nets.items()
            },
        )

    def paths(self, name):
        """Every simple 8-connected path of free cells between the net's two pads."""
        start, goal = self.nets[name]
        found, stack = [], [(start, (start,))]
        while stack:
            cell, path = stack.pop()
            if cell == goal:
                found.append(frozenset(path))
                continue
            for dx, dy in itertools.product((-1, 0, 1), repeat=2):
                step = (cell[0] + dx, cell[1] + dy)
                if (
                    (dx or dy)
                    and 0 <= step[0] < self.nx
                    and 0 <= step[1] < self.ny
                    and step not in self.blocked
                    and step not in path
                ):
                    stack.append((step, path + (step,)))
        return found

    def most_routable(self):
        """The most nets that route together with every pair of nets a pitch apart."""
        names = sorted(self.nets)
        options = {name: self.paths(name) for name in names}

        def clear(a, b):
            """Whether every cell of one path is a pitch away from the other."""
            return all(math.dist(p, q) >= self.pitch_steps for p in a for q in b)

        def extend(index, chosen):
            """The most nets routable from this index on, given the chosen paths."""
            if index == len(names):
                return len(chosen)
            best = extend(index + 1, chosen)
            for path in options[names[index]]:
                if all(clear(path, other) for other in chosen):
                    best = max(best, extend(index + 1, chosen + [path]))
            return best

        return extend(0, [])


class CutCertificateTests(unittest.TestCase):
    """Tests of the crossing count, the capacity, the search and the verifier."""

    def wall(self, gap_cells, nets, pitch_steps=1):
        """A 7 x 5 grid split by a wall at x = 3 with free cells at the given rows."""
        blocked = [(3, y) for y in range(5) if y not in gap_cells]
        pads = {f"N{i}": ((0, i), (6, i)) for i in range(nets)}
        return Grid(7, 5, blocked, pads, pitch_steps=pitch_steps)

    def test_nets_with_pads_on_both_sides_must_cross(self):
        grid = self.wall({2}, 3)
        count = CutCount(grid.problem)
        self.assertEqual(count.crossing(Box(0, 0, 3, 4)), ["N0", "N1", "N2"])
        self.assertEqual(count.crossing(Box(0, 0, 6, 4)), [])

    def test_a_net_with_a_pad_across_the_boundary_needs_no_track_across(self):
        grid = self.wall(set(), 1)
        pads = {"N0": (Box(0, 0, 0, 0), Box(6, 0, 6, 0), Box(2, 2, 4, 2))}
        problem = CutProblem(7, 5, 1, 100, 100, grid.problem.free, pads)
        self.assertEqual(CutCount(problem).crossing(Box(0, 0, 3, 4)), [])
        self.assertIsNone(CutCertificate(problem).best())

    def test_a_gap_holds_as_many_tracks_as_its_width_allows(self):
        count = CutCount(self.wall({1, 2, 3}, 1, pitch_steps=2).problem)
        self.assertEqual(count.gaps(Box(0, 0, 3, 4)), [3])
        self.assertEqual(count.capacity(Box(0, 0, 3, 4)), 3)

    def test_capacity_uses_the_spacing_of_the_crossing_nets_alone(self):
        problem = self.wall({1, 2, 3}, 2).problem
        region = Box(0, 0, 3, 4)
        self.assertEqual(CutCount(problem).capacity(region), 5)
        # Wide crossing nets: a narrow net that does not cross leaves them no room.
        wide = dataclasses.replace(
            problem,
            pads={**problem.pads, "X": (Box(0, 0, 0, 0), Box(1, 0, 1, 0))},
            rules_nm={"N0": (150, 50), "N1": (150, 50), "X": (50, 50)},
        )
        self.assertEqual(wide.pitch(["N0", "N1"]), 200)
        self.assertEqual(CutCount(wide).capacity(region), 3)
        # A net without rules falls back to the board-wide spacing.
        self.assertEqual(wide.pitch(["N0", "N2"]), 100)

    def test_wall_with_no_gap_certifies_every_crossing_net(self):
        search = CutCertificate(self.wall(set(), 3).problem)
        found = search.best()
        self.assertEqual(found["unroutable_at_least"], 3)
        self.assertEqual(found["capacity"], 0)
        self.assertTrue(search.verify(found))

    def test_a_part_box_finds_an_escape_bottleneck_no_single_pad_box_finds(self):
        ring = {
            (x, y)
            for x in range(1, 8)
            for y in range(1, 8)
            if x in (1, 7) or y in (1, 7)
        } - {(4, 1)}
        nets = {"A": ((2, 2), (0, 8)), "B": ((6, 2), (8, 8)), "C": ((4, 6), (8, 0))}
        grid = Grid(9, 9, ring, nets, pitch_steps=2)
        self.assertIsNone(CutCertificate(grid.problem).best())
        part = dataclasses.replace(grid.problem, groups=(Box(2, 2, 6, 6),))
        search = CutCertificate(part)
        found = search.best()
        self.assertEqual(found["region"], [1, 1, 7, 7])
        self.assertEqual((found["capacity"], found["unroutable_at_least"]), (2, 1))
        self.assertTrue(search.verify(found))

    def test_open_board_gives_no_certificate(self):
        self.assertIsNone(
            CutCertificate(Grid(7, 5, [], {"A": ((0, 0), (6, 4))}).problem).best()
        )

    def test_verifier_rejects_altered_or_malformed_certificates(self):
        search = CutCertificate(self.wall(set(), 3).problem)
        found = search.best()
        self.assertFalse(search.verify({**found, "capacity": found["capacity"] + 1}))
        self.assertFalse(search.verify({**found, "crossing": found["crossing"][:1]}))
        self.assertFalse(search.verify({**found, "region": [0, 0, 99, 4]}))
        self.assertFalse(search.verify({**found, "region": "all"}))

    def test_family_bound_never_exceeds_the_true_count_with_three_nets(self):
        rng, certified, gained = random.Random(11), 0, 0
        for _ in range(800):
            nx, ny = rng.randint(5, 6), rng.randint(3, 4)
            cells = [(x, y) for x in range(nx) for y in range(ny)]
            pads = rng.sample(cells, 6)
            blocked = [
                cell for cell in cells if cell not in pads and rng.random() < 0.4
            ]
            grid = Grid(
                nx,
                ny,
                blocked,
                {name: (pads[2 * k], pads[2 * k + 1]) for k, name in enumerate("ABC")},
            )
            search = CutCertificate(grid.problem)
            positive = search.positive()
            found, family = search.best(positive), CutFamily(search).best(positive)
            if found is None:
                continue
            certified += 1
            truth = 3 - grid.most_routable()
            self.assertLessEqual(family["unroutable_at_least"], truth, family)
            weighted = CutWeights(search).best(positive, family)
            if weighted:
                self.assertLessEqual(weighted["unroutable_at_least"], truth, weighted)
                self.assertTrue(CutWeights(search).verify(weighted))
            gained += family["unroutable_at_least"] > found["unroutable_at_least"]
        self.assertGreater(certified, 30)
        self.assertGreaterEqual(gained, 1)

    def test_bound_never_exceeds_the_true_count_on_random_grids(self):
        rng, certified = random.Random(7), 0
        for _ in range(3000):
            nx, ny = rng.randint(4, 5), rng.randint(3, 4)
            cells = [(x, y) for x in range(nx) for y in range(ny)]
            pads = rng.sample(cells, 4)
            blocked = [
                cell for cell in cells if cell not in pads and rng.random() < 0.35
            ]
            grid = Grid(
                nx,
                ny,
                blocked,
                {"A": (pads[0], pads[1]), "B": (pads[2], pads[3])},
                pitch_steps=rng.choice((1, 2)),
            )
            search = CutCertificate(grid.problem)
            positive = search.positive()
            found, family = search.best(positive), CutFamily(search).best(positive)
            if found is None:
                self.assertIsNone(family)
                continue
            certified += 1
            truth = 2 - grid.most_routable()
            self.assertLessEqual(found["unroutable_at_least"], truth, found)
            self.assertLessEqual(family["unroutable_at_least"], truth, family)
            self.assertGreaterEqual(
                family["unroutable_at_least"], found["unroutable_at_least"]
            )
            self.assertTrue(CutFamily(search).verify(family))
        self.assertGreater(certified, 20)

    def two_walls(self):
        """A 13 x 5 grid with two sealed walls, each crossed by its own two nets."""
        blocked = [(x, y) for x in (3, 9) for y in range(5)]
        pads = {
            "L0": ((0, 0), (5, 0)),
            "L1": ((0, 4), (5, 4)),
            "R0": ((7, 0), (12, 0)),
            "R1": ((7, 4), (12, 4)),
        }
        return CutCertificate(Grid(13, 5, blocked, pads).problem)

    def test_separate_bottlenecks_add_up_in_a_family(self):
        search = self.two_walls()
        positive = search.positive()
        family = CutFamily(search).best(positive)
        self.assertEqual(search.best(positive)["unroutable_at_least"], 2)
        self.assertEqual(family["crossing"], ["L0", "L1", "R0", "R1"])
        self.assertEqual((family["capacity"], family["unroutable_at_least"]), (0, 4))
        self.assertEqual(len(family["regions"]), 2)
        self.assertTrue(CutFamily(search).verify(family))

    def test_exact_search_beats_a_greedy_first_pick(self):
        positive = [
            {"region": [0, 0, 1, 1], "crossing": ["a", "b", "c", "d"], "capacity": 1},
            {"region": [1, 0, 2, 1], "crossing": ["a", "b", "e"], "capacity": 0},
            {"region": [2, 0, 3, 1], "crossing": ["c", "d", "f"], "capacity": 0},
        ]

        class Greedy(CutFamily):
            """The family search with the exact step turned off."""

            EXACT_REGIONS = 0

        self.assertEqual(Greedy(None).best(positive)["unroutable_at_least"], 5)
        family = CutFamily(None).best(positive)
        self.assertEqual(family["unroutable_at_least"], 6)
        self.assertEqual(family["regions"], [[1, 0, 2, 1], [2, 0, 3, 1]])

    def test_family_verifier_rejects_altered_families(self):
        search = self.two_walls()
        family, check = CutFamily(search).best(search.positive()), CutFamily(search)
        self.assertFalse(check.verify({**family, "unroutable_at_least": 5}))
        self.assertFalse(check.verify({**family, "regions": family["regions"][:1]}))
        self.assertFalse(check.verify({**family, "regions": [[0, 0, 99, 4]]}))
        self.assertFalse(check.verify({**family, "regions": []}))

    def test_half_weights_on_an_odd_cycle_prove_more_than_any_family(self):
        positive = [
            {"region": [i, 0, i + 1, 1], "crossing": pair, "capacity": 1}
            for i, pair in enumerate((["A", "B"], ["B", "C"], ["A", "C"]))
        ]
        family = CutFamily(None).best(positive)
        weighted = CutWeights(None).best(positive, family)
        self.assertEqual(family["unroutable_at_least"], 1)
        self.assertEqual(weighted["weights"], ["1/2", "1/2", "1/2"])
        self.assertEqual(
            (weighted["value"], weighted["unroutable_at_least"]), ("3/2", 2)
        )

    def test_weights_give_nothing_where_the_family_is_already_best(self):
        search = self.two_walls()
        positive = search.positive()
        family = CutFamily(search).best(positive)
        self.assertIsNone(CutWeights(search).best(positive, family))

    def pockets(self):
        """Three walled pockets, each with one gap and two nets of A, B and C.

        Each net has a pad in two pockets and each gap holds one track, so at most
        one net routes: two are unroutable, which no family of the pockets shows.
        """
        blocked = []
        for x0 in (0, 6, 12):
            for x, y in itertools.product(range(x0, x0 + 5), range(5)):
                ring = x in (x0, x0 + 4) or y in (0, 4)
                if ring and (x, y) != (x0 + 2, 4):
                    blocked.append((x, y))
        nets = {"A": ((2, 2), (13, 1)), "B": ((1, 1), (8, 2)), "C": ((7, 1), (14, 2))}
        return CutCertificate(Grid(17, 8, blocked, nets, pitch_steps=4).problem)

    def test_pockets_that_share_nets_are_proved_by_weights(self):
        search = self.pockets()
        positive = search.positive()
        family = CutFamily(search).best(positive)
        weighted = CutWeights(search).best(positive, family)
        self.assertEqual(family["unroutable_at_least"], 1)
        self.assertEqual(len(weighted["regions"]), 3)
        self.assertEqual(weighted["unroutable_at_least"], 2)
        self.assertTrue(CutWeights(search).verify(weighted))

    def test_weighted_verifier_rejects_altered_certificates(self):
        search = self.pockets()
        positive = search.positive()
        weighted = CutWeights(search).best(positive, CutFamily(search).best(positive))
        check = CutWeights(search)
        self.assertFalse(check.verify({**weighted, "unroutable_at_least": 3}))
        self.assertFalse(check.verify({**weighted, "weights": ["1", "1", "1"]}))
        self.assertFalse(check.verify({**weighted, "weights": ["1/2", "0", "1/2"]}))
        self.assertFalse(check.verify({**weighted, "weights": ["x", "1/2", "1/2"]}))
        self.assertFalse(check.verify({**weighted, "regions": weighted["regions"][:2]}))
        self.assertFalse(check.verify({**weighted, "regions": [[0, 0, 99, 4]] * 3}))


class BoardCutTests(unittest.TestCase):
    """Tests of the cut certificate on a KiCad board split by a wall of pads."""

    @staticmethod
    def pad(board, reference, net, at, through=False, size=1.0):
        """Add a one-pad part: a round pad, surface-mount or through-hole.

        Inputs:
            board: Board that receives the part and, if new, the net.
            reference: Reference of the part.
            net: Net of the pad.
            at: Position in mm.
            through: Whether the pad is plated through every copper layer.
            size: Pad diameter in mm.
        Failures:
            AssertionError when the pad would overlap a pad of another net, such
            as the fixture's J1 and J2 SIGNAL pads at (2, 2) and (8, 5) mm.
        """
        for other in board.GetPads():
            if other.GetNetname() == net:
                continue
            reach = (size + max(other.GetSize().x, other.GetSize().y) / 1e6) / 2
            centre = other.GetPosition()
            if math.dist(at, (centre.x / 1e6, centre.y / 1e6)) < reach:
                raise AssertionError(
                    f"{reference} at {at} mm overlaps "
                    f"{other.GetParentFootprint().GetReference()}"
                )
        if not board.FindNet(net):
            board.Add(pcbnew.NETINFO_ITEM(board, net))
        footprint, position = (
            pcbnew.FOOTPRINT(board),
            pcbnew.VECTOR2I(mm(at[0]), mm(at[1])),
        )
        footprint.SetReference(reference)
        footprint.SetPosition(position)
        pad = pcbnew.PAD(footprint)
        pad.SetNumber("1")
        pad.SetShape(pcbnew.PAD_SHAPE_CIRCLE)
        pad.SetSize(pcbnew.VECTOR2I(mm(size), mm(size)))
        if through:
            pad.SetDrillSize(pcbnew.VECTOR2I(mm(0.4), mm(0.4)))
            pad.SetAttribute(pcbnew.PAD_ATTRIB_PTH)
            pad.SetLayerSet(pcbnew.PAD.PTHMask())
        else:
            pad.SetAttribute(pcbnew.PAD_ATTRIB_SMD)
            pad.SetLayerSet(pcbnew.PAD.SMDMask())
        pad.SetPosition(position)
        pad.SetNetCode(board.FindNet(net).GetNetCode())
        footprint.Add(pad)
        board.Add(footprint)

    def test_fixture_refuses_a_pad_on_a_reserved_pad(self):
        with tempfile.TemporaryDirectory() as folder:
            board = pcbnew.LoadBoard(
                str(boards.RouteOptimizerTests.make_board(Path(folder)))
            )
            with self.assertRaisesRegex(AssertionError, "overlaps J1"):
                self.pad(board, "X1", "OTHER", (2, 2.3))

    def walled(self, folder, gap):
        """The fixture board with a through-hole wall at x = 5 mm and three nets across.

        Inputs:
            folder: Folder that receives the board file.
            gap: The y positions in mm of the two wall pads beside the gap.
        Outputs:
            The board: SIGNAL, A and B each have one pad on either side of the wall.
        """
        board = pcbnew.LoadBoard(
            str(boards.RouteOptimizerTests.make_board(Path(folder)))
        )
        for index, y in enumerate((0.5, 1.5, 2.5, *gap, 5.5, 6.5, 7.5)):
            self.pad(board, f"W{index + 1}", "OTHER", (5, y), through=True)
        self.pad(board, "A1", "A", (2, 4))
        self.pad(board, "A2", "A", (8, 3))
        self.pad(board, "B1", "B", (2, 6))
        self.pad(board, "B2", "B", (8, 7))
        return board

    def test_three_nets_through_a_one_track_gap_are_certified_on_one_layer(self):
        one_layer = {"route": {"layers": ["F.Cu"]}}
        with tempfile.TemporaryDirectory() as folder:
            board = self.walled(folder, (3.2, 4.8))
            # Each net alone has a route, so the single-net proof finds nothing.
            self.assertEqual(
                Routability(board, policy=one_layer).report()["unroutable"], []
            )
            report = BoardCuts(board, policy=one_layer).report()
            found = report["certificate"]
            self.assertEqual(found["crossing"], ["A", "B", "SIGNAL"])
            self.assertEqual((found["capacity"], found["unroutable_at_least"]), (1, 2))
            self.assertTrue(report["verified"])
            self.assertEqual(report["family"]["unroutable_at_least"], 2)
            self.assertTrue(report["family_verified"])
            # A coarser grid rounds the gap up to two tracks: a weaker bound, still safe.
            coarse = BoardCuts(board, policy=one_layer, step=mm(0.1)).report()
            self.assertEqual(coarse["certificate"]["unroutable_at_least"], 1)
            # The back layer doubles the gap.
            both = BoardCuts(board).report()["certificate"]
            self.assertEqual((both["capacity"], both["unroutable_at_least"]), (2, 1))

    def test_wide_crossing_tracks_are_certified_where_a_narrow_net_elsewhere_hid_them(
        self,
    ):
        wide = {
            "route": {"layers": ["F.Cu"]},
            "net_overrides": {net: {"width_mm": 0.4} for net in ("A", "B", "SIGNAL")},
        }
        with tempfile.TemporaryDirectory() as folder:
            board = self.walled(folder, (2.8, 5.2))
            problem = BoardCuts(board, policy=wide).problem()
            # The narrow wall net OTHER sets the board-wide spacing.
            self.assertIsNone(
                CutCertificate(dataclasses.replace(problem, rules_nm=None)).best()
            )
            report = BoardCuts(board, policy=wide).report()
            found = report["certificate"]
            self.assertEqual(found["crossing"], ["A", "B", "SIGNAL"])
            self.assertEqual((found["capacity"], found["unroutable_at_least"]), (2, 1))
            self.assertTrue(report["verified"])

    def test_relief_key_changes_with_a_net_class_width(self):
        with tempfile.TemporaryDirectory() as folder:
            board = self.walled(folder, (3.2, 4.8))
            before = CutRelief().key(board, {})
            board.GetAllNetClasses()["Default"].SetTrackWidth(mm(0.3))
            self.assertNotEqual(CutRelief().key(board, {}), before)

    def test_track_spacing_does_not_grow_with_a_coarse_grid(self):
        with tempfile.TemporaryDirectory() as folder:
            board = self.walled(folder, (2.5, 5.5))
            fine = BoardCuts(board).problem().pitch_nm
            coarse = BoardCuts(board, step=mm(1)).problem()
            self.assertEqual((coarse.step_nm, coarse.pitch_nm), (mm(1), fine))
            self.assertLess(fine, mm(1))
            self.assertIsNone(BoardCuts(board, step=mm(1)).report()["certificate"])

    def test_a_board_beyond_the_cell_limit_is_checked_on_a_coarser_grid(self):
        with tempfile.TemporaryDirectory() as folder:
            cuts = BoardCuts(self.walled(folder, (3.3, 4.7)))
            cuts.MAX_MASK_CELLS = 20_000
            report = cuts.report()
            self.assertLessEqual(cuts.fitted(20_000).mask_cells(), 20_000)
        self.assertEqual((report["step_mm"], report["coarsened_from_mm"]), (0.1, 0.05))
        self.assertEqual(report["certificate"]["unroutable_at_least"], 3)
        self.assertIn("0.10 mm grid instead of 0.05 mm", report["explanation"][0])

    def test_relief_names_the_wall_parts_and_not_the_parts_of_crossing_nets(self):
        with tempfile.TemporaryDirectory() as folder:
            board = self.walled(folder, (3.2, 4.8))
            report = BoardCuts(board, policy={"route": {"layers": ["F.Cu"]}}).report()
            self.assertEqual(
                [item["parts"] for item in report["relief"]],
                [[f"W{index}"] for index in range(1, 9)],
            )
            self.assertTrue(
                all(item["unroutable_at_least"] == 0 for item in report["relief"])
            )

    def test_relief_keeps_parts_that_were_already_left_out(self):
        one_layer = {"route": {"layers": ["F.Cu"]}}
        with tempfile.TemporaryDirectory() as folder:
            board = self.walled(folder, (3.2, 4.8))
            gone = board.FindFootprintByReference("B1").m_Uuid.AsString()
            report = BoardCuts(
                board, policy=one_layer, footprints={gone: None}
            ).report()
            # Without B1 only SIGNAL and A cross the one-track gap.
            self.assertEqual(report["certificate"]["crossing"], ["A", "SIGNAL"])
            self.assertEqual(report["certificate"]["unroutable_at_least"], 1)
            self.assertEqual(
                [item["parts"] for item in report["relief"]],
                [[f"W{index}"] for index in range(1, 9)],
            )

    def test_relief_tries_pairs_when_no_single_part_opens_the_cut(self):
        with tempfile.TemporaryDirectory() as folder:
            board = pcbnew.LoadBoard(
                str(boards.RouteOptimizerTests.make_board(Path(folder)))
            )
            # Each wall position holds two stacked parts, so one alone opens nothing.
            for index, y in enumerate((1, 3, 5, 7)):
                for copy in "AB":
                    self.pad(
                        board, f"W{index + 1}{copy}", "OTHER", (5, y), True, size=2.0
                    )
            self.pad(board, "A1", "A", (2, 4))
            self.pad(board, "A2", "A", (8, 3))
            report = BoardCuts(board).report()
            self.assertEqual(report["certificate"]["unroutable_at_least"], 2)
            self.assertEqual(
                [item["parts"] for item in report["relief"]],
                [[f"W{index}A", f"W{index}B"] for index in range(1, 5)],
            )

    def test_a_hole_clearance_wider_than_the_net_clearance_gives_no_false_bound(self):
        with tempfile.TemporaryDirectory() as folder:
            board = pcbnew.LoadBoard(
                str(boards.RouteOptimizerTests.make_board(Path(folder)))
            )
            board.GetDesignSettings().m_HoleClearance = mm(2)
            self.pad(board, "H1", "H", (2, 6.5), through=True)
            self.pad(board, "H2", "H", (8, 6.5), through=True)
            # H routes alone: its own pads, whatever their hole clearance, never block it.
            self.assertNotIn("H", Routability(board).report()["unroutable"])
            found = BoardCuts(board).report()["certificate"]
            self.assertTrue(found is None or "H" not in found["crossing"])

    def test_relief_is_kept_on_disk_for_the_next_process_and_keyed_by_placement(self):
        one_layer = {"route": {"layers": ["F.Cu"]}}
        with (
            tempfile.TemporaryDirectory() as folder,
            tempfile.TemporaryDirectory() as cache,
        ):
            board = self.walled(folder, (3.2, 4.8))
            with mock.patch.object(CutRelief, "FOLDER", Path(cache)):
                self.assertEqual(
                    sorted(CutRelief()(board, one_layer, "SIGNAL")),
                    [f"W{index}" for index in range(1, 9)],
                )
                self.assertEqual(len(list(Path(cache).glob("*.json"))), 1)
                # A fresh instance, as in a new process, reads the file and does not search.
                with mock.patch.object(
                    CutRelief, "regions", side_effect=AssertionError
                ):
                    self.assertEqual(len(CutRelief()(board, one_layer, "A")), 8)
                    self.assertEqual(
                        CutRelief()(board, one_layer, "OTHER"), frozenset()
                    )
                # Moving a part is a new placement and is searched again.
                wall = board.FindFootprintByReference("W1")
                wall.SetPosition(pcbnew.VECTOR2I(mm(5), mm(0.4)))
                CutRelief()(board, one_layer, "SIGNAL")
                self.assertEqual(len(list(Path(cache).glob("*.json"))), 2)
                # Beyond MAX_FILES the least recently used placements are deleted.
                with mock.patch.object(CutRelief, "MAX_FILES", 1):
                    wall.SetPosition(pcbnew.VECTOR2I(mm(5), mm(0.3)))
                    newest = CutRelief().key(board, one_layer)
                    CutRelief()(board, one_layer, "SIGNAL")
                self.assertEqual(
                    [path.stem for path in Path(cache).glob("*.json")], [newest]
                )

    def test_relief_is_found_when_it_cannot_be_kept_on_disk(self):
        with tempfile.TemporaryDirectory() as folder:
            board = self.walled(folder, (3.2, 4.8))
            taken = Path(folder) / "taken"
            taken.write_text("a file where the folder should be", encoding="utf-8")
            with mock.patch.object(CutRelief, "FOLDER", taken):
                relief = CutRelief()(board, {"route": {"layers": ["F.Cu"]}}, "SIGNAL")
        self.assertEqual(len(relief), 8)

    def test_relief_covers_every_region_of_the_family(self):
        one_layer = {"route": {"layers": ["F.Cu"]}}
        ring = [
            (round(7 + dx, 3), round(1.2 + dy, 3))
            for dx in (-0.8, 0, 0.8)
            for dy in (-0.8, 0, 0.8)
            if dx or dy
        ]
        with (
            tempfile.TemporaryDirectory() as folder,
            tempfile.TemporaryDirectory() as cache,
        ):
            board = self.walled(folder, (3.2, 4.8))
            for index, at in enumerate(ring):
                self.pad(board, f"R{index + 1}", "OTHER", at, through=True, size=0.9)
            self.pad(board, "D1", "D", (7, 1.2), size=0.5)
            self.pad(board, "D2", "D", (9.2, 1.2))
            report = BoardCuts(board, policy=one_layer).report()
            # The wall bounds A, B and SIGNAL; the sealed ring around D1 adds D.
            self.assertEqual(report["certificate"]["unroutable_at_least"], 2)
            self.assertEqual(report["family"]["unroutable_at_least"], 3)
            self.assertTrue(report["family_verified"])
            # A 0.1 mm grid rounds the ring open; the board fits at 0.05 mm.
            with mock.patch.object(CutRelief, "FOLDER", Path(cache)):
                ring_parts = CutRelief()(board, one_layer, "D")
                wall_parts = CutRelief()(board, one_layer, "SIGNAL")
            # R4 sits against the board edge, so leaving it out opens nothing.
            self.assertEqual(
                sorted(ring_parts), ["R1", "R2", "R3", "R5", "R6", "R7", "R8"]
            )
            self.assertEqual(sorted(wall_parts), [f"W{index}" for index in range(1, 9)])

    def test_relief_coarsens_the_grid_until_its_masks_fit(self):
        one_layer = {"route": {"layers": ["F.Cu"]}}
        walls = [f"W{index}" for index in range(1, 9)]
        with (
            tempfile.TemporaryDirectory() as folder,
            tempfile.TemporaryDirectory() as cache,
        ):
            board = self.walled(folder, (3.2, 4.8))
            cells = BoardCuts(board, policy=one_layer, step=mm(0.1)).mask_cells()
            fine = BoardCuts(board, policy=one_layer)
            self.assertEqual(fine.fitted(cells).model.step, mm(0.1))
            self.assertEqual(fine.fitted(cells - 1).model.step, mm(0.11))
            for limit in range(cells // 9, cells, cells // 7):
                step = fine.fitted(limit).model.step
                self.assertLessEqual(fine.mask_cells(step), limit)
                self.assertGreater(fine.mask_cells(step - mm(0.01)), limit)
            found = {}
            for limit in (cells - 1, cells // 4):
                with (
                    mock.patch.object(CutRelief, "FOLDER", Path(cache)),
                    mock.patch.object(CutRelief, "MAX_MASK_CELLS", limit),
                ):
                    found[limit] = sorted(CutRelief()(board, one_layer, "SIGNAL"))
        self.assertEqual(found[cells - 1], walls)
        self.assertEqual(found[cells // 4], [])

    def test_report_explains_the_crowded_area_in_plain_words(self):
        with tempfile.TemporaryDirectory() as folder:
            report = BoardCuts(self.walled(folder, (3.3, 4.7))).report()
            wide = BoardCuts(self.walled(folder, (2.5, 5.5))).report()
        first = report["explanation"][0]
        self.assertIn("3 nets (A, B, SIGNAL) must cross", first)
        self.assertIn("at least 3 of them cannot be routed as placed", first)
        self.assertIn("Moving W", report["explanation"][-1])
        self.assertIn("does not prove", wide["explanation"][0])

    def test_no_certificate_means_no_relief(self):
        with tempfile.TemporaryDirectory() as folder:
            report = BoardCuts(self.walled(folder, (2.5, 5.5))).report()
            self.assertEqual(report["relief"], [])

    def test_a_sealed_wall_certifies_every_crossing_net(self):
        with tempfile.TemporaryDirectory() as folder:
            found = BoardCuts(self.walled(folder, (3.3, 4.7))).report()["certificate"]
            self.assertEqual((found["capacity"], found["unroutable_at_least"]), (0, 3))

    def test_the_native_worker_reports_both_proofs_with_the_policy(self):
        with tempfile.TemporaryDirectory() as folder:
            board = Path(folder) / "walled.kicad_pcb"
            pcbnew.SaveBoard(str(board), self.walled(folder, (3.2, 4.8)))
            policy = Path(folder) / "autopcb.json"
            for values, bound in (
                ({"route": {"layers": ["F.Cu"]}}, 2),
                ({"route": {"layers": ["F.Cu"]}, "exclude_nets": ["A"]}, 1),
            ):
                policy.write_text(json.dumps(values), encoding="utf-8")
                report = PlacementLimits(board, str(policy)).run()
                self.assertEqual(report["routability"]["unroutable"], [])
                self.assertEqual(report["cuts"]["family"]["unroutable_at_least"], bound)

    def test_a_wide_gap_gives_no_certificate(self):
        with tempfile.TemporaryDirectory() as folder:
            board = self.walled(folder, (2.5, 5.5))
            self.assertIsNone(
                BoardCuts(board, policy={"route": {"layers": ["F.Cu"]}}).report()[
                    "certificate"
                ]
            )

    def pockets(self, folder):
        """A 27 x 10 mm board with three walled pockets on net OTHER, one track wide.

        Each pocket's wall is one through-hole part, so its pads form a group box,
        and a two-pad part inside each pocket joins two of nets A, B and C.

        Inputs:
            folder: Folder that receives the board file.
        Outputs:
            The board loaded back from its file.
        """
        board = pcbnew.BOARD()
        for name in ("OTHER", "A", "B", "C"):
            board.Add(pcbnew.NETINFO_ITEM(board, name))
        corners = ((0, 0), (27, 0), (27, 10), (0, 10))
        for start, end in zip(corners, corners[1:] + corners[:1]):
            edge = pcbnew.PCB_SHAPE(board)
            edge.SetShape(pcbnew.SHAPE_T_SEGMENT)
            edge.SetLayer(pcbnew.Edge_Cuts)
            edge.SetStart(pcbnew.VECTOR2I(mm(start[0]), mm(start[1])))
            edge.SetEnd(pcbnew.VECTOR2I(mm(end[0]), mm(end[1])))
            edge.SetWidth(mm(0.05))
            board.Add(edge)

        def part(reference, pads, through):
            """Add a part with pads given as (net, x mm, y mm)."""
            footprint = pcbnew.FOOTPRINT(board)
            footprint.SetReference(reference)
            footprint.SetPosition(pcbnew.VECTOR2I(mm(pads[0][1]), mm(pads[0][2])))
            for number, (net, x, y) in enumerate(pads, 1):
                pad = pcbnew.PAD(footprint)
                pad.SetNumber(str(number))
                pad.SetShape(pcbnew.PAD_SHAPE_CIRCLE)
                pad.SetSize(pcbnew.VECTOR2I(mm(1), mm(1)))
                if through:
                    pad.SetDrillSize(pcbnew.VECTOR2I(mm(0.4), mm(0.4)))
                    pad.SetAttribute(pcbnew.PAD_ATTRIB_PTH)
                    pad.SetLayerSet(pcbnew.PAD.PTHMask())
                else:
                    pad.SetAttribute(pcbnew.PAD_ATTRIB_SMD)
                    pad.SetLayerSet(pcbnew.PAD.SMDMask())
                pad.SetPosition(pcbnew.VECTOR2I(mm(x), mm(y)))
                pad.SetNetCode(board.FindNet(net).GetNetCode())
                footprint.Add(pad)
            board.Add(footprint)

        for i, (first, second) in enumerate((("A", "B"), ("B", "C"), ("C", "A"))):
            x0 = 1 + 8.5 * i
            ring = [(x0 + dx, 1) for dx in range(7)]
            ring += [(x0 + dx, 7) for dx in (0, 1, 2.2, 3.8, 5, 6)]
            ring += [(x0 + dx, y) for dx in (0, 6) for y in range(2, 7)]
            part(f"W{i + 1}", [("OTHER", x, y) for x, y in ring], True)
            part(f"U{i + 1}", [(first, x0 + 1.2, 2.2), (second, x0 + 4.8, 5.8)], False)
        path = Path(folder) / "pockets.kicad_pcb"
        board.Save(str(path))
        return pcbnew.LoadBoard(str(path))

    def test_pockets_sharing_nets_are_proved_by_weights_on_a_board(self):
        with tempfile.TemporaryDirectory() as folder:
            board = self.pockets(folder)
            report = BoardCuts(board, policy={"route": {"layers": ["F.Cu"]}}).report()
        self.assertEqual(report["family"]["unroutable_at_least"], 1)
        weighted = report["weighted"]
        self.assertEqual(weighted["weights"], ["1/2", "1/2", "1/2"])
        self.assertEqual(weighted["crossing"], ["A", "B", "C"])
        self.assertEqual(weighted["unroutable_at_least"], 2)
        self.assertTrue(report["weighted_verified"])
        self.assertIn("Weighting 3 crowded areas", " ".join(report["explanation"]))


if __name__ == "__main__":
    unittest.main()
