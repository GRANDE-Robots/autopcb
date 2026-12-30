"""pair_paths.py: search the grid between the grid ends of two escapes and join the
result with them.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from contextlib import contextmanager

from pcb.grid.route import Route


class PairPaths:
    """What an off-grid search does with one pair of escapes.

    The search has a router, its endpoints and their layers, a candidate check, its
    remaining expansions and the accesses of its ends.
    """

    def _headings(self, first: tuple, last: tuple) -> tuple:
        """The headings that a grid path may start and end with after these escapes."""
        router = self.router
        allowed_turns = {0, 1, 7} if router.gentle_turns else {0, 1, 3, 5, 7}
        pad_turns = {0, 1, 2, 3, 5, 6, 7}
        initial = router.initial_directions
        final = router.final_directions
        # Inside same-net pad copper an escape may turn any way but back.
        if len(first) > 1:
            incoming = router._direction(first[-2], first[-1])
            turns = (
                pad_turns
                if router.pad_copper.holds(first[-1], self.start_layer)
                else allowed_turns
            )
            initial = frozenset(d for d in range(8) if (d - incoming) % 8 in turns)
        if len(last) > 1:
            outgoing = router._direction(last[0], last[1])
            turns = (
                pad_turns
                if router.pad_copper.holds(last[0], self.end_layer)
                else allowed_turns
            )
            final = frozenset(d for d in range(8) if (outgoing - d) % 8 in turns)
        return initial, final

    def _join(
        self, first: tuple, last: tuple, base: Route, settings: tuple
    ) -> Route | None:
        """Join a grid path with the escapes.

        Inputs:
            first, last: The escapes.
            base: The grid path between them.
            settings: The router's own initial directions, final directions and
                endpoint spacing, which the whole route keeps.
        """
        return self.router._join_off_grid(
            self.start,
            self.start_layer,
            self.end,
            self.end_layer,
            first,
            last,
            base,
            *settings,
        )

    def _goal_seeds(self) -> frozenset[tuple[int, int, int]]:
        """Grid states at the first grid vertex of every end escape.

        Outputs:
            The (x, y, layer index) states, on the end layer.
        """
        router = self.router
        layer = router.layers.index(self.end_layer)
        return frozenset(
            (*router._index(last[0]), layer) for _, last in self.ends.escapes
        )

    @contextmanager
    def _borrowed(self, initial, final, spacing, chain):
        """Set the router up for a grid path between two escapes, then restore it.

        Inputs:
            initial, final: Headings the path may start and end with.
            spacing: Whether the minimum segment length applies to its ends.
            chain: The staircase chain that reaches the path's start.
        Outputs:
            A context manager that gives the router's own initial directions, final
            directions and endpoint spacing.
        """
        router = self.router
        saved = (
            router.initial_directions,
            router.final_directions,
            router.enforce_endpoint_spacing,
            router._goal_seeds,
            router.initial_chain,
        )
        try:
            router.initial_directions, router.final_directions = initial, final
            router.enforce_endpoint_spacing = spacing
            # One reverse map per endpoint serves every access pair.
            router._goal_seeds = self._goal_seeds()
            router.initial_chain = chain
            yield saved[:3]
        finally:
            (
                router.initial_directions,
                router.final_directions,
                router.enforce_endpoint_spacing,
                router._goal_seeds,
                router.initial_chain,
            ) = saved

    def _grid_path(
        self, first: tuple, last: tuple, settings: tuple, budget: int
    ) -> tuple[Route, Route | None]:
        """Search the grid between the grid ends of two escapes.

        Inputs:
            first, last: The escapes.
            settings: As for ``_borrowed``.
            budget: Most states to expand.
        Outputs:
            (the grid path, the joined route that the caller's candidate check
            accepted while searching, or None without a check).
        """
        accepted = []
        with self._borrowed(*settings) as own:

            def valid_join(candidate):
                """Join a grid route with the current escapes.

                Accepts the candidate only when the join is legal and passes candidate_check,
                and keeps the joined route.
                """
                result = self._join(first, last, candidate, own)
                if result is None or not self.candidate_check(result):
                    return False
                accepted.append(result)
                return True

            base = self.router._route(
                first[-1],
                self.start_layer,
                last[0],
                self.end_layer,
                _expansion_budget=budget,
                candidate_check=valid_join
                if self.candidate_check is not None
                else None,
            )
        return base, accepted[-1] if accepted else None

    def _legal_grid_path(
        self, first: tuple, last: tuple, settings: tuple
    ) -> Route | None:
        """Search again, accepting only a grid path whose join with these escapes is
        legal.

        Inputs:
            first, last: The escapes.
            settings: As for ``_borrowed``.
        Outputs:
            The joined route, or None.
        """
        alternatives = []
        with self._borrowed(*settings) as own:

            def legal_join(candidate):
                """Join a grid route with the current escapes.

                Accepts the candidate whenever the join is legal and keeps the joined route.
                """
                joined_candidate = self._join(first, last, candidate, own)
                if joined_candidate is None:
                    return False
                alternatives.append(joined_candidate)
                return True

            alternative = self.router._route(
                first[-1],
                self.start_layer,
                last[0],
                self.end_layer,
                _expansion_budget=self.remaining,
                candidate_check=legal_join,
            )
        self.remaining -= alternative.expanded
        return alternatives[-1] if alternatives else None
