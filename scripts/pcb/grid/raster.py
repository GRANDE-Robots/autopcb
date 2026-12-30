"""raster.py: mark the grid cells that obstacles cover.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import math
from collections import OrderedDict
from collections.abc import Set
from functools import cached_property
from typing import Callable
from typing import ClassVar
from pcb.grid.obstacle import Obstacle
from pcb.grid.points import Point
from pcb.grid.points import _point_near_segment


class Coverage:
    """The cells that obstacles cover, kept for every router on the same grid."""

    MAX_CELLS: ClassVar = 2_000_000

    def __init__(self):
        """Start without obstacles."""
        self.cells: OrderedDict[tuple[Obstacle, int], set[tuple[int, int]]] = (
            OrderedDict()
        )
        self.size = 0

    def __call__(
        self,
        obstacle: Obstacle,
        margin: int,
        rasterize: Callable[[Obstacle, int], set[tuple[int, int]]],
    ) -> set[tuple[int, int]]:
        """The cells within a margin of an obstacle, which the caller must not change.

        Inputs:
            obstacle: copper or keepout.
            margin: distance beyond the copper edge in nanometres.
            rasterize: finds the cells of an obstacle that is new.
        """
        key = obstacle, margin
        cells = self.cells.get(key)
        if cells is None:
            cells = self.cells[key] = rasterize(obstacle, margin)
            self.size += len(cells)
            while self.size > self.MAX_CELLS:
                self.size -= len(self.cells.popitem(last=False)[1])
        return cells


class CellRaster:
    """How a grid router marks the cells of its obstacles and indexes them."""

    def _add(
        self, obstacles: tuple[Obstacle, ...], reused_vias: Set[Point] | None
    ) -> None:
        """Mark the cells that obstacles cover.

        Masks only eliminate impossible vertices. Every actual edge is checked
        geometrically, so narrow corridors need no half-cell padding.

        Inputs:
            obstacles: Copper and keepouts.
            reused_vias: Positions of vias of this net among them that a track may
                change layers at; None for all.
        """
        self._obstacles += obstacles
        profile = self.profile
        reach = profile.maximum_clearance if profile else self.clearance
        for index, obstacle in enumerate(obstacles):
            if index % 32 == 0:
                self.check_budget()
            same_net = (
                bool(obstacle.net)
                and obstacle.net == self.net
                and obstacle.kind != "keepout"
            )
            affected = set(obstacle.layers).intersection(self.layers)
            if same_net and obstacle.kind != "pad":
                cells = self._coverage(obstacle, 0, self._covered)
                self._net_copper_cells.update(
                    (self.layers.index(layer), x, y)
                    for layer in affected
                    for x, y in cells
                )
            if same_net and obstacle.kind == "via":
                self._reuse_via(obstacle, reused_vias)
            if affected and not same_net and obstacle.stops():
                self._block_tracks(obstacle, affected, reach)
            # Through vias cross every layer, including layers not selected for
            # routing. The caller must include obstacles on all copper layers.
            if (not same_net or obstacle.kind in {"pad", "via"}) and obstacle.stops(
                via=True
            ):
                self._block_vias(obstacle, same_net)

    def _reuse_via(self, via: Obstacle, reused_vias: Set[Point] | None) -> None:
        """Let a track change layers at a via of this net that lies on the grid."""
        cx2 = via.lower.x + via.upper.x
        cy2 = via.lower.y + via.upper.y
        if cx2 % 2 == 0 and cy2 % 2 == 0:
            center = Point(cx2 // 2, cy2 // 2)
            if reused_vias is None or center in reused_vias:
                try:
                    cell = self._index(center)
                except ValueError:
                    pass  # An off-grid via can be considered with a finer grid.
                else:
                    self.existing_vias.setdefault(cell, set()).update(via.layers)

    def _block_tracks(self, obstacle: Obstacle, affected: set, reach: int) -> None:
        """Index an obstacle of another net and block the cells that no track of the
        router may stand on.

        Inputs:
            obstacle: Copper or keepout.
            affected: Its layers that the router uses.
            reach: The router's own clearance, as far as an edge query reaches.
        """
        profile = self.profile
        for layer in affected:
            self.foreign_obstacles[layer].append(obstacle)
            # A query reaches only as far as the router's own clearance.
            beyond = max(0, obstacle.min_track_clearance - reach)
            for cell in self._spatial_cells(obstacle.lower, obstacle.upper, beyond):
                self._spatial[layer].setdefault(cell, []).append(obstacle)
        track_width = profile.minimum_width if profile else self.width
        track_clearance = profile.minimum_clearance if profile else self.clearance
        track_margin = math.ceil(track_width / 2) + obstacle.gap(
            min(track_clearance, obstacle.clearance(track_clearance))
        )
        cells = self._coverage(
            obstacle, max(0, track_margin - self.slack), self._covered
        )
        for layer in affected:
            self.blocked[layer].update(cells)

    def _block_vias(self, obstacle: Obstacle, same_net: bool) -> None:
        """Block the cells where the obstacle allows no via of the router."""
        profile = self.profile
        via_clearance = self.clearance
        if not same_net:
            via_clearance = (
                profile.via_clearance(obstacle, self.via_size, self.via_drill)
                if profile
                else obstacle.clearance(self.clearance)
            )
        via_margin = math.ceil(self.via_size / 2) + obstacle.gap(
            via_clearance, via=True, own=same_net
        )
        self.via_blocked.update(
            self._coverage(obstacle, max(0, via_margin - self.slack), self._covered)
        )

    @cached_property
    def islands(self):
        """Numbered islands of free grid cells, found when first needed."""
        from pcb.topology_bound import GridIslands

        return GridIslands(self)

    def _spatial_cells(self, first: Point, last: Point, margin: int = 0):
        """Yield the spatial index cells that a box touches.

        Inputs:
            first, last: Opposite corners of the box in nanometres.
            margin: Distance in nanometres by which the box is grown.
        """
        step = self._spatial_step
        for x in range(
            (min(first.x, last.x) - margin) // step,
            (max(first.x, last.x) + margin) // step + 1,
        ):
            for y in range(
                (min(first.y, last.y) - margin) // step,
                (max(first.y, last.y) + margin) // step + 1,
            ):
                yield x, y

    def _covered(self, obstacle: Obstacle, margin: int) -> set[tuple[int, int]]:
        """Grid cells whose vertex lies within a margin of an obstacle's copper.

        Inputs:
            obstacle: Obstacle to rasterize.
            margin: Distance beyond the copper edge in nanometres.
        Outputs:
            The covered cells as (x, y) grid indices; the margin carries one nanometre
            of slack.
        """
        x0 = max(
            0, math.ceil((obstacle.lower.x - margin - 1 - self.lower.x) / self.step)
        )
        x1 = min(
            self.nx - 1, (obstacle.upper.x + margin + 1 - self.lower.x) // self.step
        )
        y0 = max(
            0, math.ceil((obstacle.lower.y - margin - 1 - self.lower.y) / self.step)
        )
        y1 = min(
            self.ny - 1, (obstacle.upper.y + margin + 1 - self.lower.y) // self.step
        )
        rows = max(0, y1 - y0 + 1)
        columns = max(0, x1 - x0 + 1)
        if not obstacle.lines:
            # Euclidean clearance around a rectangle has round corners.
            # Rasterize each column with integer distances rather than
            # blocking the entire inflated bounding square.
            result = set()
            corner = obstacle.corner_radius
            left, right = obstacle.lower.x + corner, obstacle.upper.x - corner
            top, bottom = obstacle.lower.y + corner, obstacle.upper.y - corner
            radius = margin + corner + 1
            columns_per_check = max(1, 16_384 // max(1, rows))
            for x in range(x0, x1 + 1):
                if columns * rows > 32_768 and (x - x0) % columns_per_check == 0:
                    self.check_budget()
                px = self.lower.x + x * self.step
                distance = max(left - px, 0, px - right)
                if distance > radius:
                    continue
                vertical = math.isqrt(radius * radius - distance * distance)
                lo = max(y0, math.ceil((top - vertical - self.lower.y) / self.step))
                hi = min(y1, (bottom + vertical - self.lower.y) // self.step)
                result.update((x, y) for y in range(lo, hi + 1))
            return result
        radius = obstacle.copper_radius + margin + 1
        window = x0, y0, x1, y1
        result = set()
        for line in obstacle.lines:
            result |= self._near_line(*line, radius, window)
        if obstacle.outline:
            for x in range(x0, x1 + 1):
                px = self.lower.x + x * self.step
                # The capsules around the lines absorb the rounding.
                crossed = [
                    a.y + (px - a.x) * (b.y - a.y) // (b.x - a.x)
                    for a, b in obstacle.lines
                    if a.x != b.x and min(a.x, b.x) <= px <= max(a.x, b.x)
                ]
                if crossed:
                    lo = -((self.lower.y - min(crossed)) // self.step)
                    hi = (max(crossed) - self.lower.y) // self.step
                    result.update((x, y) for y in range(max(y0, lo), min(y1, hi) + 1))
        return result

    def _near_line(
        self, first: Point, last: Point, radius: int, window: tuple[int, int, int, int]
    ) -> set[tuple[int, int]]:
        """Grid cells whose vertex lies within a distance of a line.

        Inputs:
            first, last: ends of the line.
            radius: distance in nanometres.
            window: first column and row, then last column and row, to look at.
        """
        x0, y0, x1, y1 = window
        rows, columns = max(0, y1 - y0 + 1), max(0, x1 - x0 + 1)
        if first.x > last.x:
            first, last = last, first
        dx, dy = last.x - first.x, last.y - first.y
        result = set()
        columns_per_check = max(1, 16_384 // max(1, rows))
        for x in range(x0, x1 + 1):
            if columns * rows > 32_768 and (x - x0) % columns_per_check == 0:
                self.check_budget()
            px = self.lower.x + x * self.step
            if dx == 0:
                if abs(px - first.x) > radius:
                    continue
                lower = min(first.y, last.y) - radius
                upper = max(first.y, last.y) + radius
            else:
                # Any capsule point is within radius of a segment point in
                # this x interval. Bound its y before the exact distance test.
                left = max(first.x, px - radius)
                right = min(last.x, px + radius)
                if left > right:
                    continue
                a = first.y * dx + (left - first.x) * dy
                b = first.y * dx + (right - first.x) * dy
                lower = min(a, b) // dx - radius
                upper = -(-max(a, b) // dx) + radius
            lo = max(y0, -(-(lower - self.lower.y) // self.step))
            hi = min(y1, (upper - self.lower.y) // self.step)
            # Check deadlines even for a nearly vertical, very long trace.
            for y_start in range(lo, hi + 1, 4096):
                if columns * rows > 32_768 and y_start != lo:
                    self.check_budget()
                result.update(
                    (x, y)
                    for y in range(y_start, min(y_start + 4096, hi + 1))
                    if _point_near_segment(self._point(x, y), first, last, radius)
                )
        return result
