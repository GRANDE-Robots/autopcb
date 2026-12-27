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
import math

from pcb.net_routing.congestion import Claims, GridShape, Prices
from pcb.net_routing.steps import tell_step
from pcb.net_routing.tree_growth import Connection, PlanningNet, TreeGrowth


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


class NegotiatedPlan:
    """Plans every net together: each round re-plans the nets that are too close to
    another at the current prices and raises the price of the places they contest."""

    def __init__(self, shape: GridShape):
        """Create a planner for one grid.

        Inputs:
            shape: size and spacing of the grid.
        """
        self.shape = shape
        self.grow = TreeGrowth(shape)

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
        given_up = {net.name: self.grow.walled_in(net) for net in nets}
        if not leave_out and any(given_up.values()):
            return Negotiation(
                False,
                (),
                unreachable=next(name for name, islands in given_up.items() if islands),
            )
        waiting, late = {net.name for net in nets}, False
        while waiting and not late:
            turn = [net for net in nets if net.name in waiting]
            for done, net in enumerate(turn, 1):
                tell_step(
                    "plan", turn=len(shared_states) + 1, done=done, total=len(turn)
                )
                claims.release(net.name)
                tree = self.grow(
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
