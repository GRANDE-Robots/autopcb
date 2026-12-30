"""copper.py: the copper layers, and the tracks, vias and pads of a net on them.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
from typing import ClassVar
from typing import Iterator
from pcb.grid.points import Point


COPPER_LAYERS = ("F.Cu", *(f"In{index}.Cu" for index in range(1, 31)), "B.Cu")


@dataclass(frozen=True)
class Segment:
    """A straight copper segment between two points on one layer."""

    start: Point
    end: Point
    layer: str


@dataclass(frozen=True)
class Via:
    """A layer transition at a point, from one copper layer to another."""

    at: Point
    from_layer: str
    to_layer: str


@dataclass(frozen=True)
class PadShape:
    """The copper of an upright pad on one layer: a rectangle with rounded corners.

    Inputs:
        layer: copper layer.
        x0, y0, x1, y1: edges in nm.
        radius: corner radius in nm; half the width for a circle or an oval.
    """

    layer: str
    x0: int
    y0: int
    x1: int
    y1: int
    radius: int = 0

    def holds(self, x: int, y: int) -> bool:
        """Whether a position in nm lies on the copper or its edge."""
        if not (self.x0 <= x <= self.x1 and self.y0 <= y <= self.y1):
            return False
        radius = self.radius
        dx = max(self.x0 + radius - x, x - self.x1 + radius, 0)
        dy = max(self.y0 + radius - y, y - self.y1 + radius, 0)
        return dx * dx + dy * dy <= radius * radius or not (dx and dy)

    def cells(
        self, lower: Point, step: int, columns: int, rows: int
    ) -> Iterator[tuple[int, int]]:
        """Yield the grid vertices on the copper.

        Inputs:
            lower: position of vertex (0, 0).
            step: grid step in nm.
            columns, rows: vertices along each axis.
        """
        for x in range(
            max(0, -((lower.x - self.x0) // step)),
            min(columns - 1, (self.x1 - lower.x) // step) + 1,
        ):
            for y in range(
                max(0, -((lower.y - self.y0) // step)),
                min(rows - 1, (self.y1 - lower.y) // step) + 1,
            ):
                if self.holds(lower.x + x * step, lower.y + y * step):
                    yield x, y


@dataclass(frozen=True)
class PadCopper:
    """The pad copper of one net.

    A track vertex on it is anchored on the pad, as in the saved-board style check: no
    bend or staircase rule applies at it.
    """

    # Side in nm of the squares that the shapes are sorted into.
    SQUARE: ClassVar = 1_000_000

    shapes: tuple[PadShape, ...] = ()

    @cached_property
    def _squares(self) -> dict[tuple[str, int, int], list[PadShape]]:
        """The shapes that reach into each square of a layer."""
        squares, side = {}, self.SQUARE
        for shape in self.shapes:
            for x in range(shape.x0 // side, shape.x1 // side + 1):
                for y in range(shape.y0 // side, shape.y1 // side + 1):
                    squares.setdefault((shape.layer, x, y), []).append(shape)
        return squares

    def holds(self, point: Point, layer: str) -> bool:
        """Whether the point lies on pad copper of the layer."""
        square = layer, point.x // self.SQUARE, point.y // self.SQUARE
        return any(
            shape.holds(point.x, point.y) for shape in self._squares.get(square, ())
        )

    def covers(self, segment: Segment) -> bool:
        """Whether both ends of the segment lie inside pad copper on its layer."""
        return self.holds(segment.start, segment.layer) and self.holds(
            segment.end, segment.layer
        )
