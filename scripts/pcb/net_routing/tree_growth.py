"""tree_growth.py: plan the connections that join the islands of one net on a grid.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Set
from dataclasses import dataclass
import heapq
from itertools import product
import math

from pcb.net_routing.congestion import Claims, CopperSize, GridShape, Prices
from pcb.route_optimizer import DIRECTIONS

# What a diagonal step costs beyond a straight one of the same number of columns.
DIAGONAL = math.sqrt(2) - 1


@dataclass(frozen=True)
class PlanningNet:
    """One net on the planning grid.

    Inputs:
        name: net name.
        blocked: one byte per state; nonzero where the track centre may not go.
        via_blocked: one byte per cell; nonzero where no via may be placed.
        islands: states of each group of pads or copper that is already joined.
        layer_cost: cost per cell of travel on each layer.
        via_cost: cost of one via, in cells of travel.
        size: the size of its copper.
    """

    name: str
    blocked: bytearray
    via_blocked: bytearray
    islands: tuple[frozenset[int], ...]
    layer_cost: tuple[float, ...]
    via_cost: float
    size: CopperSize


@dataclass(frozen=True)
class Connection:
    """One planned connection of a net.

    Inputs:
        island: index of the island that this connection joins to the tree.
        states: path from the tree built so far to the island.
        origin: index of the island that it starts from, or of the island whose
            connection it starts from.
    """

    island: int
    states: tuple[int, ...]
    origin: int


class Approach(dict[int, float]):
    """The cost of the unblocked way from a cell to the nearest box around an island.

    Each cell is worked out when it is first asked for.
    """

    def __init__(
        self, shape: GridShape, islands: Iterable[frozenset[int]], travel: float
    ):
        """Draw the boxes.

        Inputs:
            shape: size of the grid.
            islands: states of each island; those without a state have no box.
            travel: cost per cell of travel.
        """
        super().__init__()
        self._columns, self._travel = shape.columns, travel
        self._boxes = []
        for states in filter(None, islands):
            rows, columns = zip(
                *(divmod(state % shape.area, shape.columns) for state in states)
            )
            self._boxes.append((min(columns), max(columns), min(rows), max(rows)))

    def __missing__(self, cell: int) -> float:
        """Work out a cell."""
        row, column = divmod(cell, self._columns)
        nearest = math.inf
        for left, right, top, bottom in self._boxes:
            across = max(left - column, 0, column - right)
            down = max(top - row, 0, row - bottom)
            nearest = min(nearest, max(across, down) + DIAGONAL * min(across, down))
        self[cell] = cost = nearest * self._travel
        return cost


class TreeGrowth:
    """Joins the islands of a net one by one, each time by the cheapest connection.

    One search by the A* method serves the whole tree: the copper of each connection
    becomes another place to start from, and the costs found so far stay.
    """

    # Islands left above which the nearest is close by and needs no estimate.
    FEW = 12
    # Most places of a pocket that is looked at before the search.
    POCKET = 1024

    def __init__(self, shape: GridShape):
        """Create a search for one grid.

        Inputs:
            shape: size of the grid.
        """
        self.shape = shape
        self._steps = {
            (left, right, up, down): tuple(
                (
                    dy * shape.columns + dx,
                    math.hypot(dx, dy),
                    dx
                    and dy
                    and shape.states + min(dy, 0) * shape.columns + min(dx, 0),
                )
                for dx, dy in DIRECTIONS
                if (left, True, right)[dx + 1] and (up, True, down)[dy + 1]
            )
            for left, right, up, down in product((False, True), repeat=4)
        }

    def __call__(
        self,
        net: PlanningNet,
        claims: Claims,
        prices: Prices,
        expired: Callable[[], bool],
        given_up: set[int],
        leave_out: bool,
    ) -> tuple[Connection, ...] | None:
        """Plan the tree of a net.

        Inputs:
            net: the net to plan.
            claims: surroundings of the other nets' copper.
            prices: what contested places cost now.
            expired: tells whether the time for planning is used up.
            given_up: islands to leave open. Those without a path join them.
            leave_out: whether islands may be left open.
        Outputs:
            The connections in the order they were made, or None when there are none, an
            island may not be left open or the time is up.
        """
        waiting = {
            index: states
            for index, states in enumerate(net.islands)
            if index not in given_up
        }
        connections = []
        while waiting:
            root = min(waiting)
            del waiting[root]
            connections = self._joined(net, root, waiting, claims, prices, expired)
            if not waiting:
                break
            if not leave_out or expired():
                return None
            if connections:
                given_up.update(waiting)
                break
            given_up.add(root)
        return tuple(connections) or None

    def _joined(
        self,
        net: PlanningNet,
        root: int,
        waiting: dict[int, frozenset[int]],
        claims: Claims,
        prices: Prices,
        expired: Callable[[], bool],
    ) -> list[Connection]:
        """Join islands to one of them until no other can be reached or time is up.

        Inputs:
            net, claims, prices, expired: as for ``__call__``.
            root: index of the island to start from.
            waiting: states of the others by index. Those that are joined go.
        """
        shape, blocked = self.shape, net.blocked
        columns, area = shape.columns, shape.area
        track_history, via_history, price = prices.tracks, prices.vias, prices.present
        claimed, vias_claimed = claims.counts(net.name)
        # Tracks may enter blocked places of the net's own islands, vias may not.
        shut = bytearray(blocked)
        for state in frozenset().union(*net.islands):
            shut[state] = 0
        closed = bytearray(shut)
        cost, parent = [math.inf] * len(blocked), [-1] * len(blocked)
        # The estimated cost of the whole way, the cost up to a state and the state.
        queue: list[tuple[float, float, int]] = []
        connections, settled, begin = [], 0, net.islands[root]
        # The island that brought each state of the tree. The first one counts.
        origin = dict.fromkeys(begin, root)
        goals = frozenset().union(*waiting.values())
        ahead = self._approach(net, waiting)
        while waiting:
            # Starting in a fixed order keeps the plan the same from run to run.
            for state in sorted(begin):
                if cost[state]:
                    cost[state], parent[state] = 0.0, -1
                    heapq.heappush(queue, (ahead[state % area], 0.0, state))
            begin = ()
            if not queue:
                break
            whole, value, state = heapq.heappop(queue)
            if closed[state] or value > cost[state]:
                continue
            layer, cell = divmod(state, area)
            if whole < value + ahead[cell]:
                # The island that this estimate was made for is joined.
                heapq.heappush(queue, (value + ahead[cell], value, state))
                continue
            if state in goals:
                path = self._backtrack(state, cost, parent, claimed, track_history)
                begin = set(path)
                # Its neighbours have yet to be looked at from here.
                cost[state] = math.inf
                for index in [i for i, states in waiting.items() if state in states]:
                    connections.append(Connection(index, path, origin[path[0]]))
                    island = waiting.pop(index)
                    begin |= island
                    for place in (*path, *island):
                        origin.setdefault(place, index)
                    path = (state,)
                goals = frozenset().union(*waiting.values())
                ahead = self._approach(net, waiting)
                closed = bytearray(shut)
                continue
            if settled % 1024 == 0 and expired():
                break
            settled += 1
            closed[state] = 1
            row, column = divmod(cell, columns)
            travel = net.layer_cost[layer]
            for offset, length, middle in self._around(column, row):
                following = state + offset
                if closed[following]:
                    continue
                history, others = track_history[following], claimed[following]
                if middle:
                    # A diagonal step costs what the dearer of its two places does.
                    middle += state
                    if track_history[middle] > history:
                        history = track_history[middle]
                    if claimed[middle] > others:
                        others = claimed[middle]
                updated = value + length * travel
                if history or others:
                    updated = value + (
                        length * travel * (1.0 + history) * (1.0 + price * others)
                    )
                if updated < cost[following]:
                    cost[following] = updated
                    parent[following] = state
                    heapq.heappush(
                        queue, (updated + ahead[cell + offset], updated, following)
                    )
            if shape.layers == 1 or net.via_blocked[cell]:
                continue
            updated = value + (
                net.via_cost
                * (1.0 + via_history[cell])
                * (1.0 + price * vias_claimed[cell])
            )
            for following in range(cell, len(blocked), area):
                if not blocked[following] and updated < cost[following]:
                    cost[following] = updated
                    parent[following] = state
                    heapq.heappush(queue, (updated + ahead[cell], updated, following))
        return connections

    def walled_in(self, net: PlanningNet) -> set[int]:
        """Find islands with no way to most of the others.

        A search from outside would visit the whole grid before it gave up.

        Outputs:
            Indices of all islands but those of the largest group: one in a pocket, or
            the group of those in none.
        """
        groups, every = self.pockets(net), set(range(len(net.islands)))
        return every - max((every.difference(*groups), *groups), key=len)

    def pockets(self, net: PlanningNet) -> tuple[set[int], ...]:
        """Group the islands that share a closed pocket.

        Outputs:
            Indices of the islands in each pocket of up to ``POCKET`` places.
        """
        groups: list[set[int]] = []
        for index, states in enumerate(net.islands):
            if any(index in group for group in groups):
                continue
            pocket = self.pocket(net, states)
            if pocket is not None:
                inside = {i for i, others in enumerate(net.islands) if others & pocket}
                groups.append(inside | {index})
        return tuple(groups)

    def pocket(self, net: PlanningNet, states: Set[int]) -> set[int] | None:
        """The places that a net can reach from some of its own.

        Outputs:
            The places, or None when there are more than ``POCKET`` others.
        """
        shape, reached, front = self.shape, set(states), list(states)
        terminals = frozenset().union(*net.islands)
        while front:
            if len(reached) > len(states) + self.POCKET:
                return None
            state = front.pop()
            row, column = divmod(state % shape.area, shape.columns)
            beside = [state + offset for offset, *_ in self._around(column, row)]
            if shape.layers > 1 and not net.via_blocked[state % shape.area]:
                beside += range(state % shape.area, len(net.blocked), shape.area)
            for following in beside:
                if following not in reached and (
                    not net.blocked[following] or following in terminals
                ):
                    reached.add(following)
                    front.append(following)
        return reached

    def _around(self, column: int, row: int) -> tuple[tuple[int, float, int], ...]:
        """The steps from a cell that stay on the grid.

        Outputs:
            For each, the change of the state, the length in cells and how far the track
            place in its middle is from the state. The last is 0 for a straight step.
        """
        return self._steps[
            column > 0,
            column < self.shape.columns - 1,
            row > 0,
            row < self.shape.rows - 1,
        ]

    def _approach(
        self, net: PlanningNet, waiting: dict[int, frozenset[int]]
    ) -> dict[int, float]:
        """The estimated cost of the way from each cell to the nearest waiting island."""
        if len(waiting) > self.FEW:
            return defaultdict(float)
        return Approach(self.shape, waiting.values(), min(net.layer_cost))

    def _backtrack(
        self, state: int, cost: list, parent: list, claimed: list, history: list
    ) -> tuple[int, ...]:
        """Follow a finished search back from a goal, going straight on where costs tie.

        Inputs:
            state: the goal reached.
            cost: cheapest cost of every state reached.
            parent: the state before each one, or -1 at a start.
            claimed, history: what makes each track place dearer.
        """
        columns, area = self.shape.columns, self.shape.area
        path, heading = [state], None
        while (before := parent[state]) >= 0:
            step = self._step(before, state)
            if heading and step:
                dx, dy, length = heading
                column, row = state % columns - dx, state % area // columns - dy
                straight = state - dy * columns - dx
                middle = self.shape.middle(straight, state)
                # Steps into a state cost the same for each cell of travel, unless the
                # middle of a diagonal one is dearer.
                if (
                    0 <= column < columns
                    and 0 <= row < self.shape.rows
                    and (
                        middle is None
                        or claimed[middle] <= claimed[state]
                        and history[middle] <= history[state]
                    )
                    and math.isclose(
                        (cost[state] - cost[straight]) / length,
                        (cost[state] - cost[before]) / step[2],
                    )
                ):
                    before, step = straight, heading
            state, heading = before, step
            path.append(state)
        return tuple(reversed(path))

    def _step(self, before: int, state: int) -> tuple[int, int, float] | None:
        """Columns, rows and length in cells between two neighbouring states.

        Outputs:
            None for a via.
        """
        columns, area = self.shape.columns, self.shape.area
        if before // area != state // area:
            return None
        dx = state % columns - before % columns
        dy = state % area // columns - before % area // columns
        return dx, dy, math.hypot(dx, dy)
