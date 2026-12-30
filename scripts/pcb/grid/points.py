"""points.py: board positions in nanometres and the distances and tests between them.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Iterable
from pcb.grid.units import NM_PER_MM
from pcb.grid.units import mm
from pcb.grid.units import to_mm


class OctilinearLowerBound:
    """Lower bound on the cost of moving across the grid in octilinear directions."""

    def __call__(
        self, dx: int, dy: int, step: float, axial_weight: float, diagonal_weight: float
    ) -> float:
        """Cheapest unobstructed displacement, ignoring bends and layer changes."""
        short, long = sorted((dx, dy))
        diagonal_cost = math.sqrt(2) * (axial_weight + diagonal_weight)
        return step * (
            (long - short) * axial_weight + short * min(2 * axial_weight, diagonal_cost)
        )


_octilinear_lower_bound = OctilinearLowerBound()


@dataclass(frozen=True)
class Point:
    """A board position.

    Inputs:
        x: Horizontal coordinate in nanometres.
        y: Vertical coordinate in nanometres.
    """

    x: int
    y: int

    @classmethod
    def from_mm(cls, value: object) -> Point:
        """Build a point from millimetre coordinates.

        Inputs:
            value: A two-element list or tuple [x, y] in millimetres.
        Outputs:
            The point in nanometres. Raises ValueError when value is not a two-element
            list or tuple or an element is not an exact millimetre number.
        """
        if not isinstance(value, (list, tuple)) or len(value) != 2:
            raise ValueError(
                "A point must be a two-element [x, y] array in millimetres"
            )
        return cls(mm(value[0]), mm(value[1]))

    def as_mm(self) -> list[float]:
        """The point as a list [x, y] in millimetres."""
        return [to_mm(self.x), to_mm(self.y)]


class ConvexHull:
    """Finds the corners of the convex hull of points."""

    def __call__(self, points: Iterable[tuple[int, int]]) -> list[tuple[int, int]]:
        """Return the corners in order around the hull, or the sorted points when there
        are fewer than three."""
        points = sorted(set(points))
        if len(points) < 3:
            return points

        def cross(a, b, c):
            """Return twice the signed area of triangle a, b, c; positive for a left
            turn."""
            return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

        lower, upper = [], []
        for point in points:
            while len(lower) >= 2 and cross(lower[-2], lower[-1], point) <= 0:
                lower.pop()
            lower.append(point)
        for point in reversed(points):
            while len(upper) >= 2 and cross(upper[-2], upper[-1], point) <= 0:
                upper.pop()
            upper.append(point)
        return lower[:-1] + upper[:-1]


convex_hull = ConvexHull()


class PointNearSegment:
    """Tests whether a point lies within a distance of a segment."""

    def __call__(self, point: Point, first: Point, last: Point, radius: int) -> bool:
        """Compare squared distances exactly, including both round end caps."""
        dx, dy = last.x - first.x, last.y - first.y
        px, py = point.x - first.x, point.y - first.y
        length_sq = dx * dx + dy * dy
        projection = px * dx + py * dy
        if not length_sq or projection <= 0:
            return px * px + py * py <= radius * radius
        if projection >= length_sq:
            qx, qy = point.x - last.x, point.y - last.y
            return qx * qx + qy * qy <= radius * radius
        cross = px * dy - py * dx
        return cross * cross <= radius * radius * length_sq


_point_near_segment = PointNearSegment()


class SegmentsIntersect:
    """Tests whether two segments touch or cross."""

    def __call__(self, a: Point, b: Point, c: Point, d: Point) -> bool:
        """Test two segments for a shared point, including shared endpoints and collinear overlap.

        Inputs:
            a, b: Endpoints of the first segment.
            c, d: Endpoints of the second segment.
        Outputs:
            True when the segments have at least one point in common.
        """

        def cross(p: Point, q: Point, r: Point) -> int:
            """Cross product of p to q with p to r.

            It is zero when the three points are collinear.
            """
            return (q.x - p.x) * (r.y - p.y) - (q.y - p.y) * (r.x - p.x)

        def on_segment(p: Point, q: Point, r: Point) -> bool:
            """Whether r lies inside the bounding box of p and q."""
            return min(p.x, q.x) <= r.x <= max(p.x, q.x) and min(
                p.y, q.y
            ) <= r.y <= max(p.y, q.y)

        ab_c, ab_d, cd_a, cd_b = (
            cross(a, b, c),
            cross(a, b, d),
            cross(c, d, a),
            cross(c, d, b),
        )
        if (ab_c > 0 > ab_d or ab_d > 0 > ab_c) and (
            cd_a > 0 > cd_b or cd_b > 0 > cd_a
        ):
            return True
        return any(
            (
                ab_c == 0 and on_segment(a, b, c),
                ab_d == 0 and on_segment(a, b, d),
                cd_a == 0 and on_segment(c, d, a),
                cd_b == 0 and on_segment(c, d, b),
            )
        )


_segments_intersect = SegmentsIntersect()


class MirrorPoints:
    """Reflects points across a horizontal or vertical line."""

    def __call__(
        self, points: Iterable[Point], axis: str, coordinate: int
    ) -> tuple[Point, ...]:
        """Mirror points across a line.

        Inputs:
            points: Points to reflect.
            axis: "x" reflects x coordinates about x = coordinate, "y" reflects y
                coordinates about y = coordinate.
            coordinate: Position of the mirror line in nanometres.
        Outputs:
            The reflected points as a tuple. Raises ValueError for any other axis.
        """
        if axis == "x":
            return tuple(Point(2 * coordinate - p.x, p.y) for p in points)
        if axis == "y":
            return tuple(Point(p.x, 2 * coordinate - p.y) for p in points)
        raise ValueError("Mirror axis must be x or y")


mirror_points = MirrorPoints()


class GuideDistance:
    """Measures how far a point lies from a symmetry guide."""

    def __call__(self, point: Point, guide: tuple[Point, ...]) -> float:
        """Distance from a point to a symmetry guide.

        Inputs:
            point: Position to measure.
            guide: Points of the guide polyline; an empty guide has no distance.
        Outputs:
            Millimetres to the nearest guide segment, to the single guide point when
            the guide has one point, or 0.0 for an empty guide.
        """
        if not guide:
            return 0.0
        if len(guide) == 1:
            return math.hypot(point.x - guide[0].x, point.y - guide[0].y) / NM_PER_MM
        best = math.inf
        for first, last in zip(guide, guide[1:]):
            dx, dy = last.x - first.x, last.y - first.y
            length2 = dx * dx + dy * dy
            t = (
                0.0
                if not length2
                else max(
                    0.0,
                    min(
                        1.0,
                        ((point.x - first.x) * dx + (point.y - first.y) * dy) / length2,
                    ),
                )
            )
            best = min(
                best, math.hypot(point.x - first.x - t * dx, point.y - first.y - t * dy)
            )
        return best / NM_PER_MM


_guide_distance = GuideDistance()
