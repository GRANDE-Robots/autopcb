"""test_negotiation.py: check the grid planner that negotiates all nets together.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from collections import defaultdict
import heapq
import itertools
import math
import random
import unittest

from pcb.net_routing.congestion import Claims, CopperSize, GridShape, Prices
from pcb.net_routing.negotiation import NegotiatedPlan
from pcb.net_routing.tree_growth import PlanningNet, TreeGrowth


class PlanningCase:
    """A small planning grid drawn as text and the nets on it.

    ``#`` blocks every net. A letter is an island of the net with that name; the other
    nets may not enter it.
    """

    def __init__(
        self,
        *layers: tuple[str, ...],
        reach: float = 1.5,
        via: float = 6.0,
        widths: dict[str, float] | None = None,
    ):
        """Read the drawing.

        Inputs:
            layers: rows of each layer.
            reach: distance in cells that copper of different nets must exceed.
            via: cost of a via in cells of travel.
            widths: track widths in cells, which come on top of the reach. A net that is
                not named has lines without a width.
        """
        self.shape = GridShape(len(layers[0][0]), len(layers[0]), len(layers))
        self.reach, self.widths = reach, widths or {}
        text = "".join("".join(rows) for rows in layers)
        area = self.shape.area
        names = sorted(set(text) - set(".#"))
        self.nets = tuple(
            PlanningNet(
                name,
                bytearray(mark not in (".", name) for mark in text),
                bytearray(
                    any(text[base + cell] != "." for base in range(0, len(text), area))
                    for cell in range(area)
                ),
                tuple(
                    frozenset((state,))
                    for state, mark in enumerate(text)
                    if mark == name
                ),
                (1.0,) * len(layers),
                via,
                CopperSize(self.widths.get(name, 0.0), 0.0, reach),
            )
            for name in names
        )

    def __call__(self, expired=lambda: False, leave_out=False):
        """Plan the nets."""
        return NegotiatedPlan(self.shape)(self.nets, expired, leave_out=leave_out)

    def spacing(self, result) -> float:
        """Smallest distance in cells between the lines of two nets on a layer.

        Lines on a grid are closest at a grid point of one of them or in the middle of
        a diagonal step.
        """
        area, columns = self.shape.area, self.shape.columns
        placed = {}
        for name, links in result.connections.items():
            points = placed[name] = set()
            for link in links:
                path = [
                    (s // area, s % columns, s % area // columns) for s in link.states
                ]
                points.update(path)
                points.update(
                    (one[0], (one[1] + two[1]) / 2, (one[2] + two[2]) / 2)
                    for one, two in zip(path, path[1:])
                )
        return min(
            math.hypot(a[1] - b[1], a[2] - b[2])
            for one, other in itertools.combinations(placed, 2)
            for a in placed[one]
            for b in placed[other]
            if a[0] == b[0]
        )


class NegotiationTests(unittest.TestCase):
    """Tests of the plan, its order and what it says when it fails."""

    # Alone, both nets take the upper gap, which holds one track.
    TWO_GAPS = (
        "......#......",
        "A...........A",
        "......#......",
        "B.....#.....B",
        *("......#......",) * 6,
        ".............",
        "......#......",
    )

    def test_nets_that_want_one_gap_settle_on_two(self):
        case = PlanningCase(self.TWO_GAPS)
        result = case()
        self.assertTrue(result.converged)
        self.assertGreater(result.shared_states[0], 0)
        self.assertEqual(result.shared_states[-1], 0)
        self.assertGreaterEqual(case.spacing(result), 2)

    def test_copper_at_exactly_the_reach_is_too_close(self):
        rows = ("A...A", ".....", "B...B")
        self.assertTrue(PlanningCase(rows, reach=1.99)().converged)
        self.assertFalse(PlanningCase(rows, reach=2)().converged)

    def test_two_nets_do_not_cross_between_the_grid_points(self):
        # The nets change sides. On one layer, only one of them can.
        crossed = ("A..B", "....", "....", "B..A")
        case = PlanningCase(crossed, reach=0.999)
        self.assertFalse(case().converged)
        case = PlanningCase(crossed, ("....",) * 4, reach=0.999)
        result = case()
        self.assertTrue(result.converged)
        self.assertGreater(case.spacing(result), 0.999)

    def test_a_diagonal_step_keeps_clear_of_a_grid_point_beside_it(self):
        # The short way of net A passes 0.71 cells from the pad of net B.
        case = PlanningCase(("AB.B", ".A..", "...."), reach=0.999)
        result = case()
        self.assertTrue(result.converged)
        self.assertGreater(case.spacing(result), 0.999)
        case = PlanningCase(("AB.B", ".A..", "...."), reach=0.7)
        self.assertEqual(len(case().connections["A"][0].states), 2)

    def test_only_a_wide_net_needs_more_room(self):
        # The gap is four rows high. A wide track keeps two rows from the next one.
        rows = (
            "A.....#.....A",
            ".............",
            ".............",
            "B...........B",
            ".............",
            "......#......",
            "C.....#.....C",
        )
        for wide, fits in (("C", True), ("ABC", False)):
            with self.subTest(wide=wide):
                case = PlanningCase(rows, reach=0.9, widths=dict.fromkeys(wide, 0.8))
                self.assertEqual(case().converged, fits)

    def test_a_path_goes_straight_where_costs_tie(self):
        case = PlanningCase(("A.........", *("..........",) * 4, ".........A"))
        (link,) = case().connections["A"]
        steps = [last - first for first, last in zip(link.states, link.states[1:])]
        bends = sum(first != last for first, last in zip(steps, steps[1:]))
        self.assertEqual((len(steps), bends), (9, 1))

    def test_each_connection_is_the_cheapest_beside_contested_places(self):
        generator = random.Random(5)
        for _ in range(60):
            case = PlanningCase(*(("." * 9,) * 7,) * 2)
            shape, states = case.shape, range(2 * case.shape.area)
            # Pads that lie close together share places.
            ends = [
                frozenset(generator.choices(states, k=2)),
                *(
                    frozenset((state, state + 1))
                    for state in [generator.randrange(2 * shape.area - 2)] * 2
                ),
                frozenset(generator.choices(states, k=1)),
            ]
            ends[2] = frozenset(state + 1 for state in ends[2])
            net = PlanningNet(
                "A",
                bytearray(generator.random() < 0.3 for _ in states),
                bytearray(generator.random() < 0.3 for _ in range(shape.area)),
                tuple(ends),
                (1.0, 1.5),
                4.0,
                CopperSize(0.0, 0.0, 1.5),
            )
            claims, prices = Claims(shape, {"A": net.size}), Prices(shape, 2.0)
            tracks, _ = claims.counts("A")
            for place in range(2 * len(states)):
                tracks[place] = int(generator.random() < 0.2)
                prices.tracks[place] = generator.choice((0.0, 0.0, 1.5))
            given_up = set()
            tree = TreeGrowth(shape)(net, claims, prices, lambda: False, given_up, True)
            links = tuple(
                self.links(net, shape, frozenset().union(*ends), claims, prices)
            )
            lengths = {(first, last): cost for first, last, cost in links}
            waiting = {link.island for link in tree or ()}
            joined = set().union(*(ends[i] for i in {0, 1, 2, 3} - waiting - given_up))
            for link in tree or ():
                costs = self.costs(joined, links)
                self.assertAlmostEqual(
                    sum(lengths[step] for step in zip(link.states, link.states[1:])),
                    min(costs.get(s, math.inf) for i in waiting for s in ends[i]),
                )
                self.assertIn(link.states[0], joined)
                joined |= ends[link.island].union(link.states)
                waiting.remove(link.island)
            if tree:
                apart = frozenset().union(*(ends[index] for index in given_up))
                self.assertFalse(apart & self.costs(joined, links).keys())

    @staticmethod
    def costs(starts, links) -> dict[int, float]:
        """Cheapest cost of every state that can be reached.

        Inputs:
            starts: states that cost nothing.
            links: allowed steps with their cost.
        """
        steps = defaultdict(list)
        for first, last, cost in links:
            steps[first].append((last, cost))
        costs, queue = {}, [(0.0, state) for state in starts]
        heapq.heapify(queue)
        while queue:
            value, state = heapq.heappop(queue)
            if costs.setdefault(state, value) == value:
                for last, cost in steps[state]:
                    if last not in costs:
                        heapq.heappush(queue, (value + cost, last))
        return costs

    @staticmethod
    def links(net, shape, ends, claims, prices):
        """Yield every allowed step on a grid with its cost.

        Inputs:
            net: the net to plan.
            shape: the grid.
            ends: states the net may enter although they are blocked.
            claims, prices: what other nets hold and what it costs.
        """
        for state in range(shape.layers * shape.area):
            layer, cell = divmod(state, shape.area)
            row, column = divmod(cell, shape.columns)
            for dx, dy in itertools.product((-1, 0, 1), repeat=2):
                x, y = column + dx, row + dy
                last = state + dy * shape.columns + dx
                if (
                    last != state
                    and 0 <= x < shape.columns
                    and 0 <= y < shape.rows
                    and (last in ends or not net.blocked[last])
                ):
                    places = [last]
                    if dx and dy:
                        # The middle of a diagonal step, by the corner of its square.
                        corner = min(row, y) * shape.columns + min(column, x)
                        places.append(shape.states + layer * shape.area + corner)
                    tracks, _ = claims.counts(net.name)
                    yield (
                        state,
                        last,
                        math.hypot(dx, dy)
                        * net.layer_cost[layer]
                        * (1 + max(prices.tracks[place] for place in places))
                        * (1 + prices.present * max(tracks[place] for place in places)),
                    )
            other = (state + shape.area) % (2 * shape.area)
            if not net.via_blocked[cell] and not net.blocked[other]:
                yield state, other, net.via_cost

    def test_a_search_keeps_to_the_way_to_its_goal(self):
        rows = ("." * 200,) * 90
        drawing = (*rows, "." * 60 + "A" + "." * 80 + "A" + "." * 58, *rows)
        checks = []
        PlanningCase(drawing)(lambda: checks.append(1))
        # The time is checked every 1024 places.
        self.assertEqual(len(checks), 1)

    def test_the_net_that_gave_way_is_routed_last(self):
        self.assertEqual(PlanningCase(self.TWO_GAPS)().order, ("A", "B"))

    def test_the_same_nets_give_the_same_plan(self):
        self.assertEqual(PlanningCase(self.TWO_GAPS)(), PlanningCase(self.TWO_GAPS)())

    # The gap holds two of the three tracks.
    GAP_FOR_TWO = (
        "A.....#.....A",
        "......#......",
        "B...........B",
        ".............",
        "C...........C",
        "......#......",
        "......#......",
    )

    def test_three_nets_do_not_fit_a_gap_for_two(self):
        case = PlanningCase(self.GAP_FOR_TWO)
        result = case()
        self.assertFalse(result.converged)
        *earlier, _ = itertools.accumulate(result.shared_states, min)
        self.assertEqual(earlier[-Prices.PATIENCE :], [min(earlier)] * Prices.PATIENCE)
        self.assertEqual((result.connections, result.order), ({}, ()))
        self.assertIsNone(result.unreachable)
        columns = {
            state % case.shape.columns
            for states in result.contested.values()
            for state in states
        }
        self.assertIn(6, columns)
        self.assertLessEqual(max(abs(column - 6) for column in columns), 4)

    def test_the_nets_that_fit_are_planned_when_one_may_be_left_out(self):
        case = PlanningCase(self.GAP_FOR_TWO)
        result = case(leave_out=True)
        self.assertTrue(result.converged)
        self.assertEqual(len(result.left_out), 1)
        self.assertEqual({*result.order, *result.left_out}, {"A", "B", "C"})
        self.assertEqual(sorted(result.connections), sorted(result.order))
        self.assertGreaterEqual(case.spacing(result), 2)

    def test_nothing_is_left_out_when_every_net_fits(self):
        case = PlanningCase(self.TWO_GAPS)
        self.assertEqual(case(leave_out=True), case())

    WALLED_IN = ("A...A", ".....", "###..", "B#..B", "###..")

    def test_a_net_that_is_walled_in_is_named(self):
        result = PlanningCase(self.WALLED_IN)()
        self.assertFalse(result.converged)
        self.assertEqual(result.unreachable, "B")

    def test_a_net_that_is_walled_in_can_be_left_out(self):
        result = PlanningCase(self.WALLED_IN)(leave_out=True)
        self.assertEqual((result.order, result.left_out), (("A",), ("B",)))

    def test_only_the_walled_in_island_of_a_net_is_left_open(self):
        for rows in (
            ("B...B", ".....", "###.B", "B#...", "###.."),
            ("B#...", "###..", "....B", ".....", "B...B"),
        ):
            with self.subTest(rows=rows):
                case = PlanningCase(rows)
                self.assertEqual(case().unreachable, "B")
                result = case(leave_out=True)
                self.assertEqual((result.order, result.left_out), (("B",), ()))
                self.assertEqual(len(result.connections["B"]), 2)
                joined = {
                    state for link in result.connections["B"] for state in link.states
                }
                (net,) = case.nets
                (walled,) = (i for i in net.islands if joined.isdisjoint(i))
                self.assertIn(rows[min(walled) // 5], ("B#...",))

    def test_the_largest_group_of_a_walled_board_is_joined(self):
        for row, joined in (
            ("A.A#A.A", 1),
            ("A.A#A#A#A", 1),
            ("A.A#A.A.A#A.A", 2),
            ("A#A.A", 1),
        ):
            with self.subTest(row=row):
                case = PlanningCase((row,))
                self.assertEqual(case().unreachable, "A")
                result = case(leave_out=True)
                self.assertEqual((result.order, result.left_out), (("A",), ()))
                self.assertEqual(len(result.connections["A"]), joined)

    def test_only_the_contested_connection_of_a_net_is_left_open(self):
        # The gap holds two of the three tracks; net C also has a pad beside its own.
        case = PlanningCase(
            (*self.GAP_FOR_TWO[:4], "C..C........C", *self.GAP_FOR_TWO[5:])
        )
        result = case(leave_out=True)
        self.assertTrue(result.converged)
        self.assertGreaterEqual(case.spacing(result), 2)
        planned = {name: len(links) for name, links in result.connections.items()}
        self.assertEqual(sum(planned.values()), 3)
        self.assertEqual(planned["C"], 1 if len(planned) == 3 else 2)

    @staticmethod
    def net(name: str, islands, columns: int) -> PlanningNet:
        """A net with the given islands on one open row of a planning grid."""
        clear = bytearray(columns)
        islands = tuple(frozenset(island) for island in islands)
        size = CopperSize(0.0, 0.0, 1.5)
        return PlanningNet(name, clear, clear, islands, (1.0,), 6.0, size)

    def test_an_island_outside_the_grid_is_left_open(self):
        planner = NegotiatedPlan(GridShape(9, 1, 1))
        for islands in ([{0}, {5}, set()], [set(), {0}, {5}]):
            with self.subTest(islands=islands):
                net = self.net("A", islands, 9)
                result = planner((net,), lambda: False, leave_out=True)
                self.assertEqual(len(result.connections["A"]), 1)
                self.assertEqual(result.left_open, ("A",))
                result = planner((net,), lambda: False)
                self.assertEqual(result.unreachable, "A")

    def test_islands_that_share_a_place_stay_joined_when_a_connection_goes(self):
        planner = NegotiatedPlan(GridShape(100, 1, 1))
        net = self.net("A", [{0, 1}, {1, 2}, {40}, {42}, {95}], 100)
        tree = planner((net,), lambda: False).connections["A"]
        kept, apart = planner._uncontested(net, tree, {70: 1}, {})
        self.assertEqual((len(kept), apart), (3, {4}))

    def test_a_net_that_gives_up_a_connection_is_routed_last(self):
        # The gap holds one track. The nets also have a pad each on the near side.
        case = PlanningCase(
            (
                "A..A.....#....A",
                ".........#.....",
                "B..B..........B",
                "...............",
                ".........#.....",
                "C..C.....#....C",
            )
        )
        result = case(leave_out=True)
        self.assertEqual(len(result.left_open), 2)
        self.assertEqual({*result.order[1:]}, {*result.left_open})

    def test_contested_nets_are_left_out_when_the_time_is_up(self):
        case = PlanningCase(self.GAP_FOR_TWO)
        # The time is checked at the start of the three searches of the first round.
        answers = iter([False] * 3)
        result = case(lambda: next(answers, True), leave_out=True)
        self.assertTrue(result.out_of_time)
        self.assertGreaterEqual(len(result.order), 1)
        self.assertEqual({*result.order, *result.left_out}, {"A", "B", "C"})
        if len(result.order) > 1:
            self.assertGreaterEqual(case.spacing(result), 2)

    def test_one_contested_connection_is_left_out_when_the_time_is_up(self):
        # The gap holds one track. Both nets also have two pads on each side of it.
        case = PlanningCase(
            (
                "A..A.....#.....A..A",
                "...................",
                "B..B.....#.....B..B",
            )
        )
        # The time is checked at the start of the two searches of the first round.
        answers = iter([False] * 2)
        result = case(lambda: next(answers, True), leave_out=True)
        self.assertTrue(result.out_of_time)
        self.assertGreaterEqual(case.spacing(result), 2)
        self.assertEqual(sorted(map(len, result.connections.values())), [2, 3])
        (cut,) = (n for n in case.nets if n.name in result.left_open)
        for link in result.connections[cut.name]:
            self.assertIn(link.states[0], cut.islands[link.origin])

    def test_a_second_layer_is_used_when_the_first_is_blocked(self):
        front = ("......#......", "A.....#.....A", "......#......")
        case = PlanningCase(front, (".............",) * 3)
        (link,) = case().connections["A"]
        layers = [state // case.shape.area for state in link.states]
        self.assertEqual((layers[0], max(layers), layers[-1]), (0, 1, 0))

    def test_every_island_of_a_net_is_joined_once(self):
        result = PlanningCase(("A...A", ".....", "A...A"))()
        self.assertEqual(
            sorted(link.island for link in result.connections["A"]), [1, 2, 3]
        )

    def test_planning_stops_when_the_time_is_up(self):
        wall = "." * 50 + "#" + "." * 9
        for drawing, checks in (
            # The way round the wall is found after many wrong turns.
            (("A" + wall[1:-1] + "A", *(wall,) * 58, "." * 60), 1),
            # Two short searches: the time is checked at the start of each one.
            (("A...A", ".....", "B...B"), 1),
        ):
            for left in (0, checks):
                answers = iter([False] * left)
                result = PlanningCase(drawing)(lambda: next(answers, True))
                self.assertEqual(
                    (result.converged, result.out_of_time, result.unreachable),
                    (False, True, None),
                )


if __name__ == "__main__":
    unittest.main()
