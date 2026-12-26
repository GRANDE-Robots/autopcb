"""topology_bound.py: optimistic lower bounds on the cost of a grid search.

The bounds ignore bends and the direction of travel. They count the new vias a
route needs, relax the cost of the search to steer it, or number the islands of
free cells to prove that no route exists.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from array import array
from collections import deque
import heapq
import itertools
import math
import re

from pcb.route_optimizer import DIRECTIONS, GridRouter


UNREACHABLE = 65535


class GridBounds:
    """Converts a physical margin into the grid cells a track or via may occupy."""

    def __call__(self, router: GridRouter, margin: int) -> tuple[int, int, int, int]:
        """Return exact inclusive grid-index bounds for a physical margin."""
        lower = -(-margin // router.step)
        return (
            lower,
            lower,
            (router.upper.x - router.lower.x - margin) // router.step,
            (router.upper.y - router.lower.y - margin) // router.step,
        )


grid_bounds = GridBounds()


class CellMask:
    """Lays grid cells out row by row as one byte each."""

    def __call__(self, router: GridRouter, cells: set[tuple[int, int]]) -> bytearray:
        """Return a byte per cell of one layer: 1 for the given cells, 0 for others."""
        nx = router.nx
        mask = bytearray(nx * router.ny)
        for x, y in cells:
            mask[y * nx + x] = 1
        return mask


cell_mask = CellMask()


class MinimumVias:
    """Counts, for every grid state, the fewest new vias that reach a goal."""

    def __call__(
        self,
        router: GridRouter,
        goal: tuple[int, int, int],
        more_goals: tuple[tuple[int, int, int], ...] = (),
    ) -> array:
        """Return per-cell minimum via count, ignoring direction and bend constraints.

        Zero-cost existing vias and blocked copper use the same grid as the router.
        Endpoint-specific via prohibitions are deliberately relaxed, making this a
        lower bound for every route searched from a fixed goal. With several goals
        each cell holds its count to the nearest one.
        """
        nx, ny = router.nx, router.ny
        area = nx * ny
        nstates = area * len(router.layers)
        distance = array("H", [UNREACHABLE]) * nstates
        occupied = [cell_mask(router, router.blocked[layer]) for layer in router.layers]
        via_blocked = cell_mask(router, router.via_blocked)
        queue = deque()
        for gx, gy, glayer in (goal, *more_goals):
            goal_id = glayer * area + gy * nx + gx
            distance[goal_id] = 0
            queue.append(goal_id)
        edge = router.clearance + math.ceil(router.width / 2)
        via_edge = router.clearance + math.ceil(router.via_size / 2)
        xmin, ymin, xmax, ymax = grid_bounds(router, edge)
        vxmin, vymin, vxmax, vymax = grid_bounds(router, via_edge)
        expanded = 0
        while queue:
            expanded += 1
            if expanded % 128 == 0:
                router.check_budget()
            state = queue.popleft()
            layer_idx, cell = divmod(state, area)
            y, x = divmod(cell, nx)
            cost = distance[state]
            layer_cells = occupied[layer_idx]
            for dx, dy in DIRECTIONS:
                xx, yy = x + dx, y + dy
                if not (0 <= xx < nx and 0 <= yy < ny):
                    continue
                next_cell = yy * nx + xx
                if layer_cells[next_cell] or not (
                    xmin <= xx <= xmax and ymin <= yy <= ymax
                ):
                    continue
                # The detailed router checks the swept diagonal itself. Adjacent
                # blocked vertices do not necessarily obstruct that diagonal, so
                # excluding it here would make this bound pessimistic.
                next_state = layer_idx * area + next_cell
                if cost < distance[next_state]:
                    distance[next_state] = cost
                    queue.appendleft(next_state)
            if not (vxmin <= x <= vxmax and vymin <= y <= vymax):
                continue
            existing = router.existing_vias.get((x, y), set())
            for other_idx, other_layer in enumerate(router.layers):
                if other_idx == layer_idx or occupied[other_idx][cell]:
                    continue
                reuse = {router.layers[layer_idx], other_layer} <= existing
                if not reuse and (not router.allow_new_vias or via_blocked[cell]):
                    continue
                next_state = other_idx * area + cell
                updated = cost + (0 if reuse else 1)
                if updated < distance[next_state]:
                    distance[next_state] = updated
                    (queue.appendleft if reuse else queue.append)(next_state)
        return distance


minimum_vias = MinimumVias()


class GridIslands:
    """Numbers the islands of free grid cells that a router can move within.

    Steps between free neighbours and permitted layer changes join cells. Headings,
    bends and swept edges are ignored, so different islands prove that no route
    joins two cells, while one island does not prove that a route exists.
    """

    _FREE = re.compile(rb"\0+")

    def __init__(self, router: GridRouter):
        """Join the runs of free cells in every row, between rows and across layers.

        Raises SearchBudgetExceeded from the router's budget check.
        """
        self._nx, self._area = router.nx, router.nx * router.ny
        self._run_of = array("i", [-1]) * (self._area * len(router.layers))
        self._parent: list[int] = []
        rows = [
            self._layer_rows(router, index, cell_mask(router, router.blocked[layer]))
            for index, layer in enumerate(router.layers)
        ]
        self._join_layers(router, rows)
        self._join_vias(router)

    def of(self, cell: tuple[int, int, int]) -> int:
        """Island of an (x, y, layer index) cell, or -1 for a cell without room."""
        x, y, layer = cell
        run = self._run_of[layer * self._area + y * self._nx + x]
        return run if run < 0 else self._island(run)

    def _island(self, run: int) -> int:
        """First run of a run's island, shortening the way to it for later calls."""
        parent = self._parent
        while parent[run] != run:
            parent[run] = parent[parent[run]]
            run = parent[run]
        return run

    def _unite(self, first: int, second: int) -> None:
        """Make two runs part of one island."""
        self._parent[self._island(second)] = self._island(first)

    def _layer_rows(
        self, router: GridRouter, layer: int, blocked: bytearray
    ) -> dict[int, list[tuple[int, int, int]]]:
        """Number the free runs of a layer and join those that touch between rows.

        Outputs:
            The runs of every row as (first x, last x, run number), from left to right.
        """
        nx = self._nx
        xmin, ymin, xmax, ymax = grid_bounds(
            router, router.clearance + math.ceil(router.width / 2)
        )
        rows = {}
        for y in range(ymin, ymax + 1):
            if y % 128 == 127:
                router.check_budget()
            runs = []
            for free in self._FREE.finditer(blocked, y * nx + xmin, y * nx + xmax + 1):
                first, end = free.span()
                run = len(self._parent)
                self._parent.append(run)
                offset = layer * self._area
                self._run_of[offset + first : offset + end] = array("i", [run]) * (
                    end - first
                )
                runs.append((first - y * nx, end - 1 - y * nx, run))
            for _, _, upper, lower in self._overlaps(rows.get(y - 1, ()), runs, 1):
                self._unite(upper, lower)
            rows[y] = runs
        return rows

    @staticmethod
    def _overlaps(upper, lower, reach: int):
        """Pairs of runs of two rows that share columns or lie within reach.

        Inputs:
            upper, lower: runs as (first x, last x, run number), from left to right.
            reach: columns by which two runs may miss each other.
        Outputs:
            Tuples of the first and last shared column and the two run numbers.
        """
        i = j = 0
        while i < len(upper) and j < len(lower):
            (a, b, above), (c, d, below) = upper[i], lower[j]
            first, last = max(a, c), min(b, d)
            if first <= last + reach:
                yield first, last, above, below
            if b < d:
                i += 1
            else:
                j += 1

    def _join_layers(self, router: GridRouter, rows: list[dict]) -> None:
        """Join runs of two layers where a new via fits in a column they share."""
        if not router.allow_new_vias:
            return
        blocked = cell_mask(router, router.via_blocked)
        xmin, ymin, xmax, ymax = grid_bounds(
            router, router.clearance + math.ceil(router.via_size / 2)
        )
        for upper, lower in itertools.combinations(rows, 2):
            for y in range(ymin, ymax + 1):
                if y % 128 == 127:
                    router.check_budget()
                row = y * self._nx
                for first, last, above, below in self._overlaps(
                    upper.get(y, ()), lower.get(y, ()), 0
                ):
                    first, last = max(first, xmin), min(last, xmax)
                    if blocked.find(0, row + first, row + last + 1) >= 0:
                        self._unite(above, below)

    def _join_vias(self, router: GridRouter) -> None:
        """Join the layers that the net's existing vias already connect."""
        xmin, ymin, xmax, ymax = grid_bounds(
            router, router.clearance + math.ceil(router.via_size / 2)
        )
        for (x, y), layers in router.existing_vias.items():
            if not (xmin <= x <= xmax and ymin <= y <= ymax):
                continue
            runs = [
                run
                for index, layer in enumerate(router.layers)
                if layer in layers
                and (run := self._run_of[index * self._area + y * self._nx + x]) >= 0
            ]
            for run in runs[1:]:
                self._unite(runs[0], run)


class RelaxedCosts:
    """Computes, for every grid state, an optimistic cost to reach a goal."""

    def __call__(
        self,
        router: GridRouter,
        goal: tuple[int, int, int],
        *,
        stop_at: tuple[int, int, int] | None = None,
        max_expansions: int | None = None,
        more_goals: tuple[tuple[int, int, int], ...] = (),
    ) -> array:
        """Compute optimistic costs; unfinished cells get the last settled cost.

        With several goals each cell holds its cost to the nearest one, which
        bounds the cost to every one of them.
        """
        nx, ny = router.nx, router.ny
        area = nx * ny
        nstates = area * len(router.layers)
        if max_expansions is not None and (
            isinstance(max_expansions, bool)
            or not isinstance(max_expansions, int)
            or max_expansions < 1
        ):
            raise ValueError("Topology expansion limit must be a positive integer")
        stop_id = None
        if stop_at is not None:
            if (
                not isinstance(stop_at, tuple)
                or len(stop_at) != 3
                or any(isinstance(v, bool) or not isinstance(v, int) for v in stop_at)
                or not 0 <= stop_at[0] < nx
                or not 0 <= stop_at[1] < ny
                or not 0 <= stop_at[2] < len(router.layers)
            ):
                raise ValueError(
                    "Topology start must identify a valid grid cell and layer"
                )
            stop_id = stop_at[2] * area + stop_at[1] * nx + stop_at[0]
        distance = array("d", [math.inf]) * nstates
        settled = (
            bytearray(nstates)
            if stop_id is not None or max_expansions is not None
            else None
        )
        partial = False
        occupied = [cell_mask(router, router.blocked[layer]) for layer in router.layers]
        via_blocked = cell_mask(router, router.via_blocked)
        queue = []
        for gx, gy, glayer in (goal, *more_goals):
            goal_id = glayer * area + gy * nx + gx
            distance[goal_id] = 0
            queue.append((0.0, goal_id))
        heapq.heapify(queue)
        edge = router.clearance + math.ceil(router.width / 2)
        via_edge = router.clearance + math.ceil(router.via_size / 2)
        xmin, ymin, xmax, ymax = grid_bounds(router, edge)
        vxmin, vymin, vxmax, vymax = grid_bounds(router, via_edge)
        step_mm = router.step / 1_000_000
        expanded = 0
        finalized = 0
        while queue:
            expanded += 1
            if expanded % 128 == 0:
                router.check_budget()
            cost, state = heapq.heappop(queue)
            if cost != distance[state]:
                continue
            if settled is not None:
                settled[state] = 1
                finalized += 1
                if state == stop_id or (
                    max_expansions is not None and finalized >= max_expansions
                ):
                    partial = True
                    break
            layer_idx, cell = divmod(state, area)
            y, x = divmod(cell, nx)
            layer = router.layers[layer_idx]
            layer_cells = occupied[layer_idx]
            axial = router.weights.length + router.layer_penalties.get(layer, 0)
            for dx, dy in DIRECTIONS:
                xx, yy = x + dx, y + dy
                if not (0 <= xx < nx and 0 <= yy < ny):
                    continue
                next_cell = yy * nx + xx
                if layer_cells[next_cell] or not (
                    xmin <= xx <= xmax and ymin <= yy <= ymax
                ):
                    continue
                diagonal = bool(dx and dy)
                # Keep the relaxed graph at least as permissive as the detailed
                # swept-edge search; corner vertices may be blocked independently.
                length = step_mm * (math.sqrt(2) if diagonal else 1)
                updated = cost + length * (
                    axial + (router.weights.diagonal if diagonal else 0)
                )
                next_state = layer_idx * area + next_cell
                if updated < distance[next_state]:
                    distance[next_state] = updated
                    heapq.heappush(queue, (updated, next_state))
            if not (vxmin <= x <= vxmax and vymin <= y <= vymax):
                continue
            existing = router.existing_vias.get((x, y), set())
            for other_idx, other_layer in enumerate(router.layers):
                if other_idx == layer_idx or occupied[other_idx][cell]:
                    continue
                reuse = {layer, other_layer} <= existing
                if not reuse and (not router.allow_new_vias or via_blocked[cell]):
                    continue
                next_state = other_idx * area + cell
                updated = cost + (0 if reuse else router.weights.via)
                if updated < distance[next_state]:
                    distance[next_state] = updated
                    heapq.heappush(queue, (updated, next_state))
        if partial:
            # Dijkstra settles in cost order, so every unsettled cell costs at
            # least the last settled one. Tentative distances are upper bounds,
            # and unknown cells must never be mistaken for unreachable cells.
            for index, visited in enumerate(settled):
                if not visited:
                    distance[index] = cost
        return distance


relaxed_costs = RelaxedCosts()
