"""obstacle.py: the copper and keepouts that a search keeps away from.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
from typing import ClassVar

from pcb.grid.copper import COPPER_LAYERS
from pcb.grid.points import Point


@dataclass(frozen=True)
class Obstacle:
    """Conservative bounds, optionally with the shape of the copper inside them.

    Inputs:
        lower, upper: corners of the bounds in nm.
        layers: copper layers.
        net: net name; empty for none.
        kind: pad, via, keepout, copper for a track, or shape for a text, a drawing or a
            zone.
        centerline: ends of the line that the copper surrounds, such as a trace or a
            slanted oval pad; the centre twice for a circular pad.
        copper_radius: distance in nm from the centerline or outline to the copper edge.
        corner_radius: radius in nm of the corners of an upright pad that fills the
            bounds.
        min_track_clearance, min_via_clearance: least gaps in nm.
        own_clearance: gap in nm that a pad or its part sets in place of net classes and
            custom rules, never less than the board's minimum; 0 for none.
        boundary_only: whether copper may touch the edge.
        outline: corners of a convex polygon, in order.
        open_to: the copper that a keepout lets through, "track" or "via"; empty when
            it stops both.
        run: ends of the whole straight track or stroke that a capsule is a piece of.
        pad_type: KiCad's name for the type of a pad, such as "SMD".
    """

    # A search takes copper for up to 3 nm larger than it is, adds 1 nm to a distance and
    # counts an equal one as too near. KiCad allows an equal one, and 500 nm less.
    ROUNDING: ClassVar = 5

    lower: Point
    upper: Point
    layers: tuple[str, ...]
    net: str = ""
    kind: str = "copper"
    centerline: tuple[Point, Point] | None = None
    copper_radius: int = 0
    corner_radius: int = 0
    min_track_clearance: int = 0
    min_via_clearance: int = 0
    own_clearance: int = 0
    boundary_only: bool = False
    outline: tuple[Point, ...] = ()
    open_to: str = ""
    run: tuple[Point, Point] | None = None
    pad_type: str = ""

    def __post_init__(self) -> None:
        """Check the obstacle's geometry.

        Raises ValueError for reversed bounds, a layer that is not a copper layer, an
        unknown kind, a boundary-only flag on a pad or via, a radius or clearance that is not a nonnegative integer, rounded corners on anything but a
        plain pad rectangle, a capsule that is malformed, an outline that is not a
        convex polygon, or a shape that leaves the bounds.
        """
        if self.lower.x > self.upper.x or self.lower.y > self.upper.y:
            raise ValueError("Obstacle bounds are reversed")
        if not self.layers or any(layer not in COPPER_LAYERS for layer in self.layers):
            raise ValueError("Obstacle layers must be copper layers")
        self._check_kind()
        self._check_distances()
        self._check_shape()

    def _check_kind(self) -> None:
        """Refuse an unknown kind and flags that it cannot have."""
        if self.kind not in {"pad", "copper", "shape", "via", "keepout"}:
            raise ValueError(
                "Obstacle kind must be pad, copper, shape, via, or keepout"
            )
        if not isinstance(self.boundary_only, bool) or (
            self.boundary_only and self.kind in {"pad", "via"}
        ):
            raise ValueError("A pad or a via needs a copper gap")
        if self.open_to and (
            self.kind != "keepout" or self.open_to not in {"track", "via"}
        ):
            raise ValueError("Only a keepout can be open to tracks or to vias")

    def _check_distances(self) -> None:
        """Refuse radii and clearances that are not nonnegative integer distances, and
        rounded corners on anything but a plain pad rectangle."""
        if (
            isinstance(self.copper_radius, bool)
            or not isinstance(self.copper_radius, int)
            or self.copper_radius < 0
        ):
            raise ValueError("Copper radius must be a nonnegative integer distance")
        if (
            isinstance(self.corner_radius, bool)
            or not isinstance(self.corner_radius, int)
            or self.corner_radius < 0
            or self.corner_radius * 2
            > min(self.upper.x - self.lower.x, self.upper.y - self.lower.y)
            or (
                self.corner_radius
                and (self.kind != "pad" or self.centerline is not None or self.outline)
            )
        ):
            raise ValueError("Rounded corners require a valid pad rectangle")
        if any(
            isinstance(value, bool) or not isinstance(value, int) or value < 0
            for value in (
                self.min_track_clearance,
                self.min_via_clearance,
                self.own_clearance,
            )
        ):
            raise ValueError(
                "Obstacle clearances must be nonnegative integer distances"
            )

    def _check_shape(self) -> None:
        """Refuse an outline that is not a convex polygon, a malformed capsule and a
        shape that leaves the bounds."""
        if self.outline:
            corners = len(self.outline)
            turns = {
                self._side(self.outline[i - 2], self.outline[i - 1], self.outline[i])
                for i in range(corners)
            }
            if self.centerline is not None or corners < 3 or turns not in ({1}, {-1}):
                raise ValueError("An outline requires a convex polygon")
        elif self.centerline is None:
            if self.copper_radius:
                raise ValueError("Copper radius requires a trace centerline")
            return
        elif (
            self.kind not in {"copper", "shape", "pad", "keepout"}
            or not isinstance(self.centerline, tuple)
            or len(self.centerline) != 2
            or any(not isinstance(point, Point) for point in self.centerline)
        ):
            raise ValueError(
                "A copper capsule requires two points and a supported kind"
            )
        if any(
            point.x - self.copper_radius < self.lower.x
            or point.x + self.copper_radius > self.upper.x
            or point.y - self.copper_radius < self.lower.y
            or point.y + self.copper_radius > self.upper.y
            for point in self.outline or self.centerline
        ):
            raise ValueError("The bounds must include the whole shape")

    @staticmethod
    def _side(first: Point, last: Point, point: Point) -> int:
        """The side of a line that a point lies on: 1, -1, or 0 for on the line."""
        cross = (last.x - first.x) * (point.y - first.y) - (last.y - first.y) * (
            point.x - first.x
        )
        return (cross > 0) - (cross < 0)

    @cached_property
    def lines(self) -> tuple[tuple[Point, Point], ...]:
        """The lines that the copper radius surrounds; none for a shape that fills the
        bounds."""
        if self.centerline is not None:
            return (self.centerline,)
        return tuple(zip(self.outline, (*self.outline[1:], *self.outline[:1])))

    def encloses(self, point: Point) -> bool:
        """Whether a point lies inside the outline."""
        return bool(self.outline) and (
            len({self._side(*line, point) for line in self.lines} - {0}) <= 1
        )

    def stops(self, *, via: bool = False) -> bool:
        """Whether the obstacle keeps out the tracks, or the vias, of other nets."""
        return self.open_to != ("via" if via else "track")

    def clearance(self, usual: int) -> int:
        """The clearance, in nm, that its pad or part sets, or else the usual one."""
        return self.own_clearance or usual

    def gap(self, clearance: int, *, via: bool = False, own: bool = False) -> int:
        """The distance, in nm, within which other copper is too near.

        Rule areas and board edges already define where the copper must stop. Copper of
        its ``own`` net need not keep the clearance that a pad asks for.
        """
        if self.boundary_only:
            return 0
        asked = max(
            clearance,
            0 if own else self.min_track_clearance,
            self.min_via_clearance if via else 0,
        )
        return max(0, asked - self.ROUNDING)
