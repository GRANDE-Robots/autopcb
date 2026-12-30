"""joins.py: join endpoint stubs to a grid path and refuse illegal joins.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import math

from pcb.grid.copper import Segment
from pcb.grid.points import _guide_distance
from pcb.grid.route import Route
from pcb.grid.units import NM_PER_MM


class OffGridJoins:
    """How a grid router joins the stubs of off-grid endpoints to a path."""

    def _join_off_grid(
        self,
        start,
        start_layer,
        end,
        end_layer,
        first,
        last,
        base,
        initial_directions,
        final_directions,
        enforce_endpoint_spacing,
    ) -> Route | None:
        """Join endpoint escapes to a grid path and reject illegal joins."""
        leading = [Segment(a, b, start_layer) for a, b in zip(first, first[1:])]
        trailing = [Segment(a, b, end_layer) for a, b in zip(last, last[1:])]
        segments = [*leading, *base.segments, *trailing]
        if not segments:
            return None
        directions = [self._direction(s.start, s.end) for s in segments]
        if (
            initial_directions is not None
            and segments[0].layer == start_layer
            and segments[0].start == start
            and directions[0] not in initial_directions
        ) or (
            final_directions is not None
            and segments[-1].layer == end_layer
            and segments[-1].end == end
            and directions[-1] not in final_directions
        ):
            return None
        # A via separates planar copper; its outgoing heading is not a bend.
        turns = [
            (
                segments[i].end,
                segments[i].layer,
                (directions[i + 1] - directions[i]) % 8,
            )
            for i in range(len(segments) - 1)
            if segments[i].layer == segments[i + 1].layer
        ]
        if any(self._illegal_turn(turn, at, layer) for at, layer, turn in turns):
            return None
        bends = sum(bool(turn) for _, _, turn in turns)
        stub_segments = [*leading, *trailing]
        stub_length = sum(
            math.hypot(s.end.x - s.start.x, s.end.y - s.start.y) / NM_PER_MM
            for s in stub_segments
        )
        cost = self._joined_cost(base, stub_segments, stub_length, bends)
        via_points = {via.at for via in (*base.vias, *base.reused_vias)}
        merged = self._merged(segments, via_points)
        if self.forbid_staircase and self._staircase_off_pads(merged):
            return None
        if self._too_short(merged, via_points, enforce_endpoint_spacing):
            return None
        return Route(
            tuple(merged),
            base.vias,
            base.reused_vias,
            base.length_mm + stub_length,
            bends,
            cost,
            base.expanded,
        )

    def _joined_cost(
        self, base: Route, stubs: list[Segment], stub_length: float, bends: int
    ) -> float:
        """The cost of a grid path with stubs of a given length and total bends."""
        diagonal_length = sum(
            math.hypot(s.end.x - s.start.x, s.end.y - s.start.y) / NM_PER_MM
            for s in stubs
            if s.end.x != s.start.x and s.end.y != s.start.y
        )
        symmetry_cost = sum(
            math.hypot(s.end.x - s.start.x, s.end.y - s.start.y)
            / NM_PER_MM
            * _guide_distance(s.end, self.guide)
            for s in stubs
        )
        return (
            base.cost
            + self.weights.length * stub_length
            + sum(
                self.layer_penalties.get(s.layer, 0)
                * math.hypot(s.end.x - s.start.x, s.end.y - s.start.y)
                / NM_PER_MM
                for s in stubs
            )
            + self.weights.bend * (bends - base.bends)
            + self.weights.diagonal * diagonal_length
            + self.weights.symmetry * symmetry_cost
        )

    def _merged(self, segments: list[Segment], via_points: set) -> list[Segment]:
        """Merge pieces that go on in the same heading without a via between."""
        merged: list[Segment] = []
        for segment in segments:
            if (
                merged
                and merged[-1].layer == segment.layer
                and merged[-1].end == segment.start
                and segment.start not in via_points
                and self._direction(merged[-1].start, merged[-1].end)
                == self._direction(segment.start, segment.end)
            ):
                merged[-1] = Segment(merged[-1].start, segment.end, segment.layer)
            else:
                merged.append(segment)
        return merged

    def _too_short(
        self, segments: list[Segment], via_points: set, enforce_endpoint_spacing: bool
    ) -> bool:
        """Whether a segment off the pads is shorter than the minimum length.

        The first and last count only with ``enforce_endpoint_spacing``; an inner one
        that ends at a via does not count.
        """
        if enforce_endpoint_spacing and any(
            math.hypot(s.end.x - s.start.x, s.end.y - s.start.y)
            < self.min_segment_length
            and not self.pad_copper.covers(s)
            for s in (segments[0], segments[-1])
        ):
            return True
        return any(
            segment.start not in via_points
            and segment.end not in via_points
            and math.hypot(
                segment.end.x - segment.start.x, segment.end.y - segment.start.y
            )
            < self.min_segment_length
            and not self.pad_copper.covers(segment)
            for segment in segments[1:-1]
        )
