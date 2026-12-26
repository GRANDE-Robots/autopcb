"""negotiation.py: plan every net of a request together by negotiated congestion.

The planner works on grid cells only. Nets may share cells at a price that rises
each round, until no two nets are closer than their copper allows. The result is a
suggestion for the detailed router: a net order and each net's connections. It
proves nothing when it fails.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
import heapq
import math

from pcb.route_optimizer import DIRECTIONS

# What a diagonal step costs beyond a straight one of the same number of columns.
DIAGONAL = math.sqrt(2) - 1


@dataclass(frozen=True)
class GridShape:
    """The size and spacing of a planning grid.

    A state is one cell on one layer: ``layer * columns * rows + row * columns +
    column``.

    Inputs:
        columns, rows, layers: number of cells along each axis.
        track_reach: centre spacing two tracks of different nets must exceed, in cells.
        via_track_reach: centre spacing of a via and another net's track, in cells.
        via_reach: centre spacing of two nets' vias, in cells.
    """

    columns: int
    rows: int
    layers: int
    track_reach: float
    via_track_reach: float
    via_reach: float

    @property
    def area(self) -> int:
        """Cells on one layer."""
        return self.columns * self.rows

    def disc(self, reach: float) -> tuple[tuple[int, int], ...]:
        """Cell offsets no farther than a reach, as in the detailed router's masks."""
        span = range(-math.ceil(reach), math.ceil(reach) + 1)
        return tuple(
            (dx, dy) for dx in span for dy in span if math.hypot(dx, dy) <= reach + 1e-9
        )

    def around(self, cell: int, disc: tuple[tuple[int, int], ...]):
        """Yield the cells of a disc around a cell, clipped to the grid."""
        row, column = divmod(cell, self.columns)
        for dx, dy in disc:
            x, y = column + dx, row + dy
            if 0 <= x < self.columns and 0 <= y < self.rows:
                yield y * self.columns + x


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
    """

    name: str
    blocked: bytearray
    via_blocked: bytearray
    islands: tuple[frozenset[int], ...]
    layer_cost: tuple[float, ...]
    via_cost: float


@dataclass(frozen=True)
class Connection:
    """One planned connection of a net.

    Inputs:
        island: index of the island that this connection joins to the tree.
        states: path from the tree built so far to the island.
    """

    island: int
    states: tuple[int, ...]


@dataclass(frozen=True)
class Negotiation:
    """The outcome of planning a set of nets together.

    Inputs:
        converged: whether every net that is not left out has a tree and no two trees
            are too close.
        shared_states: contested states after each round.
        connections: planned connections by net; empty unless converged.
        order: nets from the one that gave way least to the one that gave way most;
            empty unless converged.
        contested: contested states by net when the rounds ended without agreement.
        unreachable: a net with no path even alone, or None.
        left_out: nets that got no tree so that the others could agree.
        left_open: nets whose tree misses some of their islands.
        out_of_time: whether the time for planning ended the rounds.
    """

    converged: bool
    shared_states: tuple[int, ...]
    connections: dict[str, tuple[Connection, ...]] = field(default_factory=dict)
    order: tuple[str, ...] = ()
    contested: dict[str, frozenset[int]] = field(default_factory=dict)
    unreachable: str | None = None
    left_out: tuple[str, ...] = ()
    left_open: tuple[str, ...] = ()
    out_of_time: bool = False


class Claims:
    """The grid states that the nets' planned copper keeps other nets out of."""

    def __init__(self, shape: GridShape):
        """Start with no claims.

        Inputs:
            shape: size and spacing of the grid.
        """
        self.shape = shape
        self.tracks = [0] * (shape.area * shape.layers)
        self.vias = [0] * shape.area
        self._discs = tuple(
            shape.disc(reach)
            for reach in (shape.track_reach, shape.via_track_reach, shape.via_reach)
        )
        self._halos: dict[str, tuple[set[int], set[int]]] = {}

    def release(self, name: str) -> None:
        """Drop a net's claims, if it has any."""
        tracks, vias = self._halos.pop(name, ((), ()))
        for state in tracks:
            self.tracks[state] -= 1
        for cell in vias:
            self.vias[cell] -= 1

    def claim(self, name: str, states: set[int], vias: set[int]) -> None:
        """Claim the surroundings of a net's planned copper.

        Inputs:
            name: net name.
            states: track centre states.
            vias: via centre cells; a via claims every layer.
        """
        shape, area = self.shape, self.shape.area
        track_disc, mixed_disc, via_disc = self._discs
        track_halo, via_halo = set(), set()
        for state in states:
            base, cell = state - state % area, state % area
            track_halo.update(base + near for near in shape.around(cell, track_disc))
            via_halo.update(shape.around(cell, mixed_disc))
        for cell in vias:
            via_halo.update(shape.around(cell, via_disc))
            for near in shape.around(cell, mixed_disc):
                track_halo.update(layer * area + near for layer in range(shape.layers))
        self._halos[name] = track_halo, via_halo
        for state in track_halo:
            self.tracks[state] += 1
        for cell in via_halo:
            self.vias[cell] += 1

    def others(self, name: str, states: set[int], vias: set[int]):
        """Count the other nets too close to a net's planned copper.

        Outputs:
            Two maps, from track state and from via cell to the number of other nets,
            without the uncontested ones.
        """
        track_halo, via_halo = self._halos[name]
        return (
            {
                state: count
                for state in states
                if (count := self.tracks[state] - (state in track_halo)) > 0
            },
            {
                cell: count
                for cell in vias
                if (count := self.vias[cell] - (cell in via_halo)) > 0
            },
        )


class Prices:
    """What the places on a grid cost while nets contest them."""

    # Rounds without a new low in contested places after which nets do not all fit.
    PATIENCE = 8
    GROWTH = 1.6
    HISTORY_STEP = 0.5

    def __init__(self, shape: GridShape, present: float = 0.0):
        """Start with places that nets have never contested.

        Inputs:
            shape: size and spacing of the grid.
            present: price now of a place another net claims.
        """
        self.present = present
        self.tracks = [0.0] * (shape.area * shape.layers)
        self.vias = [0.0] * shape.area
        self.lowest, self.stale = math.inf, 0
        self.pressure: Counter[str] = Counter()

    def rise(self, contested: dict[str, tuple[dict, dict]]) -> int:
        """Make contested places dearer for every later round.

        Inputs:
            contested: track states and via cells with their number of other nets, by
                net.
        Outputs:
            How many places are contested.
        """
        for name, (tracks, vias) in contested.items():
            for history, counts in ((self.tracks, tracks), (self.vias, vias)):
                for place, count in counts.items():
                    history[place] += self.HISTORY_STEP * count
            self.pressure[name] += len(tracks) + len(vias)
        total = sum(len(tracks) + len(vias) for tracks, vias in contested.values())
        self.stale = 0 if total < self.lowest else self.stale + 1
        self.lowest = min(total, self.lowest)
        self.present = self.present * self.GROWTH or 1.0
        return total

    @property
    def settled(self) -> bool:
        """Whether more rounds have stopped helping."""
        return self.stale >= self.PATIENCE


class NegotiatedPlan:
    """Plans every net together: each round re-plans the nets that are too close to
    another at the current prices and raises the price of the places they contest."""

    def __init__(self, shape: GridShape):
        """Create a planner for one grid.

        Inputs:
            shape: size and spacing of the grid.
        """
        self.shape = shape
        self.steps = tuple((dx, dy, math.hypot(dx, dy)) for dx, dy in DIRECTIONS)

    def __call__(
        self,
        nets: tuple[PlanningNet, ...],
        expired: Callable[[], bool],
        *,
        leave_out: bool = False,
    ) -> Negotiation:
        """Negotiate until no two nets are too close.

        Inputs:
            nets: nets to plan, each with at least one island.
            expired: tells whether the time for planning is used up.
            leave_out: plan the connections that fit. An island without a path is left
                open. When more rounds stop helping, so is the smaller part of the most
                contested net on either side of its contested connections. When the time
                is up, this goes on until the rest agree.
        Outputs:
            The negotiation. Without ``leave_out`` it does not converge when a net has
            no path even alone, when more rounds stop helping or when the time is up.
        """
        claims, prices = Claims(self.shape), Prices(self.shape)
        trees: dict[str, tuple[Connection, ...]] = {}
        alone: dict[str, float] = {}
        shared_states = []
        given_up = {net.name: set() for net in nets}
        waiting, late = {net.name for net in nets}, False
        while waiting and not late:
            for net in (net for net in nets if net.name in waiting):
                claims.release(net.name)
                tree = self._tree(
                    net, claims, prices, expired, given_up[net.name], leave_out
                )
                late = tree is None and expired()
                if tree is not None:
                    trees[net.name] = tree
                    alone.setdefault(net.name, self._length(net, tree))
                elif not late:
                    trees.pop(net.name, None)
                    if not leave_out:
                        return Negotiation(
                            False, tuple(shared_states), unreachable=net.name
                        )
                if net.name in trees:
                    claims.claim(net.name, *self._copper(trees[net.name]))
                if late:
                    break
            contested = self._contested(trees, claims)
            shared_states.append(prices.rise(contested))
            if not leave_out and (late or contested and prices.settled):
                return Negotiation(
                    False,
                    tuple(shared_states),
                    contested={
                        name: frozenset((*tracks, *vias))
                        for name, (tracks, vias) in contested.items()
                    },
                    out_of_time=late,
                )
            while contested and (late or prices.settled):
                worst = max(
                    (net for net in nets if net.name in contested),
                    key=lambda net: prices.pressure[net.name] / len(trees[net.name]),
                )
                claims.release(worst.name)
                tree, apart = self._uncontested(
                    worst, trees.pop(worst.name), *contested[worst.name]
                )
                given_up[worst.name] |= apart
                if tree:
                    trees[worst.name] = tree
                    claims.claim(worst.name, *self._copper(tree))
                contested = self._contested(trees, claims)
                if not late:
                    prices = Prices(self.shape, 1.0)
            waiting = contested.keys()
        planned = tuple(net for net in nets if net.name in trees)
        return Negotiation(
            True,
            tuple(shared_states),
            trees,
            self._order(planned, trees, alone, given_up),
            left_out=tuple(net.name for net in nets if net.name not in trees),
            left_open=tuple(net.name for net in planned if given_up[net.name]),
            out_of_time=late,
        )

    def _order(
        self, nets, trees, alone: dict[str, float], given_up: dict[str, set[int]]
    ) -> tuple[str, ...]:
        """Order the nets by the islands they leave open, and then by how far the plan
        pushed them from their cheapest tree.

        Inputs:
            nets: the planned nets.
            trees: planned connections by net.
            alone: cost of each net's tree before any price was charged.
            given_up: islands that each net leaves open.
        Outputs:
            Net names, the least diverted first and the longest first among equals.
        """

        def diversion(net: PlanningNet) -> tuple[int, float, float, str]:
            """Sort key: open islands, growth of the tree's cost, its cost alone, name."""
            before = alone[net.name]
            growth = self._length(net, trees[net.name]) / before if before else 1.0
            return len(given_up[net.name]), round(growth, 9), -before, net.name

        return tuple(net.name for net in sorted(nets, key=diversion))

    def _copper(self, tree: tuple[Connection, ...]) -> tuple[set[int], set[int]]:
        """The track centre states and via centre cells of a tree."""
        area = self.shape.area
        states = {state for connection in tree for state in connection.states}
        vias = {
            first % area
            for connection in tree
            for first, second in zip(connection.states, connection.states[1:])
            if first % area == second % area
        }
        return states, vias

    def _length(self, net: PlanningNet, tree: tuple[Connection, ...]) -> float:
        """The cost of a tree without any congestion price, in cells of travel."""
        area, columns = self.shape.area, self.shape.columns
        total = 0.0
        for connection in tree:
            for first, second in zip(connection.states, connection.states[1:]):
                if first % area == second % area:
                    total += net.via_cost
                    continue
                straight = abs(first - second) in (1, columns)
                total += net.layer_cost[first // area] * (
                    1.0 if straight else math.sqrt(2)
                )
        return total

    def _contested(self, trees, claims: Claims) -> dict[str, tuple[dict, dict]]:
        """Find the planned copper that is too close to another net's.

        Outputs:
            Track states and via cells with their number of other nets, by net, for the
            contested nets.
        """
        places = {
            name: claims.others(name, *self._copper(tree))
            for name, tree in trees.items()
        }
        return {name: pair for name, pair in places.items() if any(pair)}

    def _uncontested(
        self,
        net: PlanningNet,
        tree: tuple[Connection, ...],
        tracks: dict[int, int],
        vias: dict[int, int],
    ) -> tuple[tuple[Connection, ...], set[int]]:
        """Cut a tree at its contested connections and keep the largest part.

        Inputs:
            net: the net of the tree.
            tree: its planned connections.
            tracks: contested track states.
            vias: contested via cells.
        Outputs:
            The connections of the part and the islands outside it.
        """
        parts = list(range(len(net.islands)))
        joined = [connection.island for connection in reversed(tree)]
        first = [island for island in parts if island not in joined]
        # Islands may share states; a connection starts from the one that joined first.
        owner = {
            state: island
            for island in (*joined, *first)
            for state in net.islands[island]
        }
        kept = []
        for connection in tree:
            states, cells = self._copper((connection,))
            start = owner.get(connection.states[0])
            if start is None or states & tracks.keys() or cells & vias.keys():
                continue
            whole, part = parts[start], parts[connection.island]
            parts = [whole if other == part else other for other in parts]
            owner |= dict.fromkeys(states, start)
            kept.append(connection)
        ((largest, _),) = Counter(parts).most_common(1)
        return (
            tuple(link for link in kept if parts[link.island] == largest),
            {island for island, part in enumerate(parts) if part != largest},
        )

    def _tree(
        self,
        net: PlanningNet,
        claims: Claims,
        prices: Prices,
        expired,
        given_up: set[int],
        leave_out: bool,
    ) -> tuple[Connection, ...] | None:
        """Grow a net's tree by its cheapest next connection until all islands join.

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
        terminals = frozenset().union(*net.islands)
        waiting = {
            index: states
            for index, states in enumerate(net.islands)
            if index not in given_up
        }
        root = min(waiting)
        tree = set(waiting.pop(root))
        connections = []
        while waiting:
            goals = {state: i for i, states in waiting.items() for state in states}
            # An island may lie outside the grid.
            states = goals and self._path(
                net, tree, goals, terminals, claims, prices, expired
            )
            if states:
                island = goals[states[-1]]
                connections.append(Connection(island, states))
                tree.update(states, waiting.pop(island))
            elif not leave_out or expired():
                return None
            elif connections:
                given_up.update(waiting)
                break
            else:
                given_up.add(root)
                root = min(waiting)
                tree = set(waiting.pop(root))
        return tuple(connections) or None

    def _backtrack(self, state: int, cost: list, parent: list) -> tuple[int, ...]:
        """Follow a finished search back from a goal, going straight on where costs tie.

        Inputs:
            state: the goal reached.
            cost: cheapest cost of every state reached.
            parent: the state before each one, or -1 at a start.
        """
        columns, area = self.shape.columns, self.shape.area
        path, heading = [state], None
        while (before := parent[state]) >= 0:
            step = self._step(before, state)
            if heading and step:
                dx, dy, length = heading
                column, row = state % columns - dx, state % area // columns - dy
                straight = state - dy * columns - dx
                # Every step into a state costs the same for each cell of travel.
                if (
                    0 <= column < columns
                    and 0 <= row < self.shape.rows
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

    def _path(
        self, net, starts, goals, terminals, claims, prices, expired
    ) -> tuple[int, ...] | None:
        """The cheapest path from any start to any goal, by the A* method.

        Outputs:
            The states of the path in order; None without one or when the time is up.
        """
        columns, rows, area = self.shape.columns, self.shape.rows, self.shape.area
        track_history, via_history, price = prices.tracks, prices.vias, prices.present
        blocked, claimed = net.blocked, claims.tracks
        cost = [math.inf] * len(blocked)
        parent = [-1] * len(blocked)
        for state in starts:
            cost[state] = 0.0
        across, down = self._remaining(goals, min(net.layer_cost))
        done = bytearray(len(blocked))
        # Starting in a fixed order keeps the plan the same from run to run.
        queue = []
        for state in sorted(starts):
            row, column = divmod(state % area, columns)
            a, b = across[column], down[row]
            queue.append((a + DIAGONAL * b if a > b else b + DIAGONAL * a, state))
        heapq.heapify(queue)
        settled = 0
        while queue:
            _, state = heapq.heappop(queue)
            if done[state]:
                continue
            done[state] = 1
            value = cost[state]
            if state in goals:
                return self._backtrack(state, cost, parent)
            if settled % 1024 == 0 and expired():
                return None
            settled += 1
            layer, cell = divmod(state, area)
            row, column = divmod(cell, columns)
            travel = net.layer_cost[layer]
            for dx, dy, length in self.steps:
                if not (0 <= column + dx < columns and 0 <= row + dy < rows):
                    continue
                following = state + dy * columns + dx
                if blocked[following] and following not in terminals:
                    continue
                updated = value + (
                    length
                    * travel
                    * (1.0 + track_history[following])
                    * (1.0 + price * claimed[following])
                )
                if updated < cost[following]:
                    cost[following] = updated
                    parent[following] = state
                    a, b = across[column + dx], down[row + dy]
                    updated += a + DIAGONAL * b if a > b else b + DIAGONAL * a
                    heapq.heappush(queue, (updated, following))
            if self.shape.layers == 1 or net.via_blocked[cell]:
                continue
            updated = value + (
                net.via_cost
                * (1.0 + via_history[cell])
                * (1.0 + price * claims.vias[cell])
            )
            a, b = across[column], down[row]
            ahead = a + DIAGONAL * b if a > b else b + DIAGONAL * a
            for following in range(cell, len(blocked), area):
                if not blocked[following] and updated < cost[following]:
                    cost[following] = updated
                    parent[following] = state
                    heapq.heappush(queue, (updated + ahead, following))
        return None

    def _remaining(self, goals, travel: float) -> tuple[list[float], list[float]]:
        """The least cost of the way to the box around the goals.

        Inputs:
            goals: states to reach.
            travel: lowest cost per cell of travel.
        Outputs:
            The cost of the way along the rows by column, and of that along the columns
            by row. The larger of the two and ``DIAGONAL`` times the smaller never
            exceed the cost of a path.
        """
        cells = [divmod(state % self.shape.area, self.shape.columns) for state in goals]
        costs = []
        for places, size in (
            ([column for _, column in cells], self.shape.columns),
            ([row for row, _ in cells], self.shape.rows),
        ):
            low, high = min(places), max(places)
            costs.append(
                [travel * max(low - place, 0, place - high) for place in range(size)]
            )
        return tuple(costs)
