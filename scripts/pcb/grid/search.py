"""search.py: search the grid for the cheapest path between two points.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import heapq
import itertools
import math
from typing import Callable
from typing import TYPE_CHECKING
from pcb.grid.copper import Segment
from pcb.grid.copper import Via
from pcb.grid.headings import DIRECTIONS
from pcb.grid.headings import staircase_history
from pcb.grid.points import Point
from pcb.grid.points import _guide_distance
from pcb.grid.points import _octilinear_lower_bound
from pcb.grid.route import NoGridRoute
from pcb.grid.route import Route
from pcb.grid.route import SearchLimitReached
from pcb.grid.units import NM_PER_MM
from pcb.grid.units import to_mm

if TYPE_CHECKING:
    from pcb.grid.router import GridRouter


class CellSearch:
    """A grid router's A* search over its cells."""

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


class AStarSearch:
    """One A* search of a grid router between two of its cells.

    A state is (x, y, layer index, heading, staircase memory, grid steps of the run).
    """

    def __init__(
        self,
        router: GridRouter,
        start: Point,
        first: tuple[int, int, str],
        goal: tuple[int, int, str],
        *,
        expansion_budget: int | None,
        candidate_check: Callable[[Route], bool] | None,
    ):
        """Name the cells to join.

        Inputs:
            router: Router with the grid and its blocked cells.
            start: Board position of the first cell.
            first, goal: (x, y, layer) of the first and last cell.
            expansion_budget: Cap on the states to expand, or None for max_expansions.
            candidate_check: Optional test that accepts or rejects a complete route.
        """
        self.router = router
        self.candidate_check = candidate_check
        self.expansion_budget = expansion_budget
        self.sx, self.sy, start_layer = first
        self.ex, self.ey, end_layer = goal
        start_layer_index = router.layers.index(start_layer)
        self.goal_layer = router.layers.index(end_layer)
        chain_memory, self.chain_heading = router._chain_at_start(start, start_layer)
        self.start_state = (
            self.sx,
            self.sy,
            start_layer_index,
            -1,
            chain_memory,
            0,
        )
        self.goal = (self.ex, self.ey, self.goal_layer)
        self.seeds = (
            router._goal_seeds
            if self.goal in router._goal_seeds
            else frozenset({self.goal})
        )
        self.edge_margin = router.clearance + math.ceil(router.width / 2)
        self.max_run = math.ceil(router.min_segment_length / router.step)
        self.step_mm = to_mm(router.step)
        self.minimum_layer_penalty = min(
            router.layer_penalties.get(name, 0) for name in router.layers
        )
        self.topology = None
        self.serial = itertools.count()
        self.queue = []
        self.distances = {self.start_state: 0.0}
        self.previous: dict[tuple[int, ...], tuple[int, ...]] = {}
        self.expanded = 0

    def run(self) -> Route:
        """Expand the cheapest states until the goal is reached.

        Outputs:
            The route. Raises as ``GridRouter._route`` does after its endpoint checks.
        """
        router = self.router
        if router.islands.of(self.start_state[:3]) != router.islands.of(self.goal):
            raise NoGridRoute("No chain of free grid cells joins the endpoints")
        if router.topology_heuristic:
            self.topology = self._relaxed_map()
        self.queue = [
            (
                self._heuristic(self.sx, self.sy, self.start_state[2]),
                0.0,
                next(self.serial),
                self.start_state,
            )
        ]
        final = None
        rejected_context = False
        while self.queue:
            _, cost, _, state = heapq.heappop(self.queue)
            if cost != self.distances.get(state):
                continue
            if self._arrived(state):
                x, y, layer_index, old_direction, previous_direction, _ = state
                if (
                    router.forbid_staircase
                    and (self.goal_layer, self.ex, self.ey) in router._pad_cells
                    and staircase_history.ends_in_staircase(
                        previous_direction, old_direction
                    )
                ):
                    continue
                if self.candidate_check is not None or router.forbid_staircase:
                    router.check_budget()
                    candidate = self._materialize(state)
                    if (
                        self.candidate_check(candidate)
                        if self.candidate_check is not None
                        else not router._staircase_off_pads(candidate.segments)
                    ):
                        return candidate
                    rejected_context = True
                    continue
                final = state
                break
            self._count()
            self._expand_across(state, cost)
            self._expand_through(state, cost)
        if final is None:
            if rejected_context:
                raise SearchLimitReached(
                    "Context-rejected grid paths may have unsearched alternatives",
                    expanded=self.expanded,
                )
            raise NoGridRoute(
                "No route found in the supplied grid and obstacle model",
                expanded=self.expanded,
            )
        return self._materialize(final)

    def _relaxed_map(self):
        """The relaxed multilayer cost from every cell to the goal, kept on the
        router."""
        router = self.router
        cache = router._topology_cache
        if self.seeds not in cache:
            from pcb.topology_bound import relaxed_costs

            cache[self.seeds] = relaxed_costs(
                router,
                self.goal,
                stop_at=(self.sx, self.sy, self.start_state[2]),
                max_expansions=min(50_000, max(1, router.max_expansions // 4)),
                more_goals=tuple(sorted(self.seeds - {self.goal})),
            )
            if len(cache) > 2:
                cache.popitem(last=False)
        cache.move_to_end(self.seeds)
        return cache[self.seeds]

    def _relaxed_cost(self, x: int, y: int, layer: int) -> float:
        """Relaxed topology cost from a grid state to the goal.

        It is 0 when no topology bound is used.
        """
        if self.topology is None:
            return 0
        return self.topology[
            layer * self.router.nx * self.router.ny + y * self.router.nx + x
        ]

    def _heuristic(self, x: int, y: int, layer: int) -> float:
        """Estimated remaining cost from a grid state.

        It is heuristic_weight times the larger of the octilinear lower bound and the
        relaxed topology cost.
        """
        router = self.router
        dx, dy = abs(self.ex - x), abs(self.ey - y)
        straight = _octilinear_lower_bound(
            dx,
            dy,
            self.step_mm,
            router.weights.length + self.minimum_layer_penalty,
            router.weights.diagonal,
        )
        # Allow for floating-point summation order between reverse and forward search.
        return router.heuristic_weight * max(
            straight, self._relaxed_cost(x, y, layer) - 1e-8
        )

    def _long_enough(self, direction: int, steps: int) -> bool:
        """Whether a run reaches the minimum segment length.

        Inputs:
            direction: Heading of the run, or -1 for none.
            steps: Grid steps in the run.
        Outputs:
            True for no run, otherwise whether its length reaches min_segment_length.
        """
        if direction == -1 or not (steps or self.router.straight_vias):
            return True
        distance = steps * self.router.step * (math.sqrt(2) if direction % 2 else 1)
        return distance + 1e-6 >= self.router.min_segment_length

    def _arrived(self, state: tuple) -> bool:
        """Whether a state ends at the goal with an allowed last run."""
        x, y, layer_index, old_direction, _, run_steps = state
        return (
            (x, y, layer_index) == self.goal
            and (
                self.router.final_directions is None
                or old_direction == -1
                or old_direction in self.router.final_directions
            )
            and (
                not self.router.enforce_endpoint_spacing
                or self._long_enough(old_direction, run_steps)
            )
        )

    def _count(self) -> None:
        """Count one expanded state, and stop at the limit."""
        router = self.router
        self.expanded += 1
        if self.expanded % 128 == 1:
            router.check_budget(128 * router.STATE_WORK)
        if self.expanded > (
            router.max_expansions
            if self.expansion_budget is None
            else self.expansion_budget
        ):
            raise SearchLimitReached(
                "Search limit reached; the route remains unknown",
                expanded=self.expanded - 1,
            )

    def _expand_across(self, state: tuple, cost: float) -> None:
        """Offer the neighbouring cells on the state's layer."""
        router = self.router
        x, y, layer_index, old_direction, previous_direction, run_steps = state
        layer = router.layers[layer_index]
        for direction, (dx, dy) in enumerate(DIRECTIONS):
            if (
                state == self.start_state
                and router.initial_directions is not None
                and direction not in router.initial_directions
            ):
                continue
            turn = 0 if old_direction == -1 else (direction - old_direction) % 8
            if turn in {2, 4, 6} or (router.gentle_turns and turn in {3, 5}):
                continue
            next_previous = (
                staircase_history(
                    previous_direction,
                    self.chain_heading if state == self.start_state else old_direction,
                    direction,
                    (layer_index, x, y) in router._pad_cells,
                )
                if router.forbid_staircase
                else -1
            )
            if next_previous is None:
                continue
            if turn and not self._long_enough(old_direction, run_steps):
                continue
            nx, ny = x + dx, y + dy
            if not (0 <= nx < router.nx and 0 <= ny < router.ny):
                continue
            if (nx, ny) in router.blocked[layer] or not router._inside(
                nx, ny, self.edge_margin
            ):
                continue
            if self.topology is not None and math.isinf(
                self._relaxed_cost(nx, ny, layer_index)
            ):
                continue
            if not router.edge_clear(router._point(x, y), router._point(nx, ny), layer):
                continue
            length = self.step_mm * (math.sqrt(2) if dx and dy else 1.0)
            extra = (
                router.weights.length + router.layer_penalties.get(layer, 0)
            ) * length
            if turn:
                extra += router.weights.bend
            if dx and dy:
                extra += router.weights.diagonal * length
            extra += (
                router.weights.symmetry
                * length
                * _guide_distance(router._point(nx, ny), router.guide)
            )
            next_run = min(self.max_run, (1 if turn else run_steps + 1))
            if (
                router.forbid_staircase
                and (layer_index, nx, ny) in router._net_copper_cells
                and (layer_index, nx, ny) not in router._pad_cells
            ):
                next_previous = staircase_history.opened(next_previous, direction)
            nxt = (nx, ny, layer_index, direction, next_previous, next_run)
            self._offer(state, nxt, cost + extra)

    def _expand_through(self, state: tuple, cost: float) -> None:
        """Offer the other layers through a via at the state's cell."""
        router = self.router
        x, y, layer_index, old_direction, previous_direction, run_steps = state
        layer = router.layers[layer_index]
        via_edge = router.clearance + math.ceil(router.via_size / 2)
        if not (
            router._inside(x, y, via_edge)
            and self._long_enough(old_direction, run_steps)
            # A through via reaches every enabled layer directly. Do not
            # cross twice without copper between the transitions to reset
            # a same-layer heading and evade the bend rule.
            and (old_direction != -1 or state == self.start_state)
            and not (
                router.forbid_staircase
                and staircase_history.ends_in_staircase(
                    previous_direction, old_direction
                )
            )
        ):
            return
        for other, other_layer in enumerate(router.layers):
            if other != layer_index and (x, y) not in router.blocked[other_layer]:
                if self.topology is not None and math.isinf(
                    self._relaxed_cost(x, y, other)
                ):
                    continue
                reuse = {layer, other_layer} <= router.existing_vias.get((x, y), set())
                if not reuse and (
                    not router.allow_new_vias
                    or (x, y) in router.via_blocked
                    or (x, y) in {(self.sx, self.sy), (self.ex, self.ey)}
                ):
                    continue
                heading = old_direction if router.straight_vias else -1
                nxt = (x, y, other, heading, -1, 0)
                self._offer(state, nxt, cost + (0 if reuse else router.weights.via))

    def _offer(self, current: tuple, nxt: tuple, cost: float) -> None:
        """Queue a search state that a cheaper path reaches.

        Records nxt, reached from current at cost, and pushes it on the queue when
        that beats its best known cost.
        """
        if cost + 1e-12 < self.distances.get(nxt, math.inf):
            self.distances[nxt] = cost
            self.previous[nxt] = current
            heapq.heappush(
                self.queue,
                (
                    cost + self._heuristic(nxt[0], nxt[1], nxt[2]),
                    cost,
                    next(self.serial),
                    nxt,
                ),
            )

    def _materialize(self, final: tuple) -> Route:
        """Reconstruct one goal path for cost and context checks."""
        router = self.router
        states = [final]
        while states[-1] != self.start_state:
            states.append(self.previous[states[-1]])
        states.reverse()
        segments: list[Segment] = []
        vias: list[Via] = []
        reused_vias: list[Via] = []
        length_mm = 0.0
        bends = 0
        prior_direction = -1
        last_was_via = False
        for first, last in zip(states, states[1:]):
            x, y, layer, _, _, _ = first
            nx, ny, new_layer, direction, _, _ = last
            a, b = router._point(x, y), router._point(nx, ny)
            if layer != new_layer:
                via = Via(a, router.layers[layer], router.layers[new_layer])
                if {via.from_layer, via.to_layer} <= router.existing_vias.get(
                    (x, y), set()
                ):
                    reused_vias.append(via)
                else:
                    vias.append(via)
                prior_direction = -1
                last_was_via = True
                continue
            length_mm += math.hypot(nx - x, ny - y) * self.step_mm
            if prior_direction != -1 and direction != prior_direction:
                bends += 1
            if (
                segments
                and not last_was_via
                and prior_direction == direction
                and segments[-1].layer == router.layers[layer]
                and segments[-1].end == a
            ):
                segments[-1] = Segment(segments[-1].start, b, router.layers[layer])
            else:
                segments.append(Segment(a, b, router.layers[layer]))
            prior_direction = direction
            last_was_via = False
        return Route(
            tuple(segments),
            tuple(vias),
            tuple(reused_vias),
            length_mm,
            bends,
            self.distances[final],
            self.expanded,
        )
