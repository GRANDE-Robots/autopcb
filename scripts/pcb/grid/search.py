"""search.py: choose how to find the cheapest path between two points.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import math
from typing import Callable

from pcb.grid.astar import AStarSearch
from pcb.grid.copper import Segment
from pcb.grid.points import Point
from pcb.grid.route import NoGridRoute, Route
from pcb.grid.units import NM_PER_MM


class CellSearch:
    """How a grid router finds the cheapest path between two points."""

    def _route(
        self,
        start: Point,
        start_layer: str,
        end: Point,
        end_layer: str,
        *,
        _expansion_budget: int | None = None,
        candidate_check: Callable[[Route], bool] | None = None,
    ) -> Route:
        """Find the cheapest route between two points, judged step by step.

        Inputs:
            start, start_layer, end, end_layer: Endpoints in nanometres and their layers.
            _expansion_budget: Cap on the states this call may expand, or None for
                max_expansions.
            candidate_check: Optional test that accepts or rejects a complete route.
        Outputs:
            The route found. Raises ValueError for a disabled endpoint layer, identical
            endpoints or a candidate_check that is not callable, NoGridRoute when no
            route exists in the grid and obstacle model, SearchLimitReached when the
            expansion limit or rejected candidates leave the answer unknown, and
            SearchBudgetExceeded from check_budget.
        """
        if start_layer not in self.layers or end_layer not in self.layers:
            raise ValueError("Endpoint layers must be enabled for routing")
        if start == end and start_layer == end_layer:
            raise ValueError("Start and end must be different")
        if candidate_check is not None and not callable(candidate_check):
            raise ValueError("candidate_check must be callable")
        direct = self._quick_route(
            start, start_layer, end, end_layer, _expansion_budget, candidate_check
        )
        if direct is not None:
            return direct
        if any(
            (coordinate - origin) % self.step
            for coordinate, origin in (
                (start.x, self.lower.x),
                (start.y, self.lower.y),
                (end.x, self.lower.x),
                (end.y, self.lower.y),
            )
        ):
            return self._route_off_grid(
                start, start_layer, end, end_layer, candidate_check=candidate_check
            )
        sx, sy = self._index(start)
        ex, ey = self._index(end)
        if (sx, sy, start_layer) == (ex, ey, end_layer):
            raise ValueError("Start and end must be different")
        edge_margin = self.clearance + math.ceil(self.width / 2)
        for x, y, layer in ((sx, sy, start_layer), (ex, ey, end_layer)):
            if (x, y) in self.blocked[layer] or not self._inside(x, y, edge_margin):
                raise NoGridRoute(
                    "An endpoint conflicts with the supplied obstacle model or bounds"
                )
        if start_layer == end_layer and (sx == ex or sy == ey):
            straight = self._straight_route(start, end, start_layer, candidate_check)
            if straight is not None:
                return straight
        return AStarSearch(
            self,
            start,
            (sx, sy, start_layer),
            (ex, ey, end_layer),
            expansion_budget=_expansion_budget,
            candidate_check=candidate_check,
        ).run()

    def _quick_route(
        self,
        start: Point,
        start_layer: str,
        end: Point,
        end_layer: str,
        expansion_budget: int | None,
        candidate_check: Callable[[Route], bool] | None,
    ) -> Route | None:
        """The exact paths that a router preferring a quick answer tries first.

        Outputs:
            None when no path of this kind is found, or the router does not prefer one.
        """
        if self.first_feasible and start_layer == end_layer:
            direct = self._direct_warm_route(start, end, start_layer, candidate_check)
            if direct is not None:
                return direct
            # The relaxed bound already leads a search to the vias around a wall.
            if expansion_budget is None and not self.topology_heuristic:
                return self._direct_two_via_route(
                    start, end, start_layer, candidate_check
                )
        elif self.first_feasible and expansion_budget is None:
            return self._direct_one_via_route(
                start, start_layer, end, end_layer, candidate_check
            )
        return None

    def _straight_route(
        self,
        start: Point,
        end: Point,
        layer: str,
        candidate_check: Callable[[Route], bool] | None,
    ) -> Route | None:
        """A clear, same-layer cardinal line between two grid points, if it is cheapest.

        On a least-cost layer it reaches the global length lower bound when no symmetry
        guide is charged.
        """
        if self.weights.symmetry or self.layer_penalties.get(layer, 0) != min(
            self.layer_penalties.get(name, 0) for name in self.layers
        ):
            return None
        direction = self._direction(start, end)
        allowed = (
            self.initial_directions is None or direction in self.initial_directions
        ) and (self.final_directions is None or direction in self.final_directions)
        long_enough = (
            not self.enforce_endpoint_spacing
            or math.hypot(end.x - start.x, end.y - start.y) >= self.min_segment_length
        )
        if not (allowed and long_enough):
            return None
        self.check_budget()
        if not self.edge_clear(start, end, layer):
            return None
        length = math.hypot(end.x - start.x, end.y - start.y) / NM_PER_MM
        direct = Route(
            (Segment(start, end, layer),),
            (),
            (),
            length,
            0,
            length * (self.weights.length + self.layer_penalties.get(layer, 0)),
            0,
        )
        if candidate_check is None or candidate_check(direct):
            return direct
        return None
