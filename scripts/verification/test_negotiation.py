"""test_negotiation.py: check the grid planner that negotiates all nets together.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import itertools
import unittest

from pcb.net_routing.negotiation import (
    GridShape,
    NegotiatedPlan,
    PlanningNet,
    Prices,
)


class PlanningCase:
    """A small planning grid drawn as text and the nets on it.

    ``#`` blocks every net. A letter is an island of the net with that name; the other
    nets may not enter it.
    """

    def __init__(self, *layers: tuple[str, ...], reach: float = 1.5, via: float = 6.0):
        """Read the drawing.

        Inputs:
            layers: rows of each layer.
            reach: distance in cells that copper of different nets must exceed.
            via: cost of a via in cells of travel.
        """
        self.shape = GridShape(
            len(layers[0][0]), len(layers[0]), len(layers), reach, reach, reach
        )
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
            )
            for name in names
        )

    def __call__(self, expired=lambda: False, leave_out=False):
        """Plan the nets."""
        return NegotiatedPlan(self.shape)(self.nets, expired, leave_out=leave_out)

    def spacing(self, result) -> float:
        """Smallest distance in cells between planned copper of two nets on a layer."""
        placed = {
            name: {state for link in links for state in link.states}
            for name, links in result.connections.items()
        }
        area, columns = self.shape.area, self.shape.columns
        return min(
            (
                (a % columns - b % columns) ** 2
                + (a % area // columns - b % area // columns) ** 2
            )
            ** 0.5
            for one, other in itertools.combinations(placed, 2)
            for a in placed[one]
            for b in placed[other]
            if a // area == b // area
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

    def test_a_path_goes_straight_where_costs_tie(self):
        case = PlanningCase(("A.........", *("..........",) * 4, ".........A"))
        (link,) = case().connections["A"]
        steps = [last - first for first, last in zip(link.states, link.states[1:])]
        bends = sum(first != last for first, last in zip(steps, steps[1:]))
        self.assertEqual((len(steps), bends), (9, 1))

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
        self.assertLessEqual(max(abs(column - 6) for column in columns), 3)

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

    def test_contested_nets_are_left_out_when_the_time_is_up(self):
        case = PlanningCase(self.GAP_FOR_TWO)
        # The time is checked before each of the three searches of the first round.
        answers = iter([False] * 3)
        result = case(lambda: next(answers, True), leave_out=True)
        self.assertTrue(result.out_of_time)
        self.assertGreaterEqual(len(result.order), 1)
        self.assertEqual({*result.order, *result.left_out}, {"A", "B", "C"})
        if len(result.order) > 1:
            self.assertGreaterEqual(case.spacing(result), 2)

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
        rows = ("." * 60,) * 58
        for drawing, checks in (
            (("A" + "." * 59, *rows, "." * 59 + "A"), 1),
            # Two short searches: the time is checked before each one.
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
