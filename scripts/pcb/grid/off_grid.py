"""off_grid.py: route between endpoints that are not both on the grid.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import itertools
import math
from dataclasses import replace
from typing import Callable
from typing import TYPE_CHECKING
from pcb.grid.copper import Segment
from pcb.grid.escapes import GridAccesses
from pcb.grid.pair_paths import PairPaths
from pcb.grid.points import Point
from pcb.grid.points import _guide_distance
from pcb.grid.points import _octilinear_lower_bound
from pcb.grid.route import NoGridRoute
from pcb.grid.route import Route
from pcb.grid.route import SearchBudgetExceeded
from pcb.grid.route import SearchLimitReached
from pcb.grid.units import NM_PER_MM

if TYPE_CHECKING:
    from pcb.grid.router import GridRouter


class OffGridRoutes:
    """A grid router's search between off-grid endpoints."""

    def _route_off_grid(
        self,
        start: Point,
        start_layer: str,
        end: Point,
        end_layer: str,
        *,
        candidate_check: Callable[[Route], bool] | None = None,
    ) -> Route:
        """Route between endpoints that are not both on the grid.

        Joins each endpoint to nearby grid vertices with octilinear stubs and searches
        between the stub ends, keeping the cheapest complete route.

        Inputs:
            start, start_layer, end, end_layer: Endpoints in nanometres and their layers.
            candidate_check: Optional test that accepts or rejects a complete route.
        Outputs:
            The cheapest route found. Raises NoGridRoute when no stub pair connects,
            SearchLimitReached when a limit leaves the answer unknown, and
            SearchBudgetExceeded when the shared budget ends before any route exists.
        """
        return OffGridSearch(
            self, start, start_layer, end, end_layer, candidate_check
        ).run()


class OffGridSearch(PairPaths):
    """One search between off-grid endpoints.

    Direct stubs come first, then grid paths between the grid ends of the escape
    pairs, in rings of growing distance. An escape pair is (the start's escape, the
    end's escape), each the points from the endpoint to a grid vertex.
    """

    def __init__(
        self,
        router: GridRouter,
        start: Point,
        start_layer: str,
        end: Point,
        end_layer: str,
        candidate_check: Callable[[Route], bool] | None,
    ):
        """Start with no route and the router's whole expansion limit.

        Inputs:
            router: Router whose grid and obstacles are searched. The search changes
                its endpoint settings and restores them.
            start, start_layer, end, end_layer: Endpoints in nanometres and their layers.
            candidate_check: Optional test that accepts or rejects a complete route.
        """
        self.router = router
        self.start, self.start_layer = start, start_layer
        self.end, self.end_layer = end, end_layer
        self.candidate_check = candidate_check
        self.best = None
        self.context_rejected = False
        self.unresolved = set()
        self.global_limit_hit = False
        self.access_truncated = False
        self.remaining = router.max_expansions
        self.grid_cache: dict[tuple, tuple[Route, Route | None] | None] = {}

    def run(self) -> Route:
        """Find the cheapest route, or the first one when the router prefers that.

        Outputs:
            The route. Raises as ``_route_off_grid`` does.
        """
        direct = self._direct_stubs()
        if direct is not None:
            return direct
        router = self.router
        self.starts = GridAccesses(router, self.start, self.start_layer, reverse=False)
        self.ends = GridAccesses(router, self.end, self.end_layer, reverse=True)
        try:
            pairs = list(GridAccesses.joined(self.starts.grow(), self.ends.grow()))
        except SearchBudgetExceeded:
            if self.best is None:
                raise
            return replace(self.best, search_truncated=True)
        if not self.starts.escapes or not self.ends.escapes:
            return self._without_escapes()
        found = self._search_pairs(pairs)
        return found if found is not None else self._outcome()

    def _direct_stubs(self) -> Route | None:
        """Join the endpoints on one layer without the grid, keeping the best such path.

        Outputs:
            A route to return at once: no search can do better, or the router prefers
            a quick answer. None when the grid must still be searched.
        """
        router = self.router
        start, end, layer = self.start, self.end, self.start_layer
        margin = router.clearance + math.ceil(router.width / 2)
        if not (
            layer == self.end_layer
            and router._inside_point(start, margin)
            and router._inside_point(end, margin)
        ):
            return None
        for path in router._stub_paths(start, end):
            result = self._stub_route(path)
            if result is None:
                continue
            if self.candidate_check is not None and not self.candidate_check(result):
                self.context_rejected = True
                continue
            if self.best is None or result.cost < self.best.cost:
                self.best = result
        if self.best is None:
            return None
        minimum_layer_penalty = min(
            router.layer_penalties.get(name, 0) for name in router.layers
        )
        lower_bound = _octilinear_lower_bound(
            abs(end.x - start.x),
            abs(end.y - start.y),
            1 / NM_PER_MM,
            router.weights.length + minimum_layer_penalty,
            router.weights.diagonal,
        )
        if self.best.cost <= lower_bound + 1e-9 or (
            not (router.weights.symmetry or router.weights.diagonal)
            and router.layer_penalties.get(layer, 0) <= minimum_layer_penalty
        ):
            # Costs of bends, vias and symmetry are nonnegative. If a
            # valid candidate reaches this relaxed bound, more search
            # cannot improve its objective.
            return self.best
        if router.first_feasible:
            # Board-wide connectivity takes precedence over path-cost
            # refinement. Mark the remaining alternatives as unsearched.
            return replace(self.best, search_truncated=True)
        return None

    def _stub_route(self, path: tuple[Point, ...]) -> Route | None:
        """The route of one stub path on the start layer, or None when a rule
        refuses it."""
        router = self.router
        layer = self.start_layer
        if any(not router.edge_clear(a, b, layer) for a, b in zip(path, path[1:])):
            return None
        segments = tuple(Segment(a, b, layer) for a, b in zip(path, path[1:]))
        if (
            router.initial_directions is not None
            and router._direction(segments[0].start, segments[0].end)
            not in router.initial_directions
        ) or (
            router.final_directions is not None
            and router._direction(segments[-1].start, segments[-1].end)
            not in router.final_directions
        ):
            return None
        if router.enforce_endpoint_spacing and any(
            math.hypot(s.end.x - s.start.x, s.end.y - s.start.y)
            < router.min_segment_length
            for s in (segments[0], segments[-1])
        ):
            return None
        length = sum(
            math.hypot(s.end.x - s.start.x, s.end.y - s.start.y) / NM_PER_MM
            for s in segments
        )
        diagonal = sum(
            math.hypot(s.end.x - s.start.x, s.end.y - s.start.y) / NM_PER_MM
            for s in segments
            if s.start.x != s.end.x and s.start.y != s.end.y
        )
        symmetry = sum(
            math.hypot(s.end.x - s.start.x, s.end.y - s.start.y)
            / NM_PER_MM
            * _guide_distance(s.end, router.guide)
            for s in segments
        )
        bends = max(0, len(segments) - 1)
        cost = (
            router.weights.length * length
            + router.layer_penalties.get(layer, 0) * length
            + router.weights.bend * bends
            + router.weights.diagonal * diagonal
            + router.weights.symmetry * symmetry
        )
        return Route(segments, (), (), length, bends, cost, 0)

    def _without_escapes(self) -> Route:
        """The outcome when an endpoint has no escape to the grid."""
        if self.best is not None:
            return self.best
        if self.context_rejected:
            raise SearchLimitReached("Context-rejected paths leave the route unknown")
        raise NoGridRoute(
            "No safe nearby grid connection exists in the supplied obstacle model"
        )

    def _outcome(self) -> Route:
        """The best route after all pairs were tried, or why there is none."""
        expanded = self.router.max_expansions - self.remaining
        if self.best is None:
            if (
                self.unresolved
                or self.global_limit_hit
                or self.access_truncated
                or self.context_rejected
            ):
                raise SearchLimitReached(
                    "Endpoint-grid searches reached their limit; the route remains unknown",
                    expanded=expanded,
                )
            raise NoGridRoute(
                "No route found among nearby endpoint-grid connections",
                expanded=expanded,
            )
        return replace(
            self.best,
            search_truncated=bool(self.unresolved)
            or self.global_limit_hit
            or self.access_truncated,
            expanded=expanded,
        )

    def _best_so_far(self) -> Route:
        """The best route, marked as found by a search that ended early."""
        return replace(
            self.best,
            search_truncated=True,
            expanded=self.router.max_expansions - self.remaining,
        )

    def _shares(self, pairs: list) -> int:
        """The number of first trials that share the expansion limit.

        In warm-start mode a large endpoint cross-product previously gave
        every nearby access so few expansions that the wall-clock deadline
        often expired before any useful search. Limit the number of shares
        for the first trials; the hard global expansion/time limits remain.
        """
        return min(len(pairs), 4) if self.router.first_feasible else len(pairs)

    def _search_pairs(self, pairs: list) -> Route | None:
        """Search a grid path for each escape pair, adding farther escapes while no
        route is found.

        Outputs:
            A route to return at once, or None when the pairs are used up.
        """
        router = self.router
        work = [(first, last, False) for first, last in pairs]
        work.append((None, None, False))
        pilot = (
            router.max_expansions
            if len(pairs) == 1
            else max(1, router.max_expansions // (4 * max(1, self._shares(pairs))))
        )
        for first, last, retry in work:
            if first is None:
                if self.best is not None or self.remaining <= 0:
                    break
                farther = self._farther_pairs()
                if farther is None:
                    break
                pilot = max(
                    1,
                    router.max_expansions // (4 * max(1, self._shares(farther))),
                )
                work.extend((a, b, False) for a, b in farther)
                work.append((None, None, False))
                continue
            try:
                router.check_budget()
            except SearchBudgetExceeded:
                if self.best is None:
                    raise
                return self._best_so_far()
            found = self._try_pair(first, last, retry, pilot, work)
            if found is not None:
                return found
            if self.global_limit_hit:
                break
        return None

    def _farther_pairs(self) -> list | None:
        """The pairs that the next ring of escapes adds, or None when no escape is
        left."""
        starts, ends = self.starts, self.ends
        starts.pass_over(ends)
        ends.pass_over(starts)
        known_starts, known_ends = starts.escapes, ends.escapes
        more_starts, more_ends = starts.grow(), ends.grow()
        if not more_starts and not more_ends:
            return None
        alternatives = (
            GridAccesses.joined(more_starts, known_ends),
            GridAccesses.joined(known_starts, more_ends),
            GridAccesses.joined(more_starts, more_ends),
        )
        # Interleave the three expansion types and cap each ring to
        # avoid materializing an unbounded endpoint cross-product.
        candidates = (
            pair
            for group in itertools.zip_longest(*alternatives)
            for pair in group
            if pair is not None
        )
        pair_limit = min(2048, self.router.max_expansions)
        pairs = list(itertools.islice(candidates, pair_limit + 1))
        if len(pairs) > pair_limit:
            self.access_truncated = True
            pairs.pop()
        return pairs

    def _try_pair(
        self, first: tuple, last: tuple, retry: bool, pilot: int, work: list
    ) -> Route | None:
        """Search the grid between one escape pair and keep the route it gives.

        Inputs:
            first, last: The escapes.
            retry: Whether the pair's first trial reached its share of the limit.
            pilot: That share, in expanded states.
            work: The pairs still to try; a pair that reached its share is tried once
                more after them.
        Outputs:
            A route to return at once, else None.
        """
        router = self.router
        grid_start, grid_end = first[-1], last[0]
        initial, final = self._headings(first, last)
        chain = router._chain_after(first, self.start_layer)
        if chain is None:
            self.context_rejected = True
            return None
        spacing = router.enforce_endpoint_spacing and len(first) == len(last) == 1
        key = grid_start, grid_end, initial, final, spacing, chain
        if self.candidate_check is not None:
            # The same grid route may join one escape legally and another
            # illegally; context-sensitive results cannot share that cache.
            key = (*key, tuple(first), tuple(last))
        same_cell = grid_start == grid_end and self.start_layer == self.end_layer
        if key not in self.grid_cache:
            if self.remaining <= 0:
                self.global_limit_hit = True
                return None
            joined = None
            try:
                if same_cell:
                    base = Route((), (), (), 0.0, 0, 0.0, 0)
                else:
                    base, joined = self._grid_path(
                        first,
                        last,
                        (initial, final, spacing, chain),
                        self.remaining if retry else min(self.remaining, pilot),
                    )
            except SearchLimitReached as exc:
                self.unresolved.add(key)
                self.remaining = max(0, self.remaining - exc.expanded)
                if not retry and self.remaining:
                    work.insert(len(work) - 1, (first, last, True))
                if self.remaining <= 0:
                    self.global_limit_hit = True
                return None
            except SearchBudgetExceeded:
                if self.best is None:
                    raise
                return self._best_so_far()
            except NoGridRoute as exc:
                self.remaining -= exc.expanded
                self.unresolved.discard(key)
                self.grid_cache[key] = None
                return None
            self.remaining -= base.expanded
            self.unresolved.discard(key)
            self.grid_cache[key] = (base, joined)
        else:
            cached = self.grid_cache[key]
            if cached is None:
                return None
            base, joined = cached
        result = joined or self._join(
            first,
            last,
            base,
            (
                router.initial_directions,
                router.final_directions,
                router.enforce_endpoint_spacing,
            ),
        )
        if result is None and self.candidate_check is None and not same_cell:
            # The cached cheapest grid path may form an illegal staircase
            # with these particular endpoint escapes. Retry the same access
            # with the completed join checked while exploring grid goals.
            if self.remaining <= 0:
                self.global_limit_hit = True
                return None
            try:
                result = self._legal_grid_path(
                    first, last, (initial, final, spacing, chain)
                )
            except SearchLimitReached as exc:
                self.remaining = max(0, self.remaining - exc.expanded)
                self.unresolved.add((*key, tuple(first), tuple(last)))
                if self.remaining <= 0:
                    self.global_limit_hit = True
                return None
            except NoGridRoute as exc:
                self.remaining = max(0, self.remaining - exc.expanded)
                return None
            except SearchBudgetExceeded:
                if self.best is None:
                    raise
                return self._best_so_far()
        return self._keep(result, joined)

    def _keep(self, result: Route | None, joined: Route | None) -> Route | None:
        """Keep a joined route when it is the best so far.

        Inputs:
            result: The route of one pair, or None.
            joined: The route that the grid search already checked, or None.
        Outputs:
            The route to return at once when the router prefers a quick answer.
        """
        if result is None:
            return None
        if (
            joined is None
            and self.candidate_check is not None
            and not self.candidate_check(result)
        ):
            self.context_rejected = True
            return None
        if self.best is None or result.cost < self.best.cost:
            self.best = result
        if self.router.first_feasible:
            return self._best_so_far()
        return None
