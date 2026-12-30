"""test_joint_plan.py: check that a request's nets are routed along their joint plan.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import itertools
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import DEFAULT, patch

import pcbnew

from autopcb import design, jobs
from autopcb.native import Native
from pcb.net_routing.backend import NativeBackend, Settings
from pcb.net_routing.geometry import RouteGeometryError
from pcb.net_routing.joint_plan import JointPlan, PlannedTreeSearch
from pcb.net_routing.lean_path import lean_path
from pcb.net_routing.model import Budget, BudgetExhausted, Limits, NetPlan
from pcb.net_routing.native import NativeNet
from pcb.net_routing.schedule import BoardPlan, search_orders
from pcb.net_routing.topology import EMPTY_ROUTE
from pcb.net_routing.workflow import TerminalRefinement, plan_nets
from pcb.grid.copper import COPPER_LAYERS
from pcb.grid.obstacle import Obstacle
from pcb.grid.units import mm
from verification import test_cut_certificate as cuts
from verification import test_net_routing as net_fixtures
from verification.test_net_routing import make_net, segment, site


class PlannedRequest:
    """Nets, a backend and a budget on a 14 mm by 14 mm grid with a 0.5 mm step."""

    def __init__(
        self, nets, obstacles=(), layers=("F.Cu",), *, alone=False, **settings
    ):
        """Set up a request.

        Inputs:
            nets: positions in mm of each net's pads, by net name.
            obstacles: copper that every net keeps clear of.
            layers: copper layers of the search.
            alone: whether no other search follows the plan.
            settings: route settings by net name that replace the defaults.
        """
        self.nets = tuple(make_net(name, places) for name, places in nets.items())
        self.budget = Budget(Limits(seconds=30))
        self.backend = NativeBackend(
            {
                net.name: Settings(
                    dict(
                        bounds_mm=[-2, -2, 12, 12],
                        step_mm=0.5,
                        layers=list(layers),
                        width_mm=0.2,
                        clearance_mm=0.2,
                        layer_penalties={},
                        max_expansions=5000,
                    )
                    | settings.get(net.name, {}),
                    NativeNet(net, (), (), False),
                    {layer: mm(0.035) for layer in COPPER_LAYERS},
                )
                for net in self.nets
            },
            tuple(obstacles),
            self.budget,
        )
        self.plan = JointPlan(self.nets, self.backend, self.budget, alone=alone)

    def route(self) -> dict[str, NetPlan]:
        """Route the nets in the plan's order, each around the ones before it."""
        nets = {net.name: net for net in self.nets}
        routed: dict[str, NetPlan] = {}
        for name in self.plan.order:
            for plan in self.plan.search(
                nets[name], tuple(routed.values()), self.plan.backend, self.budget
            ):
                routed[name] = plan
        if self.plan.search.partial:
            board = self.plan.search.completed(
                tuple(nets[name] for name in self.plan.order),
                BoardPlan(tuple(routed.values())),
                self.plan.backend,
                self.budget,
            )
            routed = {plan.net: plan for plan in board.plans}
        return routed


class JointPlanTests(unittest.TestCase):
    """Tests of the planned search on synthetic nets."""

    @staticmethod
    def wall(*gaps):
        """A wall at x = 5 mm with openings.

        Inputs:
            gaps: lower and upper edge of each opening in mm, from low to high.
        """
        edges = [-2, *(edge for gap in gaps for edge in gap), 12]
        return [
            Obstacle(site(4.9, low).point, site(5.1, high).point, ("F.Cu",), "WALL")
            for low, high in zip(edges[::2], edges[1::2])
        ]

    def test_nets_take_separate_gaps_with_one_path_search_each(self):
        request = PlannedRequest(
            {"A": [(0, 5), (10, 5)], "B": [(0, 4), (10, 4)]},
            self.wall((0, 1.2), (4.4, 5.6)),
        )
        self.assertEqual(request.plan.report["status"], "converged")
        self.assertEqual(sorted(request.route()), ["A", "B"])
        self.assertEqual(request.budget.calls, 2)

    def test_a_plan_packs_tracks_as_tightly_as_the_clearance_allows(self):
        # The gap holds three tracks of 0.2 mm just 0.2 mm apart, two grid steps each.
        step = {"step_mm": 0.2}
        request = PlannedRequest(
            {name: [(0, y), (10, y)] for name, y in (("A", 3), ("B", 5), ("C", 7))},
            self.wall((4.3, 5.7)),
            alone=True,
            A=step,
            B=step,
            C=step,
        )
        self.assertEqual(request.plan.report["status"], "converged")
        self.assertEqual({p.parts for p in request.route().values()}, {()})

    def test_a_plan_goes_around_a_thin_rule_area_between_the_grid_lines(self):
        # No grid point is near enough to the area to be blocked by it.
        area = Obstacle(
            site(4.7, -2).point,
            site(4.8, 8.2).point,
            ("F.Cu",),
            kind="keepout",
            boundary_only=True,
        )
        request = PlannedRequest({"A": [(0, 5), (10, 5)]}, [area], alone=True)
        planned = request.plan.search.planned["A"]
        tops = [max(s.start.y, s.end.y) for s in planned.route.segments]
        self.assertGreater(max(tops), mm(8.2))

    def test_a_plan_that_fails_names_the_place_and_offers_no_order(self):
        request = PlannedRequest(
            {name: [(0, y), (10, y)] for name, y in (("A", 3), ("B", 5), ("C", 7))},
            self.wall((4.4, 5.6)),
        )
        report = request.plan.report
        self.assertEqual((report["status"], request.plan.order), ("not_converged", ()))
        self.assertGreaterEqual(len(report["contested_nets"]), 2)
        left, top, right, bottom = report["contested_bounds_mm"]
        self.assertTrue(left <= 5 <= right and top <= 5 <= bottom, report)

    def test_a_net_without_any_path_is_named(self):
        request = PlannedRequest(
            {"A": [(0, 5), (10, 5)], "B": [(0, 3), (3, 3)]}, self.wall()
        )
        self.assertEqual(request.plan.report["unreachable_net"], "A")

    def test_a_pad_in_a_lane_between_the_grid_lines_is_planned(self):
        # Like the pins of a fine-pitch chip: a track has 0.05 mm of play beside the
        # pad and the nearest grid lines are 0.25 mm away.
        lane = [
            Obstacle(site(2, low).point, site(4.5, high).point, ("F.Cu",), "PIN")
            for low, high in ((2.7, 2.9), (3.6, 3.8))
        ]
        nets = {"A": [(3.25, 3.25), (10, 5)], "B": [(0, 8), (10, 8)]}
        request = PlannedRequest(nets, lane)
        self.assertEqual(request.plan.report["status"], "converged")
        self.assertEqual(sorted(request.route()), ["A", "B"])
        end = [Obstacle(site(4.6, 2.7).point, site(4.8, 3.8).point, ("F.Cu",), "PIN")]
        start = [Obstacle(site(1.7, 2.7).point, site(1.9, 3.8).point, ("F.Cu",), "PIN")]
        closed = PlannedRequest(nets, (*lane, *start, *end))
        self.assertEqual(closed.plan.report["unreachable_net"], "A")

    def test_pads_that_share_a_lane_between_the_grid_lines_are_planned(self):
        lane = [
            Obstacle(site(2.5, low).point, site(5.25, high).point, ("F.Cu",), "PIN")
            for low, high in ((2.7, 2.9), (3.6, 3.8))
        ]
        # The left end of the lane leads into a closed space, as below a chip.
        space = [
            Obstacle(site(*first).point, site(*last).point, ("F.Cu",), "PIN")
            for first, last in (
                ((0.3, 1.2), (2.6, 1.4)),
                ((0.3, 5.1), (2.6, 5.3)),
                ((0.3, 1.2), (0.5, 5.3)),
                ((2.4, 1.2), (2.6, 2.9)),
                ((2.4, 3.6), (2.6, 5.3)),
            )
        ]
        for walls in (lane, lane + space):
            for others in ([(10, 5)], [(10, 5), (10, 7), (10, 9)]):
                with self.subTest(walls=len(walls), others=len(others)):
                    request = PlannedRequest(
                        {
                            "A": [(3.0, 3.25), (3.5, 3.25), *others],
                            "B": [(0, 11), (10, 11)],
                        },
                        walls,
                    )
                    self.assertEqual(request.plan.report["status"], "converged")
                    routed = request.route()
                    self.assertEqual(routed["A"].left_open, 0)

    def test_one_open_net_needs_no_plan(self):
        request = PlannedRequest({"A": [(0, 5), (10, 5)], "B": [(0, 3)]})
        self.assertEqual(request.plan.report["status"], "skipped")
        self.assertEqual(request.plan.order, ())

    def test_one_open_net_is_planned_when_no_other_search_follows(self):
        nets = {"A": [(0, 5), (10, 5)], "B": [(0, 3)]}
        self.assertEqual(sorted(PlannedRequest(nets, alone=True).route()), ["A", "B"])

    def test_a_plan_no_other_search_follows_gets_half_of_the_time(self):
        nets = {"A": [(0, 5), (10, 5)], "B": [(0, 3), (10, 3)]}
        request = PlannedRequest(nets)
        for alone, share in ((False, 4), (True, 2)):
            with patch.object(
                Budget, "net_slice", autospec=True, side_effect=Budget.net_slice
            ) as slices:
                JointPlan(request.nets, request.backend, request.budget, alone=alone)
            self.assertEqual(slices.call_args_list[0].args[1], share)

    def test_a_slower_computer_draws_the_same_tracks(self):
        nets = {"LONG": [(0, 5), (10, 5)]}
        nets |= {f"SHORT{y}": [(0, y), (1, y)] for y in range(4)}
        step = {"step_mm": 0.1}

        def tracks(seconds):
            """The tracks when each look at the clock takes some seconds."""
            request = PlannedRequest(
                nets, self.wall((8, 10)), alone=True, **dict.fromkeys(nets, step)
            )
            request.budget.started = 0
            clock = itertools.count(0, seconds)
            with patch("pcb.net_routing.model.time.monotonic", clock.__next__):
                (board,), _ = search_orders(
                    request.nets,
                    request.budget,
                    lambda net, prior: request.plan.search(
                        net, prior, request.plan.backend, request.budget
                    ),
                    [list(request.plan.order)],
                    skip_failed=True,
                )
            self.assertLess(next(clock), request.budget.limits.seconds / 2)
            return {plan.net: plan.route.segments for plan in board.plans}

        fast = tracks(0.0001)
        self.assertEqual(sorted(fast), sorted(nets))
        self.assertEqual(tracks(0.02), fast)

    def test_a_search_without_an_end_stops_after_the_same_work_each_time(self):
        nets = {"A": [(0, 5), (10, 5)], "B": [(0, 3), (10, 3)]}
        request = PlannedRequest(nets, alone=True)
        request.plan.order = ("A", "B")
        paths, work = NativeBackend.paths, []

        def stall(backend, net, *others):
            """Never end a search for net A."""
            if net.name == "A":
                work.append(0)
                while True:
                    work[-1] += 1000
                    backend.budget.check(1000)
            return paths(backend, net, *others)

        with patch.object(NativeBackend, "paths", stall):
            self.assertEqual(sorted(request.route()), ["B"])
        # The net's own turn and the last pass try the only pair of access points.
        self.assertEqual(work, [PlannedTreeSearch.WORK] * 2)
        self.assertIn("search_work", request.budget.limits_hit)

    def test_nets_on_different_grids_are_not_planned(self):
        request = PlannedRequest(
            {"A": [(0, 5), (10, 5)], "B": [(0, 3), (10, 3)]}, B={"step_mm": 1}
        )
        self.assertEqual(request.plan.report["reason"], "nets use different grids")

    def test_connected_nets_come_first_in_the_order(self):
        request = PlannedRequest(
            {"A": [(0, 5), (10, 5)], "B": [(0, 3), (10, 3)], "C": [(0, 9)]}
        )
        self.assertEqual(request.plan.order[0], "C")
        self.assertEqual(sorted(request.route()), ["A", "B", "C"])

    def test_a_plan_no_other_search_follows_keeps_the_connections_that_fit(self):
        nets = {"A": [(0, 5), (10, 5), (5, 9)], "B": [(0, 3), (10, 3)]}
        connect = PlannedTreeSearch._connect

        def fail(error):
            """Fail the second connection of net A."""

            def search(self, net, *others):
                """Connect the other pads."""
                if net.name == "A" and self.connections["A"][1] in others:
                    if error:
                        raise error
                    return None
                return connect(self, net, *others)

            return patch.object(PlannedTreeSearch, "_connect", search)

        for error in (None, BudgetExhausted("out of time")):
            with self.subTest(error=error), fail(error):
                routed = PlannedRequest(nets, alone=True).route()
                self.assertEqual(routed["A"].left_open, 1)
                self.assertGreater(routed["A"].route.length_mm, 4)
                self.assertEqual(routed["B"].left_open, 0)
        with fail(None):
            self.assertEqual(sorted(PlannedRequest(nets).route()), ["B"])

    def test_a_connection_that_fails_leaves_the_others_theirs(self):
        # The plan starts at the pad on the left and goes on from the next one.
        nets = {"A": [(0, 5), (4, 5), (7, 5), (10, 5)], "B": [(0, 3), (10, 3)]}
        connect, tries = PlannedTreeSearch._connect, []

        def fail(search, net, *others):
            """Fail the first connection of net A."""
            if net.name == "A":
                connection = others[4]
                tries.append(connection.island)
                if connection is search.connections["A"][0]:
                    return None
            return connect(search, net, *others)

        with patch.object(PlannedTreeSearch, "_connect", fail):
            routed = PlannedRequest(nets, alone=True).route()
        self.assertEqual(tries, [1, 2, 3, 1, 1])
        self.assertEqual(
            sorted(map(sorted, routed["A"].parts)), [[0], [1, 2, 3]], routed["A"]
        )
        self.assertAlmostEqual(routed["A"].route.length_mm, 6)
        self.assertEqual(routed["A"].left_open, 1)

    def test_parts_of_a_net_are_joined_when_time_is_left(self):
        nets = {"A": [(0, 5), (4, 5), (7, 5), (10, 5)], "B": [(0, 3), (10, 3)]}
        connect = PlannedTreeSearch._connect

        def fail(search, net, *others):
            """Fail the first try for the second connection of net A."""
            if search.connections["A"][1] in others and slice(1) in others:
                return None
            return connect(search, net, *others)

        with patch.object(PlannedTreeSearch, "_connect", fail):
            routed = PlannedRequest(nets, alone=True).route()
        self.assertEqual(routed["A"].left_open, 0)
        self.assertAlmostEqual(routed["A"].route.length_mm, 10)

    def test_planned_parts_of_a_net_are_joined_on_their_own(self):
        request = PlannedRequest({"A": [(0, 5), (2, 5), (8, 5), (10, 5)]}, alone=True)
        (net,), grid = request.nets, request.plan.search.grid
        _, _, last = request.plan.search.connections["A"]
        first = request.plan.search.connections["A"][0]
        # The time was up and the plan left out the connection in the middle.
        search = PlannedTreeSearch(grid, {"A": (first, last)}, partial=True)
        (plan,) = search(net, (), request.plan.backend, request.budget)
        self.assertEqual(
            {frozenset(p) for p in plan.parts}, {frozenset(p) for p in ({0, 1}, {2, 3})}
        )
        self.assertLess(plan.route.length_mm, 5)

    def test_a_connection_squeezed_out_by_a_plan_waits_for_the_copper(self):
        nets = {"A": [(0, 5), (10, 5)], "B": [(0, 3), (10, 3)]}
        request = PlannedRequest(nets, alone=True)
        request.plan.order = ("A", "B")
        planned = request.plan.search.planned["B"]
        paths, tries = NativeBackend.paths, []

        def squeezed(backend, net, prior, *others):
            """Find no path for net A beside the planned copper of net B."""
            tries.append((net.name, [plan is planned for plan in prior]))
            if any(plan is planned for plan in prior):
                return ()
            return paths(backend, net, prior, *others)

        with patch.object(NativeBackend, "paths", squeezed):
            routed = request.route()
        self.assertEqual({p.left_open for p in routed.values()}, {0})
        # The copper planned for net A stays its own meanwhile.
        self.assertEqual(tries, [("A", [True]), ("B", [False]), ("A", [False])])

    def test_a_pad_under_a_straightened_track_is_no_longer_open(self):
        request = PlannedRequest(
            {"A": [(2, 5.2), (4, 5.2), (5.5, 5.2)], "B": [(2, 8), (5, 8)]}, alone=True
        )
        net, _ = request.nets
        corners = [(2, 5.2), (2.7, 4.5), (4.8, 4.5), (5.5, 5.2)]
        bent = request.backend.combine(
            net,
            (
                replace(
                    EMPTY_ROUTE,
                    segments=tuple(map(segment, corners, corners[1:])),
                ),
            ),
        )
        found = NetPlan("A", bent, parts=(frozenset({0, 2}), frozenset({1})))
        with patch.object(PlannedTreeSearch, "__call__", return_value=(found,)):
            (plan,) = TerminalRefinement()(
                net, (), request.backend, request.budget, joint=request.plan
            )
        self.assertEqual(plan.route.segments, (segment((2, 5.2), (5.5, 5.2)),))
        self.assertEqual(plan.left_open, 0)

    def test_a_second_try_keeps_clear_of_the_nets_still_to_come(self):
        nets = {"A": [(0, 5), (10, 5)], "B": [(0, 3), (10, 3)]}
        request = PlannedRequest(nets, alone=True)
        net, other = request.nets
        pad, *others = net.islands
        # One more access point gives the first connection a second pair to try.
        net = replace(
            net, islands=(replace(pad, sites=(*pad.sites, site(0, 6))), *others)
        )
        planned, tries = request.plan.search.planned["B"], []

        def blocked(backend, net, prior, *others):
            """Find no path and note which copper was kept clear."""
            tries.append(prior)
            return ()

        with patch.object(NativeBackend, "paths", blocked):
            request.plan.search(net, (), request.plan.backend, request.budget)
        self.assertEqual(tries, [(planned,)] * 2)

    def test_a_search_without_an_end_leaves_the_last_pass_to_other_nets(self):
        nets = {"A": [(0, 5), (10, 5)], "B": [(0, 3), (10, 3)]}
        request = PlannedRequest(nets, alone=True)
        request.budget.limits = Limits(seconds=4)
        connect = PlannedTreeSearch._connect

        def stall(search, net, beside, backend, budget, *others):
            """Never end the search for net A."""
            while net.name == "A":
                budget.check()
            return connect(search, net, beside, backend, budget, *others)

        with patch.object(PlannedTreeSearch, "_connect", stall):
            board = request.plan.search.completed(
                request.nets, BoardPlan(), request.plan.backend, request.budget
            )
        self.assertEqual([plan.net for plan in board.plans], ["B"])

    def test_the_last_pass_moves_only_nets_that_it_adds_to(self):
        places = [(0, 5), (5, 5), (10, 5)]
        nets = {
            name: [(x, y + shift) for x, y in places]
            for name, shift in (("A", -4), ("B", 0), ("C", 4))
        }
        request = PlannedRequest(nets, alone=True)
        search = request.plan.search
        half = {name: search.connections[name][1] for name in ("A", "B")}
        connect = PlannedTreeSearch._connect

        def fail(search, net, *others):
            """Leave the second connections of nets A and B open."""
            return (
                None if half.get(net.name) in others else connect(search, net, *others)
            )

        with patch.object(PlannedTreeSearch, "_connect", fail):
            routed = ()
            for net in request.nets:
                routed += search(net, routed, request.plan.backend, request.budget)
            del half["B"]
            board = search.completed(
                request.nets, BoardPlan(routed), request.plan.backend, request.budget
            )
        self.assertEqual([plan.net for plan in board.plans], ["A", "C", "B"])
        self.assertEqual([plan.left_open for plan in board.plans], [1, 0, 0])

    def test_a_connection_that_meets_its_net_again_leaves_no_loop(self):
        nets = {
            "A": [(6, 5), (4, 1), (4, 6)],
            "B": [(4, 5), (8, 3)],
            "C": [(7, 6), (1, 3)],
        }
        pads = [
            Obstacle(
                site(x - 0.25, y - 0.25).point,
                site(x + 0.25, y + 0.25).point,
                ("F.Cu",),
                name,
                "pad",
            )
            for name, places in nets.items()
            for x, y in places
        ]
        for refused, tracks in ((False, 5), (True, 7)):
            with self.subTest(refused=refused):
                shorten = RouteGeometryError("staircase") if refused else lean_path
                with patch("pcb.net_routing.joint_plan.lean_path", side_effect=shorten):
                    routed = PlannedRequest(nets, pads, alone=True).route()
                self.assertEqual(routed["A"].parts, ())
                self.assertEqual(len(routed["A"].route.segments), tracks)

    def test_the_search_keeps_to_the_layers_of_the_plan(self):
        request = PlannedRequest(
            {"A": [(0, 5), (10, 5)], "B": [(0, 3), (10, 3)]}, layers=("F.Cu", "B.Cu")
        )
        self.assertEqual(request.plan.backend.settings["A"].layers, ("F.Cu",))
        self.assertEqual(request.backend.settings["A"].layers, ("F.Cu", "B.Cu"))


class JointPlanBoardTests(unittest.TestCase):
    """Tests of whole requests on KiCad boards, checked by KiCad's rules."""

    def request(
        self, folder, gap, *, joint=False, seconds=20, third_pad=None, **shared
    ):
        """Route SIGNAL, A and B through the gap of a walled board.

        Inputs:
            folder: folder that receives the board.
            gap: y positions in mm of the two wall pads beside the gap.
            joint: whether only the plan for all nets may be tried.
            seconds: search time of the request.
            third_pad: position in mm of a further pad of SIGNAL.
            shared: route settings that replace the defaults.
        Outputs:
            The result of the request.
        """
        board = cuts.BoardCutTests().walled(folder, gap)
        (source,) = Path(folder).glob("*.kicad_pcb")
        if third_pad:
            net_fixtures.NativeNetRoutingTests.add_pad(board, "J9", third_pad)
        pcbnew.SaveBoard(str(source), board)
        return plan_nets(
            {
                "shared": {
                    "bounds_mm": [0, 0, 10, 8],
                    "step_mm": 0.25,
                    "layers": ["F.Cu"],
                    "width_mm": 0.2,
                    "clearance_mm": 0.2,
                    **shared,
                },
                "nets": [{"name": name} for name in ("SIGNAL", "A", "B")],
                "search": {"seconds": seconds},
                "joint": joint,
            },
            folder,
            validate=True,
        )

    def test_three_nets_share_a_gap_that_holds_just_three(self):
        for step in (0.25, 0.1):
            with self.subTest(step=step), tempfile.TemporaryDirectory() as folder:
                result = self.request(folder, (2.5, 5.5), step_mm=step)
                self.assertEqual(result["status"], "validated_sampled_candidate")
                (trial,) = result["trials"]
                self.assertTrue(trial["joint_plan"]["routed_all_nets"])
                self.assertLessEqual(result["search"]["path_calls"], 12)
                self.assertLessEqual(result["search"]["expanded_states"], 10_000)

    def test_a_net_is_searched_freely_when_its_planned_connections_fail(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch(
                "pcb.net_routing.joint_plan.PlannedTreeSearch._connect",
                return_value=None,
            ):
                result = self.request(folder, (2.5, 5.5))
            self.assertEqual(result["status"], "validated_sampled_candidate")
            (trial,) = result["trials"]
            self.assertTrue(trial["joint_plan"]["routed_all_nets"])
            self.assertEqual(len(trial["orders"]), 1)

    def test_other_orders_get_time_when_the_plan_s_order_uses_all_of_its_own(self):
        connect = PlannedTreeSearch._connect

        def stall(search, net, surroundings, backend, budget, *others):
            """Connect every net but the last, whose search never ends."""
            while len(surroundings) == 1:
                budget.check()
            return connect(search, net, surroundings, backend, budget, *others)

        with tempfile.TemporaryDirectory() as folder:
            with patch.object(PlannedTreeSearch, "_connect", stall):
                result = self.request(folder, (2.5, 5.5), seconds=6)
        (trial,) = result["trials"]
        planned, *others = trial["orders"]
        self.assertEqual(planned["nets_reached"], 2)
        self.assertTrue(any(order["nets_reached"] for order in others), others)

    def test_other_orders_are_tried_when_the_plan_s_order_fails(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch(
                "pcb.net_routing.workflow.search_orders",
                side_effect=[((), ()), DEFAULT],
                wraps=search_orders,
            ):
                result = self.request(folder, (2.5, 5.5), seconds=60)
            self.assertEqual(result["status"], "validated_sampled_candidate")
            (trial,) = result["trials"]
            self.assertFalse(trial["joint_plan"]["routed_all_nets"])
            self.assertGreater(len(trial["orders"]), 1)

    def test_a_request_for_the_plan_alone_ends_when_the_plan_fails(self):
        with tempfile.TemporaryDirectory() as folder:
            result = self.request(folder, (3.21, 4.79), joint=True)
        self.assertEqual(result["status"], "no_complete_candidate_found")
        (trial,) = result["trials"]
        plan = trial["joint_plan"]
        self.assertEqual(plan["status"], "not_converged")
        self.assertEqual(sorted(plan["left_out"]), ["A", "B", "SIGNAL"])
        self.assertEqual((trial["orders"], result["search"]["path_calls"]), ([], 0))

    def test_a_request_for_the_plan_alone_keeps_the_nets_that_fit(self):
        with tempfile.TemporaryDirectory() as folder:
            result = self.request(folder, (2.9, 5.1), joint=True)
        self.assertEqual(result["status"], "validated_sampled_candidate")
        (trial,) = result["trials"]
        plan = trial["joint_plan"]
        self.assertEqual((plan["status"], len(plan["left_out"])), ("partial", 1))
        self.assertFalse(plan["routed_all_nets"])
        self.assertEqual(trial["orders"][0]["nets_reached"], 2)

    def test_a_pad_the_plan_leaves_open_is_not_searched_for(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            patch("pcb.net_routing.workflow.whole_net", side_effect=AssertionError),
        ):
            # The third pad lies beside the board.
            result = self.request(folder, (2.5, 5.5), joint=True, third_pad=(12, 4))
        self.assertEqual(result["status"], "validated_sampled_candidate")
        self.assertEqual(result["scope"], "partial_net_checkpoint")
        (trial,) = result["trials"]
        self.assertEqual(trial["joint_plan"]["status"], "partial")
        self.assertEqual(trial["joint_plan"]["left_open"], ["SIGNAL"])
        self.assertEqual(result["order"][-1], "SIGNAL")

    def test_a_request_for_the_plan_alone_keeps_part_of_a_net(self):
        connect = PlannedTreeSearch._connect

        def fail(search, net, *others):
            """Connect all pads but the third one of net SIGNAL."""
            if net.name == "SIGNAL" and others[4].island == 2:
                return None
            return connect(search, net, *others)

        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(PlannedTreeSearch, "_connect", fail),
            patch("pcb.net_routing.workflow.whole_net", side_effect=AssertionError),
        ):
            result = self.request(folder, (2.5, 5.5), joint=True, third_pad=(9, 7))
        self.assertEqual(result["status"], "validated_sampled_candidate")
        self.assertEqual(result["scope"], "partial_net_checkpoint")
        self.assertEqual(sorted(result["order"]), ["A", "B", "SIGNAL"])
        check = result["validation"]
        self.assertEqual(
            check["baseline_unconnected"] - check["candidate_unconnected"], 3
        )
        (trial,) = result["trials"]
        self.assertFalse(trial["joint_plan"]["routed_all_nets"])

    def test_a_connection_without_an_end_leaves_the_others_theirs(self):
        paths, ends = NativeBackend.paths, []

        def stall(backend, net, prior, tree, start, end):
            """Never end a search to the first end of net SIGNAL."""
            if net.name == "SIGNAL":
                ends.append(end)
                while end == ends[0]:
                    backend.budget.check(1000)
            return paths(backend, net, prior, tree, start, end)

        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(NativeBackend, "paths", stall),
            patch("pcb.net_routing.workflow.whole_net", side_effect=AssertionError),
        ):
            result = self.request(folder, (2.5, 5.5), joint=True, third_pad=(9, 7))
        self.assertEqual(result["status"], "validated_sampled_candidate")
        self.assertEqual(sorted(result["order"]), ["A", "B", "SIGNAL"])
        check = result["validation"]
        self.assertEqual(
            check["baseline_unconnected"] - check["candidate_unconnected"], 3
        )

    def test_a_last_pass_follows_when_no_net_joined_anything(self):
        call = PlannedTreeSearch.__call__

        def nothing(search, net, *others, **options):
            """Join nothing in the net's own turn."""
            return () if len(net.islands) > 1 else call(search, net, *others, **options)

        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(PlannedTreeSearch, "__call__", nothing),
            patch("pcb.net_routing.workflow.whole_net", side_effect=AssertionError),
        ):
            result = self.request(folder, (2.5, 5.5), joint=True)
        self.assertEqual(result["status"], "validated_sampled_candidate")
        self.assertEqual(result["scope"], "whole_net")
        (trial,) = result["trials"]
        self.assertTrue(trial["joint_plan"]["routed_all_nets"])

    def test_a_plan_whose_last_pass_joins_nothing_either_has_no_candidate(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(PlannedTreeSearch, "_connect", return_value=None),
        ):
            result = self.request(folder, (2.5, 5.5), joint=True)
        self.assertEqual(result["status"], "no_complete_candidate_found")
        (trial,) = result["trials"]
        self.assertFalse(trial["joint_plan"]["routed_all_nets"])

    def test_a_connection_without_an_end_leaves_time_for_a_last_pass(self):
        connect, call = PlannedTreeSearch._connect, PlannedTreeSearch.completed
        begun, last = set(), []

        def completed(search, *others):
            """Note that the last pass has begun."""
            last.append(True)
            return call(search, *others)

        def stall(search, net, beside, backend, budget, *others):
            """Never end the search for the third net before the last pass."""
            begun.add(net.name)
            while len(begun) == 3 and not last:
                budget.check()
            return connect(search, net, beside, backend, budget, *others)

        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(PlannedTreeSearch, "completed", completed),
            patch.object(PlannedTreeSearch, "_connect", stall),
        ):
            result = self.request(folder, (2.5, 5.5), joint=True, seconds=6)
        self.assertEqual(result["scope"], "whole_net")
        self.assertEqual(sorted(result["order"]), ["A", "B", "SIGNAL"])

    def test_each_connection_has_a_first_try_before_one_has_more(self):
        connect, tries = PlannedTreeSearch._connect, []

        def once(search, net, *others):
            """Fail the first try for the first connection of net SIGNAL."""
            if net.name == "SIGNAL":
                *_, connection, pairs = others
                tries.append((search.connections["SIGNAL"].index(connection), pairs))
                if len(tries) == 1:
                    return None
            return connect(search, net, *others)

        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(PlannedTreeSearch, "_connect", once),
            patch("pcb.net_routing.workflow.whole_net", side_effect=AssertionError),
        ):
            result = self.request(folder, (2.5, 5.5), joint=True, third_pad=(9, 7))
        self.assertEqual(
            tries,
            [
                (0, slice(1)),
                (1, slice(1)),
                (0, slice(1, None)),
                (0, slice(None)),
            ],
        )
        self.assertEqual(result["scope"], "whole_net")

    def test_a_plan_for_the_whole_board_goes_on_with_one_candidate_of_each_net(self):
        def plan(cost, *parts):
            """A candidate with a cost and the groups of islands it leaves apart."""
            return NetPlan("A", replace(EMPTY_ROUTE, cost=cost), parts=parts)

        part, dear, cheap = variants = [plan(1, {0, 1}, {2}), plan(5), plan(4)]
        for partial, kept in ((True, (cheap,)), (False, (dear, cheap))):
            joint = SimpleNamespace(search=SimpleNamespace(partial=partial))
            self.assertEqual(TerminalRefinement._kept(variants, joint), kept)
        self.assertEqual(TerminalRefinement._kept([part], None), (part,))

    def test_a_catalog_board_is_routed_whole_on_one_layer(self):
        try:
            native = Native.discover()
            native.footprints()
        except (ValueError, RuntimeError, OSError) as error:
            self.skipTest(f"Matched native toolchain unavailable: {error}")
        with tempfile.TemporaryDirectory() as folder:
            proposal = design.propose("Two-layer I2C temperature sensor at 3.3 V")
            built = jobs.build(
                native, proposal, proposal["proposal_id"], Path(folder) / "Sensor"
            )
            project = Path(built["project"]).parent
            policy = json.loads((project / "config" / "autopcb.json").read_text())
            result = plan_nets(
                {
                    "shared": {
                        **policy["route"],
                        "layers": ["F.Cu"],
                        "bounds_mm": [20, 20, 48, 40],
                    },
                    "nets": [{"name": n} for n in ("/VDD", "/GND", "/SDA", "/SCL")],
                    "search": {"seconds": 60},
                },
                project,
                validate=True,
            )
            self.assertEqual(result["status"], "validated_sampled_candidate")
            check = result["validation"]
            self.assertEqual(
                (check["candidate_unconnected"], check["candidate_violations"]), (0, 0)
            )
            self.assertEqual(check["new_style_issues"], [])
            self.assertLessEqual(result["search"]["path_calls"], 40)


if __name__ == "__main__":
    unittest.main()
