"""pair_geometry.py: exact 45-degree geometry of two tracks that run side by side.

Coordinates are whole nanometres with y down, and headings index ``DIRECTIONS``.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from dataclasses import dataclass
import math

from pcb.route_optimizer import (
    DIRECTIONS,
    Point,
    Segment,
    _point_near_segment,
    _segments_intersect,
)


@dataclass(frozen=True)
class Lane:
    """An endless directed line at a multiple of 45 degrees.

    Inputs:
        heading: index into ``DIRECTIONS``.
        constant: dx * y - dy * x of its points. It grows to the right of the heading.
    """

    heading: int
    constant: int

    @classmethod
    def through(cls, place: Point, heading: int) -> Lane:
        """The lane through a point."""
        dx, dy = DIRECTIONS[heading]
        return cls(heading, dx * place.y - dy * place.x)

    def beside(self, distance: int) -> Lane:
        """The parallel lane at least ``distance`` nm to the right, or left if negative."""
        square = distance * distance * (1 + self.heading % 2)
        shift = math.isqrt(square)
        shift += shift * shift < square
        return Lane(self.heading, self.constant + (shift if distance > 0 else -shift))

    def reverse(self) -> Lane:
        """The same line in the opposite direction."""
        return Lane((self.heading + 4) % 8, -self.constant)

    def meet(self, other: Lane) -> Point:
        """The exact crossing with a lane whose heading differs by 45 degrees."""
        (a, b), (c, d) = DIRECTIONS[self.heading], DIRECTIONS[other.heading]
        turn = a * d - b * c
        return Point(
            (self.constant * c - other.constant * a) * turn,
            (self.constant * d - other.constant * b) * turn,
        )

    def foot(self, place: Point) -> Point:
        """The point of the lane nearest to a place, within one nanometre."""
        dx, dy = DIRECTIONS[self.heading]
        across = self.constant - Lane.through(place, self.heading).constant
        steps, rest = divmod(across, dx * dx + dy * dy)
        return Point(place.x - dy * steps, place.y + dx * (steps + rest))

    def along(self, start: Point, end: Point) -> int:
        """How far ``end`` lies ahead of ``start``; positive when it is ahead."""
        dx, dy = DIRECTIONS[self.heading]
        return (end.x - start.x) * dx + (end.y - start.y) * dy

    def ahead(self, place: Point, distance: float) -> Point:
        """The point ``distance`` nm ahead of a place in the lane's direction."""
        dx, dy = DIRECTIONS[self.heading]
        steps = round(distance / math.hypot(dx, dy))
        return Point(place.x + dx * steps, place.y + dy * steps)


@dataclass(frozen=True)
class Launch:
    """How two tracks leave the pads of a pair.

    Inputs:
        ends: centres of the two pads, in the order of the pair's nets.
        layer: copper layer of the tracks.
        room: distance in nm from its centre within which a track may end on a pad.
        heading: direction in which both tracks leave.
        reach: straight run in nm before a track tapers towards its lane.
    """

    ends: tuple[Point, Point]
    layer: str
    room: int
    heading: int
    reach: int = 0

    @property
    def side(self) -> int:
        """1 when the first net is on the right of the heading, else -1."""
        first, second = (Lane.through(end, self.heading).constant for end in self.ends)
        return 1 if first > second else -1

    def between(self, lane: Lane) -> bool:
        """Whether a lane with this heading runs between the two pad centres."""
        low, high = sorted(
            Lane.through(end, self.heading).constant for end in self.ends
        )
        return low < lane.constant < high

    def lines(self, net: int, lane: Lane) -> tuple[Point, tuple[Lane, ...]]:
        """The start of one net's track and the lanes that lead to its own lane.

        A lane at 45 degrees to the heading is met by a straight lead. In line, the
        track starts beside the pad centre, or tapers when the lane misses the pad.
        """
        pad = self.ends[net]
        straight = Lane.through(pad, self.heading)
        if lane.heading != self.heading:
            return pad, (straight,)
        foot = lane.foot(pad)
        if math.dist((foot.x, foot.y), (pad.x, pad.y)) <= self.room:
            return foot, ()
        turn = 1 if lane.constant > straight.constant else -1
        taper = Lane.through(straight.ahead(pad, self.reach), (self.heading + turn) % 8)
        return pad, ((straight, taper) if self.reach else (taper,))


class CoupledTracks:
    """Draws both tracks of a pair along one centre line."""

    def __call__(
        self, first: Launch, body: list[Lane], last: Launch, half: int
    ) -> tuple[tuple[Segment, ...], tuple[Segment, ...]] | None:
        """Join two launches.

        Inputs:
            first, last: launches of opposite sides on one layer, each headed away
                from its pads.
            body: lanes of the centre line, from the first launch to the last.
            half: half the distance between the track centres in nm.
        Outputs:
            The segments of each net. None when a run would have to go backwards.
        """
        tracks = []
        for net, side in enumerate((first.side, -first.side)):
            lanes = [lane.beside(side * half) for lane in body]
            start, lead = first.lines(net, lanes[0])
            end, tail = last.lines(net, lanes[-1].reverse())
            back = [lane.reverse() for lane in reversed(tail)]
            tracks.append(self._track(start, [*lead, *lanes, *back], end, first.layer))
        return None if None in tracks else tuple(tracks)

    def start(
        self, launch: Launch, lane: Lane, half: int, until: Point
    ) -> tuple[tuple[Segment, ...], tuple[Segment, ...]] | None:
        """The two tracks from a launch up to a point of the centre line."""
        tracks = []
        for net, side in enumerate((launch.side, -launch.side)):
            own = lane.beside(side * half)
            pad, lead = launch.lines(net, own)
            tracks.append(self._track(pad, [*lead, own], own.foot(until), launch.layer))
        return None if None in tracks else tuple(tracks)

    @staticmethod
    def _track(
        start: Point, lines: list[Lane], end: Point, layer: str
    ) -> tuple[Segment, ...] | None:
        """The segments along consecutive lanes, or None when one goes backwards."""
        points = [start, *(a.meet(b) for a, b in zip(lines, lines[1:])), end]
        if any(line.along(a, b) <= 0 for line, a, b in zip(lines, points, points[1:])):
            return None
        return tuple(Segment(a, b, layer) for a, b in zip(points, points[1:]))


coupled_tracks = CoupledTracks()


class SegmentsNear:
    """Says whether two segments cross or come closer than a distance."""

    def __call__(self, first: Segment, second: Segment, spacing: int) -> bool:
        """Compare the centre lines; ``spacing`` is in nm."""
        a, b, c, d = first.start, first.end, second.start, second.end
        return (
            _segments_intersect(a, b, c, d)
            or _point_near_segment(a, c, d, spacing)
            or _point_near_segment(b, c, d, spacing)
            or _point_near_segment(c, a, b, spacing)
            or _point_near_segment(d, a, b, spacing)
        )


segments_near = SegmentsNear()
