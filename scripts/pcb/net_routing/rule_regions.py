"""rule_regions.py: the courtyards and named areas that KiCad's custom rules ask about.

A rule can hold only near a part, or only inside an area that the designer drew. This file
tells which of them a track or an obstacle meets.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from functools import cached_property
from typing import ClassVar

from pcb.net_routing.rule_conditions import Selector
from pcb.grid.copper import COPPER_LAYERS, Segment
from pcb.grid.obstacle import Obstacle
from pcb.grid.points import Point, _point_near_segment, _segments_intersect
from pcb.grid.units import mm


class Region:
    """A polygon on the board; the classes below say what it belongs to.

    ``polygon`` holds its corners in nm. ``solid`` is False when the polygon covers more
    than the region does, for one with holes: copper in it may then lie outside the
    region. ``SHRINK`` is how much of the region's edge KiCad leaves out, in nm.
    """

    SHRINK: ClassVar = 0

    @cached_property
    def bounds(self) -> tuple[int, int, int, int]:
        """The box around the polygon as (x0, y0, x1, y1) in nm."""
        xs, ys = [p.x for p in self.polygon], [p.y for p in self.polygon]
        return min(xs), min(ys), max(xs), max(ys)

    @cached_property
    def sides(self) -> tuple[tuple[Point, Point], ...]:
        """The sides of the polygon."""
        return tuple(zip(self.polygon, (*self.polygon[1:], self.polygon[0])))

    def contains(self, point: Point) -> bool:
        """Whether a point, in nm, lies inside the polygon or on its edge."""
        x0, y0, x1, y1 = self.bounds
        if not x0 <= point.x <= x1 or not y0 <= point.y <= y1:
            return False
        inside = False
        for a, b in self.sides:
            cross = (b.x - a.x) * (point.y - a.y) - (b.y - a.y) * (point.x - a.x)
            if (
                cross == 0
                and min(a.x, b.x) <= point.x <= max(a.x, b.x)
                and min(a.y, b.y) <= point.y <= max(a.y, b.y)
            ):
                return True
            if (a.y > point.y) != (b.y > point.y):
                if (cross > 0) == (b.y > a.y):
                    inside = not inside
        return inside

    def cuts(self, segment: Segment, radius: int) -> set[int]:
        """The places on a line where it comes nearer to the polygon than a distance, or
        goes farther away.

        Inputs:
            segment: the line, straight or at 45 degrees.
            radius: the distance in nm.
        Outputs:
            Positions between its ends, in nm along its longer axis, rounded away from
            the polygon.
        """
        if not self._near(segment, radius):
            return set()
        x, y = segment.start.x, segment.start.y
        dx, dy = segment.end.x - x, segment.end.y - y
        length = max(abs(dx), abs(dy))
        spans = sorted(
            (max(0, first), min(length, last))
            for first, last in (self._span(segment, *s, radius) for s in self.sides)
            if first < length and last > 0
        )
        result, reached = set(), 0
        for first, last in (*spans, (length, length)):
            if first - reached > 2:
                # Between two sides the line is inside the polygon or away from it.
                middle = (reached + first) / 2 / length
                at = Point(round(x + middle * dx), round(y + middle * dy))
                if not self.contains(at):
                    result |= {math.ceil(reached), math.floor(first)}
            reached = max(reached, last)
        return result - {0, length}

    @staticmethod
    def _span(
        segment: Segment, first: Point, last: Point, radius: int
    ) -> tuple[float, float]:
        """Where a line is within a distance of a side of the polygon.

        Inputs:
            segment: the line, which counts as endless.
            first, last: ends of the side.
            radius: the distance in nm.
        Outputs:
            The first and the last place in nm along the longer axis of the line, or
            infinity and minus infinity when it never comes so near.
        """
        x, y = segment.start.x, segment.start.y
        dx, dy = segment.end.x - x, segment.end.y - y
        length = max(abs(dx), abs(dy))
        ux, uy = dx / length, dy / length
        square = ux * ux + uy * uy
        (ax, ay), (bx, by) = ((end.x - x, end.y - y) for end in (first, last))
        found = []
        # Around the two ends of the side.
        for px, py in ((ax, ay), (bx, by)):
            middle, apart = (ux * px + uy * py) / square, ux * py - uy * px
            half = square * radius * radius - apart * apart
            if half >= 0:
                half = math.sqrt(half) / square
                found += middle - half, middle + half
        # Beside it: where the line is at the distance, and next to the side there.
        ex, ey = bx - ax, by - ay
        size = math.hypot(ex, ey)
        away = ux * ey - uy * ex
        for shift in (-radius, radius) if away else ():
            place = (ax * ey - ay * ex + shift * size) / away
            if 0 <= (place * ux - ax) * ex + (place * uy - ay) * ey <= size * size:
                found.append(place)
        return min(found, default=math.inf), max(found, default=-math.inf)

    def meets_track(self, segment: Segment, radius: int) -> bool:
        """Whether a straight track, ``radius`` nm to each side, meets the polygon."""
        a, b = segment.start, segment.end
        if not self._near(segment, radius):
            return False
        return (
            self.contains(a)
            or self.contains(b)
            or any(
                _segments_intersect(a, b, c, d)
                or _point_near_segment(a, c, d, radius)
                or _point_near_segment(b, c, d, radius)
                or _point_near_segment(c, a, b, radius)
                or _point_near_segment(d, a, b, radius)
                for c, d in self.sides
            )
        )

    def meets_box(self, lower: Point, upper: Point) -> bool:
        """Whether an upright box meets the polygon."""
        x0, y0, x1, y1 = self.bounds
        if lower.x > x1 or upper.x < x0 or lower.y > y1 or upper.y < y0:
            return False
        corner = self.polygon[0]
        if lower.x <= corner.x <= upper.x and lower.y <= corner.y <= upper.y:
            return True
        ring = (
            *(lower, Point(lower.x, upper.y)),
            *(upper, Point(upper.x, lower.y), lower),
        )
        return self.contains(lower) or any(
            _segments_intersect(a, b, c, d)
            for a, b in zip(ring, ring[1:])
            for c, d in self.sides
        )

    def _near(self, segment: Segment, radius: int) -> bool:
        """Whether a track's own box touches the box around the polygon."""
        x0, y0, x1, y1 = self.bounds
        a, b = segment.start, segment.end
        return (
            max(a.x, b.x) + radius >= x0
            and min(a.x, b.x) - radius <= x1
            and max(a.y, b.y) + radius >= y0
            and min(a.y, b.y) - radius <= y1
        )


@dataclass(frozen=True, eq=False)
class Courtyard(Region):
    """A footprint courtyard polygon on one side of the footprint.

    KiCad compares copper on every layer with the courtyards of both sides.

    Inputs:
        reference: reference designator of the footprint.
        layer: F.Cu for the courtyard of the footprint's own front, which faces down when
            the footprint is on the back of the board, and B.Cu for that of its back.
        polygon: outline points in nm.
        library_id: library identifier of the footprint.
        solid: as for ``Region``.
    """

    reference: str
    layer: str
    polygon: tuple[Point, ...]
    library_id: str = ""
    solid: bool = True

    layers: ClassVar = COPPER_LAYERS

    def answers(self, selector: Selector) -> bool:
        """Whether a condition that names the selector asks about this courtyard."""
        side = {"F.Cu": "front courtyard", "B.Cu": "back courtyard"}[self.layer]
        name = self.library_id if ":" in selector.name else self.reference
        return selector.kind in {"courtyard", side} and selector.names(name)


@dataclass(frozen=True, eq=False)
class Area(Region):
    """An outline of a copper zone or a rule area.

    Inputs:
        name: its name in KiCad.
        identifier: its UUID.
        layers: copper layers it is on.
        polygon: outline points in nm.
        solid: as for ``Region``.
    """

    name: str
    identifier: str
    layers: tuple[str, ...]
    polygon: tuple[Point, ...]
    solid: bool = True

    SHRINK: ClassVar = 500

    def answers(self, selector: Selector) -> bool:
        """Whether a condition that names the selector asks about this area."""
        return selector.kind in {"area", "enclosing area"} and (
            selector.name.lower() == self.identifier.lower()
            or selector.names(self.name)
        )


class RegionReader:
    """Reads the courtyards and areas of a board that the rules ask about."""

    def __call__(self, board, selectors: frozenset[Selector]) -> tuple[Region, ...]:
        """List the regions.

        Inputs:
            board: loaded board.
            selectors: what the conditions of its rules name.
        Outputs:
            One region for each outline that a selector asks about.
        """
        if not selectors:
            return ()
        return tuple(
            region
            for region in (*self._courtyards(board), *self._areas(board))
            if any(map(region.answers, selectors))
        )

    def _courtyards(self, board) -> Iterator[Courtyard]:
        """The courtyards of every footprint."""
        import pcbnew

        for footprint in board.GetFootprints():
            sides = pcbnew.F_CrtYd, pcbnew.B_CrtYd
            if footprint.IsFlipped():
                sides = sides[::-1]
            for layer, side in zip(("F.Cu", "B.Cu"), sides):
                for polygon, solid in self._outlines(footprint.GetCourtyard(side)):
                    yield Courtyard(
                        footprint.GetReference(),
                        layer,
                        polygon,
                        footprint.GetFPIDAsString(),
                        solid,
                    )

    def _areas(self, board) -> Iterator[Area]:
        """The zones and rule areas of the board and its footprints."""
        from pcb.route_native import native_zones

        for zone in native_zones(board):
            layers = tuple(
                str(board.GetStandardLayerName(layer))
                for layer in zone.GetLayerSet().CuStack()
            )
            for polygon, solid in self._outlines(zone.Outline()):
                yield Area(
                    zone.GetZoneName(),
                    zone.m_Uuid.AsString(),
                    layers,
                    polygon,
                    solid,
                )

    @staticmethod
    def _outlines(shape) -> Iterator[tuple[tuple[Point, ...], bool]]:
        """The outer outlines of a polygon set, each with whether it has no hole."""
        for index in range(shape.OutlineCount()):
            outline = shape.COutline(index)
            polygon = tuple(
                Point(outline.CPoint(i).x, outline.CPoint(i).y)
                for i in range(outline.PointCount())
            )
            if len(polygon) >= 3:
                yield polygon, not shape.HoleCount(index)


class RegionIndex:
    """Finds the regions that copper meets, by the selectors that ask about them."""

    STEP: ClassVar = mm(4)

    def __init__(self, regions: Iterable[Region], selectors: Iterable[Selector]):
        """Sort the regions into squares of ``STEP`` nm.

        Inputs:
            regions: regions of the board.
            selectors: what the conditions of its rules name.
        """
        selectors = tuple(selectors)
        self._selectors, self._cells = {}, {}
        for region in regions:
            named = frozenset(s for s in selectors if region.answers(s))
            if not named:
                continue
            self._selectors[region] = named
            x0, y0, x1, y1 = region.bounds
            for cell in self._squares(x0, y0, x1, y1):
                for layer in region.layers:
                    self._cells.setdefault((layer, *cell), []).append(region)

    def __bool__(self) -> bool:
        """Whether a rule asks about any region of the board."""
        return bool(self._selectors)

    @classmethod
    def _squares(cls, x0: int, y0: int, x1: int, y1: int) -> Iterator[tuple[int, int]]:
        """The squares that a box in nm touches."""
        for x in range(x0 // cls.STEP, x1 // cls.STEP + 1):
            for y in range(y0 // cls.STEP, y1 // cls.STEP + 1):
                yield x, y

    def _nearby(self, layer: str, first: Point, last: Point, margin=0) -> set[Region]:
        """The regions on a layer in the squares around two points."""
        if not self:
            return set()
        return {
            region
            for square in self._squares(
                min(first.x, last.x) - margin,
                min(first.y, last.y) - margin,
                max(first.x, last.x) + margin,
                max(first.y, last.y) + margin,
            )
            for region in self._cells.get((layer, *square), ())
        }

    def _named(
        self, regions: Iterable[Region], *, sure: bool = False
    ) -> frozenset[Selector]:
        """The selectors that ask about any of the regions.

        Inputs:
            regions: regions that an item meets.
            sure: leave out regions that cover less than their polygon, and the question
                whether a region holds the whole item.
        """
        return frozenset(
            selector
            for region in regions
            if region.solid or not sure
            for selector in self._selectors[region]
            if not (sure and selector.kind == "enclosing area")
        )

    def meeting(
        self, segment: Segment, radius: int, *, sure: bool = False
    ) -> frozenset[Selector]:
        """The selectors of the regions that a track meets.

        Inputs:
            segment: its line.
            radius: how far its copper reaches to each side, in nm.
            sure: as for ``_named``; also leave out regions that KiCad's tolerance can
                rule out.
        """
        return self._named(
            (
                region
                for region in self._nearby(
                    segment.layer, segment.start, segment.end, radius
                )
                if region.meets_track(
                    segment, max(0, radius - region.SHRINK) if sure else radius
                )
            ),
            sure=sure,
        )

    def beside(
        self, obstacle: Obstacle, layers: Iterable[str], margin: int
    ) -> frozenset[Selector]:
        """The selectors of the regions on some layers that come within a distance in nm
        of the box around an obstacle."""
        lower = Point(obstacle.lower.x - margin, obstacle.lower.y - margin)
        upper = Point(obstacle.upper.x + margin, obstacle.upper.y + margin)
        return self._named(
            {
                region
                for layer in layers
                for region in self._nearby(layer, lower, upper)
                if region.meets_box(lower, upper)
            }
        )

    def of_obstacle(
        self, obstacle: Obstacle, layer: str
    ) -> tuple[frozenset[Selector], frozenset[Selector]]:
        """The selectors of the regions that an obstacle surely meets on a layer, and of
        those that it can meet."""
        # KiCad asks about the layers of the whole item when an area has to hold it.
        possible = frozenset(
            selector
            for selector in self.beside(obstacle, obstacle.layers, 0)
            if selector.kind == "enclosing area"
        )
        if obstacle.centerline:
            # The radius of an obstacle is up to 3 nm more than that of its copper.
            line = Segment(*(obstacle.run or obstacle.centerline), layer)
            radius = max(0, obstacle.copper_radius - 4)
            return (
                self.meeting(line, radius, sure=True),
                possible | self.meeting(line, obstacle.copper_radius),
            )
        centre = Point(
            (obstacle.lower.x + obstacle.upper.x) // 2,
            (obstacle.lower.y + obstacle.upper.y) // 2,
        )
        return (
            self.meeting(Segment(centre, centre, layer), 0, sure=True),
            possible | self.beside(obstacle, (layer,), 0),
        )

    def cuts(self, segment: Segment, radius: int) -> set[int]:
        """Positions along an octilinear track, in nm of its longer axis, where it comes
        within a distance in nm of a region or leaves it."""
        return {
            cut
            for region in self._nearby(
                segment.layer, segment.start, segment.end, radius
            )
            for cut in region.cuts(segment, radius)
        }


read_regions = RegionReader()
