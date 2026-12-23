"""topology_bound.py: optimistic lower bounds on the cost of a grid search.

The bounds ignore bends and the direction of travel. They count the new vias a
route needs or relax the cost of the search so that the real search can use
them to steer or to prove that no route exists.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from array import array
from collections import deque
import heapq
import math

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
        occupied = []
        for layer in router.layers:
            cells = bytearray(area)
            for x, y in router.blocked[layer]:
                cells[y * nx + x] = 1
            occupied.append(cells)
        via_blocked = bytearray(area)
        for x, y in router.via_blocked:
            via_blocked[y * nx + x] = 1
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


class EnclosedCells:
    """Counts the grid cells around a start that is cut off from every goal."""

    def __call__(
        self,
        router: GridRouter,
        start: tuple[int, int, int],
        goal: tuple[int, int, int],
        more_goals: tuple[tuple[int, int, int], ...] = (),
        *,
        max_cells: int,
    ) -> int:
        """Prove that no chain of free grid cells joins the start to a goal.

        Two cells are joined whenever the router could ever step between them, so
        headings, bends, swept edges and via costs are ignored.

        Inputs:
            start, goal, more_goals: grid states as (x, y, layer index).
            max_cells: cells to visit before the fill gives up.
        Outputs:
            The number of cells joined to the start when none of them is a goal, or 0
            when a goal was met or the limit stopped the fill.
        """
        goals = {goal, *more_goals}
        gx, gy, _ = goal
        blocked = [router.blocked[layer] for layer in router.layers]
        xmin, ymin, xmax, ymax = grid_bounds(
            router, router.clearance + math.ceil(router.width / 2)
        )
        seen = {start}
        frontier = [(0, start)]
        visited = 0
        while frontier:
            state = heapq.heappop(frontier)[1]
            visited += 1
            if state in goals or visited > max_cells:
                return 0
            if visited % 128 == 0:
                router.check_budget()
            x, y, layer = state
            neighbours = [
                (x + dx, y + dy, layer)
                for dx, dy in DIRECTIONS
                if xmin <= x + dx <= xmax and ymin <= y + dy <= ymax
            ]
            neighbours.extend((x, y, other) for other in range(len(blocked)))
            for cell in neighbours:
                if cell not in seen and cell[:2] not in blocked[cell[2]]:
                    seen.add(cell)
                    distance = max(abs(gx - cell[0]), abs(gy - cell[1]))
                    heapq.heappush(frontier, (distance, cell))
        return visited


enclosed_cells = EnclosedCells()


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
        occupied = []
        for layer in router.layers:
            cells = bytearray(area)
            for x, y in router.blocked[layer]:
                cells[y * nx + x] = 1
            occupied.append(cells)
        via_blocked = bytearray(area)
        for x, y in router.via_blocked:
            via_blocked[y * nx + x] = 1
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
