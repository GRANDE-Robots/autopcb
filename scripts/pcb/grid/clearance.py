"""clearance.py: check the copper of a track against the obstacles near it.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import math
from pcb.grid.copper import Segment
from pcb.grid.headings import DIRECTIONS
from pcb.grid.obstacle import Obstacle
from pcb.grid.points import Point
from pcb.grid.points import _point_near_segment
from pcb.grid.points import _segments_intersect


class EdgeClearance:
    """The exact geometric checks of a grid router's edges and endpoints."""

    def edge_clear(self, first: Point, last: Point, layer: str) -> bool:
        """Check complete swept copper, including off-grid access and necks."""
        if first == last:
            return True
        key = (
            (first, last, layer)
            if (first.x, first.y) < (last.x, last.y)
            else (last, first, layer)
        )
        if key in self._edge_cache:
            self._edge_cache.move_to_end(key)
            return self._edge_cache[key]
        profile = self.profile
        segment = Segment(first, last, layer)
        pieces = profile.pieces(segment) if profile else ((segment, self.width),)
        clear = True
        for piece, width in pieces:
            allowance = profile.maximum_clearance if profile else self.clearance
            nearby = {
                id(obstacle): obstacle
                for cell in self._spatial_cells(
                    piece.start, piece.end, math.ceil(width / 2) + allowance
                )
                for obstacle in self._spatial[layer].get(cell, ())
            }
            edge_margin = math.ceil(width / 2) + (
                profile.minimum_clearance if profile else self.clearance
            )
            if not self._inside_point(
                piece.start, edge_margin
            ) or not self._inside_point(piece.end, edge_margin):
                clear = False
                break

            def clearance(obstacle):
                """Clearance required between the piece and an obstacle.

                Outputs:
                    Nanometres: the router's clearance, or the one the profile gives.
                """
                if profile is None:
                    return obstacle.clearance(self.clearance)
                return profile.clearance_at(piece, obstacle, width=width)

            if any(
                self._intersects_box(
                    piece.start,
                    piece.end,
                    obstacle,
                    math.ceil(width / 2) + obstacle.gap(clearance(obstacle)),
                )
                for obstacle in nearby.values()
            ):
                clear = False
                break
        self._edge_cache[key] = clear
        if len(self._edge_cache) > self._edge_cache_limit:
            self._edge_cache.popitem(last=False)
        return clear

    @staticmethod
    def _intersects_box(a: Point, b: Point, obstacle: Obstacle, margin: int) -> bool:
        """Check a route segment against an inflated copper shape or box."""
        if obstacle.lines:
            radius = obstacle.copper_radius + margin + 1
            return obstacle.encloses(a) or any(
                _segments_intersect(a, b, c, d)
                or _point_near_segment(a, c, d, radius)
                or _point_near_segment(b, c, d, radius)
                or _point_near_segment(c, a, b, radius)
                or _point_near_segment(d, a, b, radius)
                for c, d in obstacle.lines
            )
        corner = obstacle.corner_radius
        radius = margin + corner + 1
        x0, y0 = obstacle.lower.x + corner, obstacle.lower.y + corner
        x1, y1 = obstacle.upper.x - corner, obstacle.upper.y - corner

        def intersects_rectangle(left, top, right, bottom):
            """Whether the segment touches the axis-aligned rectangle."""
            if (
                max(a.x, b.x) < left
                or min(a.x, b.x) > right
                or max(a.y, b.y) < top
                or min(a.y, b.y) > bottom
            ):
                return False
            if any(left <= p.x <= right and top <= p.y <= bottom for p in (a, b)):
                return True
            corners = (
                Point(left, top),
                Point(right, top),
                Point(right, bottom),
                Point(left, bottom),
            )
            return any(
                _segments_intersect(a, b, first, last)
                for first, last in zip(corners, (*corners[1:], corners[0]))
            )

        if intersects_rectangle(
            x0 - radius, y0, x1 + radius, y1
        ) or intersects_rectangle(x0, y0 - radius, x1, y1 + radius):
            return True
        return any(
            _point_near_segment(corner, a, b, radius)
            for corner in (Point(x0, y0), Point(x0, y1), Point(x1, y0), Point(x1, y1))
        )

    def _endpoint_inside_minimum_foreign_clearance(
        self, endpoint: Point, layer: str
    ) -> bool:
        """Prove an off-grid escape is blocked even at the smallest rule widths."""
        return self._minimum_envelope_blocked(endpoint, endpoint, layer)

    def _minimum_envelope_blocked(self, first: Point, last: Point, layer: str) -> bool:
        """Test a necessary, rule-independent minimum swept-copper envelope."""
        minimum_width = (
            self.profile.minimum_width_for(layer) if self.profile else self.width
        )
        minimum_clearance = (
            self.profile.minimum_clearance if self.profile else self.clearance
        )
        radius = math.ceil(minimum_width / 2)
        if not self._inside_point(
            first, radius + minimum_clearance
        ) or not self._inside_point(last, radius + minimum_clearance):
            return True
        maximum_clearance = (
            self.profile.maximum_clearance if self.profile else self.clearance
        )
        reach = radius + maximum_clearance
        seen = set()
        for cell in self._spatial_cells(first, last, reach):
            for obstacle in self._spatial[layer].get(cell, ()):
                identity = id(obstacle)
                if identity in seen:
                    continue
                seen.add(identity)
                clearance = (
                    self.profile.minimum_clearance_for(layer, obstacle)
                    if self.profile
                    else obstacle.clearance(self.clearance)
                )
                margin = radius + obstacle.gap(clearance)
                if self._intersects_box(first, last, obstacle, margin):
                    return True
        return False

    def _minimum_stub_leg(self, endpoint: Point) -> int:
        """Lower bound on the first leg of every nonempty octilinear grid stub."""
        x = (endpoint.x - self.lower.x) % self.step
        y = (endpoint.y - self.lower.y) % self.step
        residues = (x, y, (x + y) % self.step, (x - y) % self.step)
        return min(
            value
            for remainder in residues
            for value in (
                remainder or self.step,
                self.step - remainder if remainder else self.step,
            )
        )

    def _endpoint_cannot_begin_stub(self, endpoint: Point, layer: str) -> bool:
        # Longer physical tracks can activate a more permissive local rule.
        # Only minimum envelopes are monotone under every such extension.
        """Whether the endpoint has no possible grid escape.

        True when every shortest grid stub from the endpoint is blocked even at the
        minimum swept-copper envelope.
        """
        length = self._minimum_stub_leg(endpoint)
        return all(
            self._minimum_envelope_blocked(
                endpoint,
                Point(endpoint.x + dx * length, endpoint.y + dy * length),
                layer,
            )
            for dx, dy in DIRECTIONS
        )
