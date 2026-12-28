"""joint_plan.py: route a request's nets along one plan made for all of them.

The plan comes from ``negotiation.py`` on the grid masks of the detailed router. The
detailed router then makes each planned connection with one or a few path searches and
checks it like any other route.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from dataclasses import replace
from itertools import product
import math
import time

from pcb.net_routing.backend import NativeBackend, Settings
from pcb.net_routing.congestion import GridShape
from pcb.net_routing.geometry import RouteGeometryError, branch_sites
from pcb.net_routing.lean_path import lean_path
from pcb.net_routing.model import Budget, BudgetExhausted, Net, NetPlan, Site
from pcb.net_routing.negotiation import NegotiatedPlan, Negotiation
from pcb.net_routing.net_parts import NetParts
from pcb.net_routing.schedule import BoardPlan
from pcb.net_routing.steps import tell_step
from pcb.net_routing.topology import EMPTY_ROUTE
from pcb.net_routing.tree_growth import Connection, PlanningNet, TreeGrowth
from pcb.route_optimizer import (
    DIRECTIONS,
    GridRouter,
    Obstacle,
    Point,
    Route,
    Segment,
    Via,
)
from pcb.topology_bound import grid_bounds


class PlanningGrid:
    """The planning view of the detailed router's grid for a set of nets."""

    def __init__(self, nets: tuple[Net, ...], backend: NativeBackend):
        """Build the masks of every net.

        Inputs:
            nets: the nets to plan.
            backend: the detailed search the plan is for.
        """
        settings = [backend.settings[net.name] for net in nets]
        first = settings[0]
        self.lower, self.step, self.layers = first.lower, first.step, first.layers
        self.columns = (first.upper.x - first.lower.x) // first.step + 1
        width = max(s.width for s in settings)
        clearance = max(s.clearance for s in settings) - Obstacle.ROUNDING
        via = max(s.size for s in settings)
        self.shape = GridShape(
            self.columns,
            (first.upper.y - first.lower.y) // first.step + 1,
            len(first.layers),
            (width + clearance) / first.step,
            ((width + via) / 2 + clearance) / first.step,
            (via + clearance) / first.step,
        )
        self._growth = TreeGrowth(self.shape)
        self._cuts: dict[Obstacle, tuple[tuple[int, int], ...]] = {}
        self.nets = tuple(self._net(net, backend) for net in nets)

    @staticmethod
    def shared(nets: tuple[Net, ...], backend: NativeBackend) -> bool:
        """Whether the nets are searched on one common grid."""
        return (
            len(
                {
                    (s.lower, s.upper, s.step, s.layers)
                    for s in (backend.settings[net.name] for net in nets)
                }
            )
            == 1
        )

    def _net(self, net: Net, backend: NativeBackend) -> PlanningNet:
        """Copy one net's router masks and mark the cells of its islands."""
        settings, shape = backend.settings[net.name], self.shape
        router = settings.router(
            tuple(backend.clearance_envelope(o, settings) for o in backend.obstacles),
            coverage=backend.coverage(settings),
        )
        blocked = bytearray(b"\1" * (shape.area * shape.layers))
        via_blocked = bytearray(b"\1" * shape.area)
        for index, layer in enumerate(self.layers):
            self._open(blocked, router, index, router.width, router.blocked[layer])
            if math.sqrt(2) * self.step > router.width:
                self._shut(blocked, router, index)
        if router.allow_new_vias:
            self._open(via_blocked, router, 0, router.via_size, router.via_blocked)
        weights = settings.weights
        planned = PlanningNet(
            net.name,
            blocked,
            via_blocked,
            tuple(self._island(net, island.sites) for island in net.islands),
            tuple(
                weights.length + settings.penalties.get(layer, 0)
                for layer in self.layers
            ),
            weights.via / (self.step / 1e6),
        )
        islands = list(planned.islands)
        for inside in self._growth.pockets(planned):
            others = [s for i, s in enumerate(planned.islands) if i not in inside]
            for index in inside if others else ():
                islands[index] = self._escaped(net, planned, index, others, router)
        return replace(planned, islands=tuple(islands))

    def _escaped(
        self,
        net: Net,
        planned: PlanningNet,
        index: int,
        others: list[frozenset[int]],
        router: GridRouter,
    ) -> frozenset[int]:
        """Add states that short tracks beside the grid lines lead to.

        A pad of a fine-pitch chip may lie in a lane that no grid line runs through.

        Inputs:
            net, planned: the net and its view on this grid.
            index: an island in a closed pocket.
            others: states of the islands outside that pocket.
            router: the detailed search of the net.
        Outputs:
            The states of the island and the nearest others from which there is a way
            out; just those of the island when there are none.
        """
        margin = router.clearance + math.ceil(router.width / 2)
        for site in net.islands[index].sites:
            if site.layer not in self.layers or not router._inside_point(
                site.point, margin
            ):
                continue
            base = self.layers.index(site.layer) * self.shape.area
            states = set(planned.islands[index])
            for ring in router._endpoint_option_groups(
                site.point, site.layer, reverse=False
            ):
                for x, y in (router._index(escape[-1]) for escape in ring):
                    states.add(base + y * self.columns + x)
                pocket = self._growth.pocket(planned, states)
                if pocket is None or any(island & pocket for island in others):
                    return frozenset(states)
        return planned.islands[index]

    def _open(self, mask: bytearray, router, layer: int, size: int, blocked) -> None:
        """Clear the cells of one layer where copper of a given size may be centred."""
        columns, base = self.columns, layer * self.shape.area
        left, top, right, bottom = grid_bounds(
            router, router.clearance + math.ceil(size / 2)
        )
        for row in range(top, bottom + 1):
            start = base + row * columns
            mask[start + left : start + right + 1] = bytes(right + 1 - left)
        for x, y in blocked:
            mask[base + y * columns + x] = 1

    def _shut(self, mask: bytearray, router: GridRouter, layer: int) -> None:
        """Block a cell of each move that crosses a keepout between two free cells.

        Copper of other nets has clearance on both sides, which always covers a cell.
        A keepout has none, so a narrow one can lie between the grid lines.
        """
        base = layer * self.shape.area
        for obstacle in router.foreign_obstacles[self.layers[layer]]:
            if obstacle.kind != "keepout":
                continue
            if obstacle not in self._cuts:
                self._cuts[obstacle] = tuple(self._cut_moves(obstacle, router))
            for cell, other in self._cuts[obstacle]:
                if not (mask[base + cell] or mask[base + other]):
                    mask[base + cell] = 1

    def _cut_moves(self, obstacle: Obstacle, router: GridRouter):
        """Yield the cells at both ends of each move that crosses an obstacle."""
        inside = router._covered(obstacle, 0)
        reach = math.ceil(self.step / math.sqrt(2))
        for x, y in sorted(router._covered(obstacle, reach) - inside):
            for dx, dy in DIRECTIONS:
                other = x + dx, y + dy
                if (
                    other not in inside
                    and 0 <= other[0] < self.columns
                    and 0 <= other[1] < self.shape.rows
                    and GridRouter._intersects_box(
                        router._point(x, y), router._point(*other), obstacle, 0
                    )
                ):
                    yield y * self.columns + x, other[1] * self.columns + other[0]

    def _island(self, net: Net, sites: tuple[Site, ...]) -> frozenset[int]:
        """States from which a track is already on an island.

        Outputs:
            The vertices of the grid cell around each site and those on the copper of a
            pad that holds a site.
        """
        states = set()
        for site in sites:
            if site.layer not in self.layers:
                continue
            x, y = site.point.x - self.lower.x, site.point.y - self.lower.y
            vertices = {
                (column, row)
                for column in (x // self.step, -(-x // self.step))
                for row in (y // self.step, -(-y // self.step))
                if 0 <= column < self.columns and 0 <= row < self.shape.rows
            }
            for shape in net.pad_copper.shapes:
                if shape.layer == site.layer and shape.holds(
                    site.point.x, site.point.y
                ):
                    vertices.update(
                        shape.cells(
                            self.lower, self.step, self.columns, self.shape.rows
                        )
                    )
            base = self.layers.index(site.layer) * self.shape.area
            states.update(
                base + row * self.columns + column for column, row in vertices
            )
        return frozenset(states)

    def site(self, state: int) -> Site:
        """The board position and layer of a state."""
        layer, cell = divmod(state, self.shape.area)
        row, column = divmod(cell, self.columns)
        return Site(
            Point(self.lower.x + column * self.step, self.lower.y + row * self.step),
            self.layers[layer],
        )

    def copper(self, connections: tuple[Connection, ...]) -> Route:
        """The tracks and vias of planned connections as a route without cost."""
        segments, vias = [], []
        for connection in connections:
            path = [self.site(state) for state in connection.states]
            for first, last in zip(path, path[1:]):
                if first.layer != last.layer:
                    vias.append(Via(first.point, first.layer, last.layer))
                    continue
                segment = Segment(first.point, last.point, first.layer)
                before = segments[-1] if segments else None
                if (
                    before
                    and (before.end, before.layer) == (segment.start, segment.layer)
                    and GridRouter._direction(before.start, before.end)
                    == GridRouter._direction(segment.start, segment.end)
                ):
                    segments[-1] = Segment(before.start, segment.end, segment.layer)
                else:
                    segments.append(segment)
        return Route(tuple(segments), tuple(vias), (), 0.0, 0, 0.0, 0)


class PlannedTreeSearch:
    """Joins a net's islands in the plan's order; callable like ``whole_net``."""

    STARTS = 3
    ENDS = 2

    def __init__(
        self,
        grid: PlanningGrid,
        connections: dict[str, tuple[Connection, ...]],
        *,
        partial: bool = False,
    ):
        """Follow a plan.

        Inputs:
            grid: the grid the plan was made on.
            connections: planned connections by net.
            partial: keep the connections of a net that succeed when others fail.
        """
        self.grid, self.connections, self.partial = grid, connections, partial
        self.planned = {
            name: NetPlan(name, grid.copper(links))
            for name, links in connections.items()
        }
        # The islands that a net's plan has joined before each of its connections.
        self._before = {}
        for name, links in connections.items():
            islands, before = {self._root(name, links)}, {}
            for link in links:
                before[link.island] = frozenset(islands)
                islands.add(link.island)
            self._before[name] = before

    def __call__(
        self,
        net: Net,
        prior: tuple[NetPlan, ...],
        backend: NativeBackend,
        budget: Budget,
        *,
        rework_cost=None,
    ) -> tuple[NetPlan, ...]:
        """Route the planned connections of a net.

        The planned copper of the nets still to come is kept clear, so that each of them
        finds its own path free when its turn comes. Unless the search is partial, a
        connection that fails that way is tried once more without it. In a partial
        search every connection has its own share of the time, so that one that finds no
        path leaves the others theirs. It first spends it on the nearest pair of access
        sites. One more share and the time that is left go to the other pairs of those
        that failed.

        Outputs:
            One plan, or none. Only a partial search returns a plan with parts that stay
            apart. A connection that fails does not keep those after it from their own.
        """
        done = {net.name, *(plan.net for plan in prior)}
        reserved = tuple(
            plan
            for name, plan in self.planned.items()
            if name not in done and self.connections[name]
        )
        beside = (*prior, *reserved)
        parts = NetParts.apart(net)
        if self.partial:
            for pairs, spare in ((slice(1), 1), (slice(1, None), 0)):
                parts = self._grown(net, beside, backend, budget, parts, pairs, spare)
        else:
            surroundings = (beside, prior) if reserved else (prior,)
            for connection in self.connections[net.name]:
                if not self._waits(net, parts, connection):
                    continue
                parts = self._connect(
                    net, surroundings, backend, budget, parts, connection
                )
                if parts is None:
                    return ()
        route = parts.route
        if parts.islands and route is EMPTY_ROUTE:
            return ()
        if not backend.accept(net, route):
            return ()
        cost = rework_cost(route) if rework_cost else 0.0
        return (NetPlan(net.name, route, cost, parts=parts.islands),)

    def completed(
        self,
        nets: tuple[Net, ...],
        board: BoardPlan,
        backend: NativeBackend,
        budget: Budget,
    ) -> BoardPlan:
        """Try the connections that a board leaves open beside the copper of all nets.

        While nets are still to come, a connection that is squeezed out by their planned
        copper would take a place that several of them need.

        Inputs:
            nets: the planned nets.
            board: their plans, without those of nets that nothing was found for.
        Outputs:
            The board with the connections that find a route now.
        """
        plans = {plan.net: plan for plan in board.plans}
        waiting = [n for n in nets if n.name not in plans or plans[n.name].left_open]
        for index, net in enumerate(waiting):
            tell_step("again", done=index + 1, total=len(waiting))
            plan = plans.get(net.name)
            beside = tuple(other for other in plans.values() if other is not plan)
            before = NetParts.planned(net, plan) if plan else NetParts.apart(net)
            with budget.net_slice(len(waiting) - index):
                parts = self._grown(net, beside, backend, budget, before)
            if parts is not before and backend.accept(net, parts.route):
                # Its newest copper is the last of the board now.
                plans.pop(net.name, None)
                plans[net.name] = NetPlan(net.name, parts.route, parts=parts.islands)
        return BoardPlan(tuple(plans.values()))

    def _grown(
        self,
        net: Net,
        beside: tuple[NetPlan, ...],
        backend: NativeBackend,
        budget: Budget,
        parts: NetParts,
        pairs: slice = slice(None),
        spare: int = 0,
    ) -> NetParts:
        """Join parts of a net by those of its planned connections that find a route.

        Inputs:
            beside: copper of other nets that is kept clear.
            parts: the parts so far.
            pairs: which pairs of access sites to try, counted from the nearest.
            spare: shares of the time to leave.
        Outputs:
            The parts once every connection was tried or the time is up.
        """
        waiting = [
            connection
            for connection in self.connections[net.name]
            if self._waits(net, parts, connection)
        ]
        try:
            for index, connection in enumerate(waiting):
                # One before it may have met the copper of its island.
                if not self._waits(net, parts, connection):
                    continue
                try:
                    with budget.tree_slice(len(waiting) - index + spare):
                        parts = (
                            self._connect(
                                net,
                                (beside,),
                                backend,
                                budget,
                                parts,
                                connection,
                                pairs,
                            )
                            or parts
                        )
                except BudgetExhausted:
                    # Only this connection's share is used up unless the whole time is.
                    budget.check()
        except BudgetExhausted:
            pass
        return parts

    def _waits(self, net: Net, parts: NetParts, connection: Connection) -> bool:
        """Whether a planned connection leads to an island that is still apart from
        those the plan joins before it."""
        before = self._before[net.name][connection.island]
        return not parts.of(connection.island).connected & before

    def _root(self, name: str, connections: list[Connection]) -> int:
        """The island of a net that its planned connections start from."""
        if not connections:
            return 0
        (islands,) = (net.islands for net in self.grid.nets if net.name == name)
        start = connections[0].states[0]
        return next(i for i, states in enumerate(islands) if start in states)

    def _connect(
        self,
        net: Net,
        surroundings: tuple[tuple[NetPlan, ...], ...],
        backend: NativeBackend,
        budget: Budget,
        parts: NetParts,
        connection: Connection,
        pairs: slice = slice(None),
    ) -> NetParts | None:
        """Join parts of a net by one planned connection.

        It starts from any part with an island that the plan joins before it.

        Inputs:
            surroundings: copper of other nets to keep clear, by what is tried first.
            pairs: which pairs of access sites to try, counted from the nearest.
        Outputs:
            The parts with it, or None when no pair of access sites near the planned ends
            gives a route that joins them.
        """
        before = self._before[net.name][connection.island]
        planned = self.grid.site(connection.states[0])
        origins = {
            site: tree
            for tree in parts.trees
            if tree.connected & before
            for site in (
                *(
                    site
                    for index in tree.connected
                    for site in net.islands[index].sites
                ),
                *branch_sites(
                    tree.route.segments, (planned,), budget.limits.branch_sites
                ),
            )
        }
        starts = self._nearest(origins, connection.states[0], self.STARTS)
        ends = self._nearest(
            net.islands[connection.island].sites, connection.states[-1], self.ENDS
        )
        trials = tuple(product(surroundings, starts, ends))[pairs]
        for index, (others, start, end) in enumerate(trials):
            routes = ()
            try:
                with budget.endpoint_slice(len(trials) - index):
                    routes = backend.paths(net, others, parts.route, start, end)
            except BudgetExhausted:
                # Only this trial's share is used up unless the whole time is.
                budget.check()
            for route in routes:
                # A track cut short may meet the net at an angle that its rules refuse.
                for shorten in (lean_path, None):
                    try:
                        path = shorten(route, net, parts.trees) if shorten else route
                        whole = backend.combine(net, (parts.route, path))
                        return parts.joined(
                            origins[start], connection.island, path, whole
                        )
                    except RouteGeometryError as error:
                        budget.failure("combined_geometry", f"{net.name}: {error}")
        return None

    def _nearest(self, sites, state: int, count: int) -> list[Site]:
        """The sites nearest a planned state, those on its layer first."""
        planned = self.grid.site(state)
        return sorted(
            sites,
            key=lambda site: (
                site.layer != planned.layer,
                math.hypot(
                    site.point.x - planned.point.x, site.point.y - planned.point.y
                ),
                site.key,
            ),
        )[:count]


class JointPlan:
    """A plan for the nets of a request and the search that follows it.

    ``order`` holds the planned nets. It is empty when there is nothing to follow;
    ``report`` says why.
    """

    EXPANSIONS_PER_STATE = 4

    def __init__(
        self,
        nets: tuple[Net, ...],
        backend: NativeBackend,
        budget: Budget,
        *,
        alone: bool = False,
    ):
        """Plan the nets together within a share of the remaining time.

        Inputs:
            nets: the request's nets.
            backend: the detailed search, which supplies the grid masks.
            budget: the request's budget.
            alone: no other search follows a failed plan, so it may use half of the
                time instead of a quarter, and it leaves out nets and connections
                that do not fit.
        """
        self.order: tuple[str, ...] = ()
        open_nets = tuple(net for net in nets if len(net.islands) > 1)
        if len(open_nets) < (1 if alone else 2):
            self.report = {"status": "skipped", "reason": "fewer than two open nets"}
            return
        if not PlanningGrid.shared(open_nets, backend):
            self.report = {"status": "skipped", "reason": "nets use different grids"}
            return
        with budget.net_slice(2 if alone else 4):
            deadline = budget.slice_deadline
            grid = PlanningGrid(open_nets, backend)
            result = NegotiatedPlan(grid.shape)(
                grid.nets, lambda: time.monotonic() >= deadline, leave_out=alone
            )
        self.report = self._report(result, grid)
        if not result.order:
            return
        connected = tuple(net.name for net in nets if len(net.islands) <= 1)
        self.order = (*connected, *result.order)
        self.search = PlannedTreeSearch(
            grid,
            {**dict.fromkeys(connected, ()), **result.connections},
            partial=alone,
        )
        self.backend = NativeBackend(
            {
                name: self._directed(setting, grid, result.connections.get(name))
                for name, setting in backend.settings.items()
            },
            backend.obstacles,
            budget,
            path_candidates=1,
        )

    def _directed(
        self,
        setting: Settings,
        grid: PlanningGrid,
        connections: tuple[Connection, ...] | None,
    ) -> Settings:
        """Settings for a search that already knows which way round to go.

        The search keeps to the layers of the net's plan. The bound that sees walls
        steers it, and the first legal route is enough because the plan has chosen the
        corridor.
        """
        if not connections:
            return setting
        used = {
            state // grid.shape.area
            for connection in connections
            for state in connection.states
        }
        return Settings(
            {
                **setting.raw,
                "layers": [grid.layers[index] for index in sorted(used)],
                "first_feasible": True,
                "topology_heuristic": True,
                "heuristic_weight": 2.0,
                "max_expansions": self.EXPANSIONS_PER_STATE
                * grid.shape.area
                * len(used),
            },
            setting.native,
            setting.copper,
            setting.board_bounds,
            setting.edge_clearance,
            setting.saved_rules,
        )

    @staticmethod
    def _report(result: Negotiation, grid: PlanningGrid) -> dict:
        """Describe a negotiation for the result file, with places in mm."""
        partial = result.left_out or result.left_open
        planned = "partial" if partial else "converged"
        report = {
            "status": planned if result.order else "not_converged",
            "rounds": len(result.shared_states),
        }
        if result.order:
            report["order"] = list(result.order)
        if result.left_out:
            report["left_out"] = list(result.left_out)
        if result.left_open:
            report["left_open"] = list(result.left_open)
        if result.out_of_time:
            report["reason"] = "the plan's share of the time was used up"
        if result.unreachable is not None:
            report["unreachable_net"] = result.unreachable
        if result.contested:
            points = [
                grid.site(state).point
                for states in result.contested.values()
                for state in states
            ]
            report["contested_nets"] = sorted(result.contested)
            report["contested_bounds_mm"] = [
                bound / 1e6
                for bound in (
                    min(point.x for point in points),
                    min(point.y for point in points),
                    max(point.x for point in points),
                    max(point.y for point in points),
                )
            ]
        return report
