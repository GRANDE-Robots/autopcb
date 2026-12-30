"""direct.py: try short exact paths before searching the grid.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import math
from typing import Callable
from typing import Iterable
from core.compat import strict_zip
from pcb.grid.copper import Segment
from pcb.grid.copper import Via
from pcb.grid.points import Point
from pcb.grid.points import _guide_distance
from pcb.grid.route import Route
from pcb.grid.units import NM_PER_MM
from pcb.grid.units import mm


class DirectRoutes:
    """The chamfered paths, on one layer or through one via, that a grid router
    tries first.
    """

    def _direct_warm_route(
        self,
        start: Point,
        end: Point,
        layer: str,
        candidate_check: Callable[[Route], bool] | None,
    ) -> Route | None:
        """Try exact same-layer chamfers before a bounded grid search."""
        dx, dy = end.x - start.x, end.y - start.y
        paths = self._chamfer_paths(start, end)
        result = self._checked_warm_paths(paths, layer, candidate_check)
        if result is not None or max(abs(dx), abs(dy)) < max(mm(6), 16 * self.step):
            return result

        # A full two-chamfer dogleg can use an interior cardinal corridor when
        # both endpoint corridors are obstructed. Keep short pad escapes cheap
        # and sample these longer patterns only after the simpler paths fail.
        return self._checked_warm_paths(
            self._dogleg_paths(start, end), layer, candidate_check
        )

    def _chamfer_paths(self, start: Point, end: Point) -> list[tuple[Point, ...]]:
        """The stub paths and sampled paths with one chamfer between two points."""
        paths = list(self._stub_paths(start, end))
        dx, dy = end.x - start.x, end.y - start.y
        span = min(abs(dx), abs(dy))
        if dx and dy and span > 1:
            sx, sy = (1 if dx > 0 else -1), (1 if dy > 0 else -1)
            samples = {
                span // 4,
                span // 2,
                3 * span // 4,
                self.step // 2,
                self.step,
                span - self.step // 2,
                span - self.step,
            }
            for distance in sorted(value for value in samples if 0 < value < span):
                paths.append(
                    (
                        start,
                        Point(end.x - sx * distance, start.y),
                        Point(end.x, start.y + sy * distance),
                        end,
                    )
                )
                paths.append(
                    (
                        start,
                        Point(start.x, end.y - sy * distance),
                        Point(start.x + sx * distance, end.y),
                        end,
                    )
                )
        return paths

    def _dogleg_paths(self, start: Point, end: Point) -> list[tuple[Point, ...]]:
        """Sampled paths with two chamfers around an inner straight run."""
        dx, dy = end.x - start.x, end.y - start.y
        span = min(abs(dx), abs(dy))
        sx, sy = (1 if dx > 0 else -1), (1 if dy > 0 else -1)
        paths = []
        for distance in sorted(
            {self.step, 2 * self.step, span // 16, span // 8, span // 4}
        ):
            if not 0 < 2 * distance < span:
                continue
            for horizontal in (True, False):
                room = (abs(dx) if horizontal else abs(dy)) - 2 * distance
                offsets = {
                    room // 8,
                    room // 4,
                    room // 2,
                    3 * room // 4,
                    7 * room // 8,
                    self.step,
                    room - self.step,
                }
                for offset in sorted(value for value in offsets if 0 < value < room):
                    if horizontal:
                        first = Point(start.x + sx * offset, start.y)
                        second = Point(first.x + sx * distance, start.y + sy * distance)
                        third = Point(second.x, end.y - sy * distance)
                        fourth = Point(third.x + sx * distance, end.y)
                    else:
                        first = Point(start.x, start.y + sy * offset)
                        second = Point(start.x + sx * distance, first.y + sy * distance)
                        third = Point(end.x - sx * distance, second.y)
                        fourth = Point(end.x, third.y + sy * distance)
                    paths.append((start, first, second, third, fourth, end))
        return paths

    def _checked_warm_paths(
        self,
        paths: Iterable[tuple[Point, ...]],
        layer: str,
        candidate_check: Callable[[Route], bool] | None,
    ) -> Route | None:
        """Apply identical dimensions, geometry and context gates to warm paths."""
        choices = []
        seen = set()
        for path in paths:
            if path in seen:
                continue
            seen.add(path)
            choice = self._warm_choice(path, layer)
            if choice is not None:
                choices.append(choice)
        for cost, _, _, segments, length, bends in sorted(
            choices, key=lambda value: (value[0], value[1])
        ):
            self.check_budget()
            if any(
                not self.edge_clear(segment.start, segment.end, layer)
                for segment in segments
            ):
                continue
            result = Route(
                segments, (), (), length, bends, cost, 0, search_truncated=True
            )
            if candidate_check is None or candidate_check(result):
                return result
        return None

    def _warm_choice(self, path: tuple[Point, ...], layer: str) -> tuple | None:
        """Price one path that keeps the turn and length rules.

        Outputs:
            (cost, segment count, path, segments, length in mm, bends), or None when a
            rule refuses the path. Clearances are not checked here.
        """
        if len(path) < 2 or any(a == b for a, b in zip(path, path[1:])):
            return None
        segments = tuple(Segment(a, b, layer) for a, b in zip(path, path[1:]))
        directions = [
            self._direction(segment.start, segment.end) for segment in segments
        ]
        if (
            self.initial_directions is not None
            and directions[0] not in self.initial_directions
        ) or (
            self.final_directions is not None
            and directions[-1] not in self.final_directions
        ):
            return None
        turns = [(right - left) % 8 for left, right in zip(directions, directions[1:])]
        if any(
            self._illegal_turn(turn, at, layer) for turn, at in zip(turns, path[1:])
        ):
            return None
        if self.forbid_staircase and self._staircase_off_pads(segments):
            return None
        distances = [
            math.hypot(seg.end.x - seg.start.x, seg.end.y - seg.start.y)
            for seg in segments
        ]
        short = [
            value < self.min_segment_length and not self.pad_copper.covers(segment)
            for segment, value in strict_zip(segments, distances)
        ]
        if (
            any(short[1:-1])
            or self.enforce_endpoint_spacing
            and (short[0] or short[-1])
        ):
            return None
        length = sum(distances) / NM_PER_MM
        diagonal = (
            sum(
                distance
                for segment, distance in strict_zip(segments, distances)
                if segment.start.x != segment.end.x and segment.start.y != segment.end.y
            )
            / NM_PER_MM
        )
        symmetry = sum(
            distance / NM_PER_MM * _guide_distance(segment.end, self.guide)
            for segment, distance in strict_zip(segments, distances)
        )
        bends = sum(bool(turn) for turn in turns)
        cost = (
            (self.weights.length + self.layer_penalties.get(layer, 0)) * length
            + self.weights.bend * bends
            + self.weights.diagonal * diagonal
            + self.weights.symmetry * symmetry
        )
        return cost, len(segments), path, segments, length, bends

    def _direct_one_via_route(
        self,
        start: Point,
        start_layer: str,
        end: Point,
        end_layer: str,
        candidate_check: Callable[[Route], bool] | None,
    ) -> Route | None:
        """Try bounded exact cross-layer paths before expanding the grid."""
        if start_layer == end_layer:
            return None
        cells = self._one_via_cells(start, start_layer, end, end_layer)
        original = self.initial_directions, self.final_directions
        try:
            for cell in cells:
                self.check_budget()
                at = self._point(*cell)
                self.initial_directions, self.final_directions = original[0], None
                first = self._direct_warm_route(start, at, start_layer, None)
                if first is None:
                    continue
                self.initial_directions, self.final_directions = None, original[1]
                second = self._direct_warm_route(at, end, end_layer, None)
                if second is None:
                    continue
                reusable = {start_layer, end_layer} <= self.existing_vias.get(
                    cell, set()
                )
                via = Via(at, start_layer, end_layer)
                result = Route(
                    (*first.segments, *second.segments),
                    () if reusable else (via,),
                    (via,) if reusable else (),
                    first.length_mm + second.length_mm,
                    first.bends + second.bends,
                    first.cost + second.cost + (0 if reusable else self.weights.via),
                    0,
                    search_truncated=True,
                )
                self.initial_directions, self.final_directions = original
                if candidate_check is None or candidate_check(result):
                    return result
        finally:
            self.initial_directions, self.final_directions = original
        return None

    def _one_via_cells(
        self, start: Point, start_layer: str, end: Point, end_layer: str
    ) -> list[tuple[int, int]]:
        """Up to 64 usable via cells near the ends, the middle and the corners.

        Outputs:
            Reusable vias first, then by the octilinear distance through them.
        """
        midpoint = Point((start.x + end.x) // 2, (start.y + end.y) // 2)
        anchors = (start, end, midpoint, Point(start.x, end.y), Point(end.x, start.y))
        cells = set(self.existing_vias)
        if self.allow_new_vias:
            for anchor in anchors:
                x = (anchor.x - self.lower.x) // self.step
                y = (anchor.y - self.lower.y) // self.step
                cells.update(
                    (x + dx, y + dy) for dx in (-1, 0, 1, 2) for dy in (-1, 0, 1, 2)
                )

        def estimate(cell):
            """Sort key of a via cell.

            Outputs:
                Zero for a reusable via or else the via weight, the octilinear distance in
                nanometres from start through the cell to end, and the cell.
            """
            at = self._point(*cell)
            reusable = {start_layer, end_layer} <= self.existing_vias.get(cell, set())
            distance = sum(
                max(abs(a.x - b.x), abs(a.y - b.y))
                + (math.sqrt(2) - 1) * min(abs(a.x - b.x), abs(a.y - b.y))
                for a, b in ((start, at), (at, end))
            )
            return (0 if reusable else self.weights.via, distance, cell)

        margin = math.ceil(self.via_size / 2) + self.clearance
        viable = []
        for cell in cells:
            x, y = cell
            if not (0 <= x < self.nx and 0 <= y < self.ny) or not self._inside(
                x, y, margin
            ):
                continue
            at = self._point(x, y)
            if (
                at in (start, end)
                or cell in self.blocked[start_layer]
                or cell in self.blocked[end_layer]
            ):
                continue
            reusable = {start_layer, end_layer} <= self.existing_vias.get(cell, set())
            if not reusable and (not self.allow_new_vias or cell in self.via_blocked):
                continue
            viable.append(cell)
        return sorted(viable, key=estimate)[:64]
