"""escapes.py: find the clear ways from an off-grid endpoint to the grid.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Set
from functools import partial
from typing import Iterator
from typing import TYPE_CHECKING
from pcb.grid.points import Point
from pcb.grid.route import NoGridRoute

if TYPE_CHECKING:
    from pcb.grid.router import GridRouter


class GridAccesses:
    """The clear escapes of one endpoint to the grid, each with the island it reaches.

    Another vertex on an island that the other endpoint has not reached cannot
    join the two, so such islands are passed over until it does.
    """

    def __init__(
        self, router: GridRouter, endpoint: Point, layer: str, *, reverse: bool
    ):
        """Start without escapes.

        Inputs:
            router: Router whose grid the escapes lead to.
            endpoint, layer: The endpoint to leave.
            reverse: Whether the escapes lead from the grid to the endpoint.
        """
        self._router, self._layer = router, router.layers.index(layer)
        self._vertex = 0 if reverse else -1
        self._idle: set[int] = set()
        self._scan = partial(
            router._endpoint_option_groups,
            endpoint,
            layer,
            reverse=reverse,
            idle=self._idle,
        )
        self._rings = self._scan()
        self.escapes: tuple[tuple[int, tuple[Point, ...]], ...] = ()

    def grow(self) -> tuple[tuple[int, tuple[Point, ...]], ...]:
        """Add the next ring of escapes and return it, empty when none is left."""
        router = self._router
        known = {escape for _, escape in self.escapes}
        for escapes in self._rings:
            ring = tuple(
                (
                    router.islands.of(
                        (*router._index(escape[self._vertex]), self._layer)
                    ),
                    escape,
                )
                for escape in escapes
                if escape not in known
            )
            if ring:
                self.escapes += ring
                return ring
        return ()

    def pass_over(self, other: GridAccesses) -> None:
        """Offer no vertices on islands that only this endpoint has reached.

        Those passed over on an island that the other one has reached since then are
        offered after all.
        """
        reached = {island for island, _ in other.escapes}
        if not self._idle.isdisjoint(reached):
            self._rings = self._scan()
        self._idle.clear()
        self._idle.update({island for island, _ in self.escapes} - reached)

    @staticmethod
    def joined(starts, ends) -> Iterator[tuple[tuple[Point, ...], tuple[Point, ...]]]:
        """Pairs of a start escape and an end escape that reach the same island."""
        reached: dict[int, list[tuple[Point, ...]]] = {}
        for island, last in ends:
            reached.setdefault(island, []).append(last)
        for island, first in starts:
            for last in reached.get(island, ()):
                yield first, last


class GridEscapes:
    """The stubs that join a grid router's endpoints to its grid."""

    @staticmethod
    def _stub_paths(start: Point, end: Point) -> list[tuple[Point, ...]]:
        """Octilinear paths from start to end.

        Outputs:
            The start point alone when both are equal, one segment when they are
            axis-parallel or diagonal, otherwise the two paths with one bend.
        """
        dx, dy = end.x - start.x, end.y - start.y
        if not dx and not dy:
            return [(start,)]
        if not dx or not dy or abs(dx) == abs(dy):
            return [(start, end)]
        sx, sy = (1 if dx > 0 else -1), (1 if dy > 0 else -1)
        if abs(dx) > abs(dy):
            first = Point(end.x - sx * abs(dy), start.y)
            second = Point(start.x + sx * abs(dy), end.y)
        else:
            first = Point(start.x, end.y - sy * abs(dx))
            second = Point(end.x, start.y + sy * abs(dx))
        return [(start, first, end), (start, second, end)]

    def _endpoint_option_groups(
        self,
        endpoint: Point,
        layer: str,
        *,
        reverse: bool,
        idle: Set[int] = frozenset(),
    ) -> Iterator[list[tuple[Point, ...]]]:
        """Yield increasingly distant, clear grid escapes only as needed.

        Inputs:
            endpoint, layer: The endpoint to leave.
            reverse: Whether the escapes lead from the grid to the endpoint.
            idle: Islands whose further vertices are passed over. The caller may
                change them between two groups.
        Outputs:
            The escapes of one ring of grid vertices at a time, the nearest first.
        """
        margin = self.clearance + math.ceil(self.width / 2)
        if not self._inside_point(endpoint, margin):
            raise NoGridRoute("An endpoint is outside the supplied routing bounds")
        if self._cannot_leave(endpoint, layer):
            return
        dx, dy = endpoint.x - self.lower.x, endpoint.y - self.lower.y
        x0, y0 = dx // self.step, dy // self.step
        x1 = x0 if dx % self.step == 0 else x0 + 1
        y1 = y0 if dy % self.step == 0 else y0 + 1
        # Expand through all grid cells if necessary. A narrow legal corridor
        # can reach its first grid vertex beyond any fixed physical cutoff.
        # Each ring is disjoint; construct only its perimeter instead of
        # repeatedly sorting every cell in the enclosing square.
        max_radius = max(x0, y0, self.nx - 1 - x1, self.ny - 1 - y1, 0)
        layer_index = self.layers.index(layer)
        legs = StubLegs(self, layer)
        for radius in range(max_radius + 1):
            if radius:
                self.check_budget()
            fitting = [
                (x, y)
                for x, y in self._ring(x0, y0, x1, y1, radius)
                if 0 <= x < self.nx
                and 0 <= y < self.ny
                and (x, y) not in self.blocked[layer]
                and self._inside(x, y, margin)
            ]
            candidates = sorted(
                (
                    (x, y)
                    for x, y in fitting
                    if not idle or self.islands.of((x, y, layer_index)) not in idle
                ),
                key=lambda cell: (
                    (self.lower.x + cell[0] * self.step - endpoint.x) ** 2
                    + (self.lower.y + cell[1] * self.step - endpoint.y) ** 2,
                    cell,
                ),
            )
            extendable = len(candidates) < len(fitting) or legs.may_reach_past(
                endpoint, radius * self.step
            )
            options, any_clear = self._ring_escapes(
                endpoint, candidates, legs, reverse=reverse
            )
            if options:
                yield options
            if not (extendable or any_clear):
                # The way to a farther vertex contains a way to this ring or a
                # first leg longer than this radius, and copper blocks them all.
                return

    def _cannot_leave(self, endpoint: Point, layer: str) -> bool:
        """Whether an off-grid endpoint has no possible escape to any grid vertex.

        Every off-grid stub contains its exact endpoint. If even the least
        restrictive saved-rule envelope intersects foreign copper there,
        scanning increasingly distant grid vertices cannot find an escape.
        On-grid endpoints are kept unchanged so zero-length access and an
        immediate layer transition remain available to the grid router.
        """
        dx, dy = endpoint.x - self.lower.x, endpoint.y - self.lower.y
        if (
            dx % self.step or dy % self.step
        ) and self._endpoint_inside_minimum_foreign_clearance(endpoint, layer):
            return True
        return bool(
            (dx % self.step or dy % self.step)
            and self._endpoint_cannot_begin_stub(endpoint, layer)
        )

    @staticmethod
    def _ring(x0: int, y0: int, x1: int, y1: int, radius: int) -> Iterator:
        """The cells of one ring around the cells next to an endpoint.

        Inputs:
            x0, y0, x1, y1: First and last column and row next to the endpoint.
            radius: Cells outward from them; 0 gives those cells themselves.
        """
        left, right = x0 - radius, x1 + radius
        bottom, top = y0 - radius, y1 + radius
        if radius == 0:
            return itertools.product(range(left, right + 1), range(bottom, top + 1))
        return itertools.chain(
            ((x, y) for x in range(left, right + 1) for y in (bottom, top)),
            ((x, y) for y in range(bottom + 1, top) for x in (left, right)),
        )

    def _ring_escapes(
        self, endpoint: Point, cells: list, legs: StubLegs, *, reverse: bool
    ) -> tuple[list[tuple[Point, ...]], bool]:
        """The clear escapes to the cells of a ring.

        Outputs:
            (the escapes with an allowed end heading, whether any stub was clear or
            blocked only at some width, so that a farther vertex may be reached).
        """
        options = []
        extendable = False
        for index, (x, y) in enumerate(cells):
            if index and index % 128 == 0:
                self.check_budget()
            for stub in self._stub_paths(endpoint, self._point(x, y)):
                obstructed = next(
                    (ends for ends in zip(stub, stub[1:]) if not legs.clear(*ends)),
                    None,
                )
                if obstructed:
                    extendable = extendable or not legs.blocked_for_good(*obstructed)
                    continue
                extendable = True
                oriented = tuple(reversed(stub)) if reverse else stub
                allowed = self.final_directions if reverse else self.initial_directions
                if len(oriented) > 1 and allowed is not None:
                    pair = oriented[-2:] if reverse else oriented[:2]
                    if self._direction(*pair) not in allowed:
                        continue
                options.append(oriented)
        return options, extendable


class StubLegs:
    """The legs of the stubs from one endpoint, and how far copper blocks them."""

    def __init__(self, router: GridRouter, layer: str):
        """Start without blocked legs.

        Inputs:
            router: Router whose rules and obstacles the legs keep to.
            layer: Layer of the endpoint.
        """
        self.router, self.layer = router, layer
        # The shortest span at which a leg of a start and heading is blocked at
        # any width.
        self.blocked: dict[tuple[Point, int], int] = {}

    def _leg(self, first: Point, last: Point) -> tuple[tuple[Point, int], int]:
        """Start and heading of a stub's leg, and the coordinates it spans."""
        span = max(abs(last.x - first.x), abs(last.y - first.y))
        return (first, self.router._direction(first, last)), span

    def blocked_for_good(self, first: Point, last: Point) -> bool:
        """Whether known copper blocks this leg and every longer one."""
        key, span = self._leg(first, last)
        return span >= self.blocked.get(key, math.inf)

    def clear(self, first: Point, last: Point) -> bool:
        """Whether a leg is clear, noting copper that blocks it at any width."""
        if self.blocked_for_good(first, last):
            return False
        if self.router.edge_clear(first, last, self.layer):
            return True
        if self.router._minimum_envelope_blocked(first, last, self.layer):
            key, span = self._leg(first, last)
            self.blocked[key] = span
        return False

    def may_reach_past(self, endpoint: Point, distance: int) -> bool:
        """Whether a first leg longer than a distance may still be clear."""
        return any(
            self.blocked.get((endpoint, heading), math.inf) > distance
            for heading in range(8)
        )
