"""two_via.py: try pad escapes through two vias and a path on another layer.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import itertools
import math
from typing import Callable
from typing import TYPE_CHECKING
from core.compat import strict_zip
from pcb.grid.copper import Segment
from pcb.grid.copper import Via
from pcb.grid.headings import DIRECTIONS
from pcb.grid.points import Point
from pcb.grid.points import _point_near_segment
from pcb.grid.points import _segments_intersect
from pcb.grid.route import NoGridRoute
from pcb.grid.route import Route
from pcb.grid.route import SearchLimitReached
from pcb.grid.units import mm

if TYPE_CHECKING:
    from pcb.grid.router import GridRouter


class TwoViaRoutes:
    """A grid router's quick try through two vias."""

    def _two_via_escape_clear(
        self,
        first: tuple[Segment, ...],
        last: tuple[Segment, ...],
        first_via: Point,
        last_via: Point,
    ) -> bool:
        """Keep independent escape legs and their opposite vias separated."""
        width = self.profile.maximum_width if self.profile else self.width
        radius = math.ceil((self.via_size + width) / 2)
        if any(
            _point_near_segment(last_via, part.start, part.end, radius)
            for part in first
        ):
            return False
        if any(
            _point_near_segment(first_via, part.start, part.end, radius)
            for part in last
        ):
            return False
        return not any(
            _segments_intersect(a.start, a.end, b.start, b.end)
            for a in first
            for b in last
        )

    def _direct_two_via_route(
        self,
        start: Point,
        end: Point,
        layer: str,
        candidate_check: Callable[[Route], bool] | None,
    ) -> Route | None:
        """Try bounded pad escapes and a straight/chamfered inner-layer path."""
        if len(self.layers) < 2:
            return None
        return TwoViaSearch(self, start, end, layer, candidate_check).run()


class TwoViaSearch:
    """One try through two vias: an escape from each pad, then a path on another
    layer between them.

    An escape is (via cell, whether the via is reused, path on the pads' layer).
    """

    def __init__(
        self,
        router: GridRouter,
        start: Point,
        end: Point,
        layer: str,
        candidate_check: Callable[[Route], bool] | None,
    ):
        """Name the pads and keep the router's endpoint directions.

        Inputs:
            router: Router whose endpoint directions the search changes and restores.
            start, end: The pads, both on layer.
            candidate_check: Optional test that accepts or rejects a complete route.
        """
        self.router = router
        self.start, self.end, self.layer = start, end, layer
        self.candidate_check = candidate_check
        self.original = router.initial_directions, router.final_directions

    def run(self) -> Route | None:
        """Join two escapes over a straight middle path, else over a detoured one.

        Outputs:
            The first accepted route, or None.
        """
        router = self.router
        try:
            escapes = self._escapes()
            if escapes is None:
                return None
            router.initial_directions = router.final_directions = None
            result, detours = self._straight_middle(escapes)
            if result is not None:
                return result
            return self._detoured_middle(detours)
        finally:
            router.initial_directions, router.final_directions = self.original

    def _via_cells(self, endpoint: Point) -> list[tuple[tuple[int, int], bool]]:
        """Usable via cells near an endpoint.

        Outputs:
            Up to 96 ((x, y), reusable) pairs: reusable existing vias first, then the
            nearest cells.
        """
        router = self.router
        nearby = self._sampled_cells(endpoint)
        margin = math.ceil(router.via_size / 2) + router.clearance
        result = []
        for x, y in nearby:
            if not (0 <= x < router.nx and 0 <= y < router.ny) or not router._inside(
                x, y, margin
            ):
                continue
            at = router._point(x, y)
            if at in (self.start, self.end) or (x, y) in router.blocked[self.layer]:
                continue
            reuse = self.layer in router.existing_vias.get((x, y), set())
            if not reuse and (
                not router.allow_new_vias or (x, y) in router.via_blocked
            ):
                continue
            result.append(((x, y), reuse))
        return sorted(
            result,
            key=lambda item: (
                not item[1],
                (router._point(*item[0]).x - endpoint.x) ** 2
                + (router._point(*item[0]).y - endpoint.y) ** 2,
                item[0],
            ),
        )[:96]

    def _sampled_cells(self, endpoint: Point) -> set[tuple[int, int]]:
        """Cells around an endpoint at which a via may be tried."""
        router = self.router
        cx = (endpoint.x - router.lower.x) // router.step
        cy = (endpoint.y - router.lower.y) // router.step
        cells = set()
        # Sample the whole local area, not only compass rays: neighboring
        # pads can make an off-axis escape the only usable via site. Limit
        # the lattice to about 61 cells per axis on very fine grids.
        radius = max(1, math.ceil(mm(3) / router.step))
        stride = max(1, math.ceil(radius / 30))
        for index, x in enumerate(
            range(max(0, cx - radius), min(router.nx, cx + radius + 1), stride)
        ):
            if index % 8 == 0:
                router.check_budget()
            for y in range(
                max(0, cy - radius), min(router.ny, cy + radius + 1), stride
            ):
                cells.add((x, y))
        for distance_mm in (0.5, 0.8, 1.0, 1.2, 1.5, 2.0, 2.5, 3.0):
            radius = max(1, round(mm(distance_mm) / router.step))
            for dx, dy in DIRECTIONS:
                for ox in (0, 1):
                    for oy in (0, 1):
                        cells.add((cx + radius * dx + ox, cy + radius * dy + oy))
        cells.update(
            cell
            for cell in router.existing_vias
            if max(
                abs(router._point(*cell).x - endpoint.x),
                abs(router._point(*cell).y - endpoint.y),
            )
            <= mm(3)
        )
        return cells

    def _escapes(self) -> list[list[tuple]] | None:
        """Up to eight escapes of each pad, or None when a pad has none."""
        router = self.router
        escapes = []
        for endpoint, departing in ((self.start, True), (self.end, False)):
            found = []
            router.initial_directions = self.original[0] if departing else None
            router.final_directions = None if departing else self.original[1]
            for cell, reuse in self._via_cells(endpoint):
                router.check_budget()
                at = router._point(*cell)
                path = (
                    router._direct_warm_route(endpoint, at, self.layer, None)
                    if departing
                    else router._direct_warm_route(at, endpoint, self.layer, None)
                )
                if path is not None:
                    found.append((cell, reuse, path))
                    if len(found) == 8:
                        break
            if not found:
                return None
            escapes.append(found)
        return escapes

    def _joined(self, first: tuple, last: tuple, transit: str, middle: Route) -> Route:
        """Join two pad escapes and the path between their vias.

        Outputs:
            One route with both vias, the middle path running on the transit layer.
        """
        router = self.router
        first_cell, first_reuse, first_path = first
        last_cell, last_reuse, last_path = last
        a, b = router._point(*first_cell), router._point(*last_cell)
        vias = (Via(a, self.layer, transit), Via(b, transit, self.layer))
        new = tuple(
            v for v, reuse in strict_zip(vias, (first_reuse, last_reuse)) if not reuse
        )
        reused = tuple(
            v for v, reuse in strict_zip(vias, (first_reuse, last_reuse)) if reuse
        )
        return Route(
            (*first_path.segments, *middle.segments, *last_path.segments),
            new,
            reused,
            first_path.length_mm + middle.length_mm + last_path.length_mm,
            first_path.bends + middle.bends + last_path.bends,
            first_path.cost
            + middle.cost
            + last_path.cost
            + len(new) * router.weights.via,
            middle.expanded,
            search_truncated=True,
        )

    def _accepted(self, result: Route) -> bool:
        """Whether a joined route is acceptable.

        It must pass the staircase rule and the caller's candidate check, which runs
        with the caller's endpoint directions restored.
        """
        router = self.router
        if router.forbid_staircase and router._staircase_off_pads(result.segments):
            return False
        router.initial_directions, router.final_directions = self.original
        try:
            return self.candidate_check is None or self.candidate_check(result)
        finally:
            router.initial_directions = router.final_directions = None

    def _straight_middle(self, escapes: list) -> tuple[Route | None, dict]:
        """Try a direct middle path between each pair of escapes.

        Outputs:
            (the first accepted route or None, up to three pairs per transit layer
            without a direct path).
        """
        router = self.router
        detours = {}
        for first, last in itertools.product(*escapes):
            first_cell, first_reuse, first_path = first
            last_cell, last_reuse, last_path = last
            a, b = router._point(*first_cell), router._point(*last_cell)
            # Avoid overlapping newly drilled vias, even for the same net.
            if math.hypot(a.x - b.x, a.y - b.y) < router.via_size + router.clearance:
                continue
            if not router._two_via_escape_clear(
                first_path.segments, last_path.segments, a, b
            ):
                continue
            for transit in router.layers:
                if (
                    transit == self.layer
                    or first_cell in router.blocked[transit]
                    or last_cell in router.blocked[transit]
                ):
                    continue
                if (
                    first_reuse
                    and transit not in router.existing_vias[first_cell]
                    or last_reuse
                    and transit not in router.existing_vias[last_cell]
                ):
                    continue
                middle = router._direct_warm_route(a, b, transit, None)
                if middle is None:
                    pairs = detours.setdefault(transit, [])
                    if len(pairs) < 3:
                        pairs.append((first, last))
                    continue
                result = self._joined(first, last, transit, middle)
                if self._accepted(result):
                    return result, detours
        return None, detours

    def _detoured_middle(self, detours: dict) -> Route | None:
        """Search a few single-layer detours between escapes without a direct path.

        A legal pad escape does not imply a straight corridor between vias. This
        runs before the coarser multilayer search, with the same cell cap, and keeps
        at least three quarters of the expansion limit for that fallback.
        """
        router = self.router
        remaining = min(40_000, router.max_expansions // 4)
        expanded = 0
        # An integer subdivision must divide the original lattice exactly;
        # otherwise the off-grid retry would lose this expansion slice.
        step = router.step // 2 if router.step % 2 == 0 else router.step
        if ((router.upper.x - router.lower.x) // step + 1) * (
            (router.upper.y - router.lower.y) // step + 1
        ) > router.max_cells:
            step = router.step
        # Congestion changes search order, never a layer's routing cost.
        # Reserve a share for each remaining layer so early busy layers
        # cannot consume the whole warm-start budget.
        ordered_layers = sorted(detours, key=lambda name: len(router.blocked[name]))
        for layer_index, transit in enumerate(ordered_layers):
            if not remaining:
                break
            pairs = detours[transit]
            layer_remaining = max(1, remaining // (len(ordered_layers) - layer_index))
            router.check_budget()
            plane = self._plane(step, transit, min(10_000, layer_remaining))
            for pair_index, (first, last) in enumerate(pairs):
                if not remaining or not layer_remaining:
                    break
                allowance = (
                    layer_remaining
                    if pair_index + 1 == len(pairs)
                    else max(1, layer_remaining * 2 // 3)
                )
                a, b = router._point(*first[0]), router._point(*last[0])

                def compatible(middle):
                    """Accept a transit-layer path.

                    It is accepted only when the route joined with both escapes is accepted.
                    """
                    return self._accepted(self._joined(first, last, transit, middle))

                try:
                    middle = plane.route(
                        a,
                        transit,
                        b,
                        transit,
                        _expansion_budget=min(10_000, allowance),
                        candidate_check=compatible,
                    )
                except (NoGridRoute, SearchLimitReached) as error:
                    used = max(1, error.expanded)
                    remaining = max(0, remaining - used)
                    layer_remaining = max(0, layer_remaining - used)
                    expanded += error.expanded
                    continue
                result = self._joined(first, last, transit, middle)
                return Route(
                    result.segments,
                    result.vias,
                    result.reused_vias,
                    result.length_mm,
                    result.bends,
                    result.cost,
                    expanded + middle.expanded,
                    search_truncated=True,
                )
        return None

    def _plane(self, step: int, transit: str, max_expansions: int) -> GridRouter:
        """A router on one transit layer with the same rules and obstacles, which
        adds no vias."""
        from pcb.grid.router import GridRouter

        router = self.router
        return GridRouter(
            router.lower,
            router.upper,
            step,
            (transit,),
            router.net,
            router.width,
            router.clearance,
            router.via_size,
            router.via_drill,
            router._obstacles,
            router.weights,
            router.guide,
            max_expansions,
            router.max_cells,
            allow_new_vias=False,
            allowed_reused_vias=set(),
            layer_penalties=router.layer_penalties,
            forbid_staircase=router.forbid_staircase,
            min_segment_length=router.min_segment_length,
            gentle_turns=router.gentle_turns,
            enforce_endpoint_spacing=router.enforce_endpoint_spacing,
            heuristic_weight=router.heuristic_weight,
            check_budget=router.check_budget,
            profile=router.profile,
            first_feasible=True,
        )
