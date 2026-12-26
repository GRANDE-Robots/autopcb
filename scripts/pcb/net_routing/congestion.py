"""congestion.py: what the places of a planning grid cost while nets contest them.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import math


@dataclass(frozen=True)
class GridShape:
    """The size and spacing of a planning grid.

    A state is one cell on one layer: ``layer * columns * rows + row * columns +
    column``.

    Inputs:
        columns, rows, layers: number of cells along each axis.
        track_reach: centre spacing two tracks of different nets must exceed, in cells.
        via_track_reach: centre spacing of a via and another net's track, in cells.
        via_reach: centre spacing of two nets' vias, in cells.
    """

    columns: int
    rows: int
    layers: int
    track_reach: float
    via_track_reach: float
    via_reach: float

    @property
    def area(self) -> int:
        """Cells on one layer."""
        return self.columns * self.rows

    def disc(self, reach: float) -> tuple[tuple[int, int], ...]:
        """Cell offsets no farther than a reach, as in the detailed router's masks."""
        span = range(-math.ceil(reach), math.ceil(reach) + 1)
        return tuple(
            (dx, dy) for dx in span for dy in span if math.hypot(dx, dy) <= reach + 1e-9
        )

    def around(self, cell: int, disc: tuple[tuple[int, int], ...]):
        """Yield the cells of a disc around a cell, clipped to the grid."""
        row, column = divmod(cell, self.columns)
        for dx, dy in disc:
            x, y = column + dx, row + dy
            if 0 <= x < self.columns and 0 <= y < self.rows:
                yield y * self.columns + x


class Claims:
    """The grid states that the nets' planned copper keeps other nets out of."""

    def __init__(self, shape: GridShape):
        """Start with no claims.

        Inputs:
            shape: size and spacing of the grid.
        """
        self.shape = shape
        self.tracks = [0] * (shape.area * shape.layers)
        self.vias = [0] * shape.area
        self._discs = tuple(
            shape.disc(reach)
            for reach in (shape.track_reach, shape.via_track_reach, shape.via_reach)
        )
        self._halos: dict[str, tuple[set[int], set[int]]] = {}

    def release(self, name: str) -> None:
        """Drop a net's claims, if it has any."""
        tracks, vias = self._halos.pop(name, ((), ()))
        for state in tracks:
            self.tracks[state] -= 1
        for cell in vias:
            self.vias[cell] -= 1

    def claim(self, name: str, states: set[int], vias: set[int]) -> None:
        """Claim the surroundings of a net's planned copper.

        Inputs:
            name: net name.
            states: track centre states.
            vias: via centre cells; a via claims every layer.
        """
        shape, area = self.shape, self.shape.area
        track_disc, mixed_disc, via_disc = self._discs
        track_halo, via_halo = set(), set()
        for state in states:
            base, cell = state - state % area, state % area
            track_halo.update(base + near for near in shape.around(cell, track_disc))
            via_halo.update(shape.around(cell, mixed_disc))
        for cell in vias:
            via_halo.update(shape.around(cell, via_disc))
            for near in shape.around(cell, mixed_disc):
                track_halo.update(layer * area + near for layer in range(shape.layers))
        self._halos[name] = track_halo, via_halo
        for state in track_halo:
            self.tracks[state] += 1
        for cell in via_halo:
            self.vias[cell] += 1

    def others(self, name: str, states: set[int], vias: set[int]):
        """Count the other nets too close to a net's planned copper.

        Outputs:
            Two maps, from track state and from via cell to the number of other nets,
            without the uncontested ones.
        """
        track_halo, via_halo = self._halos[name]
        return (
            {
                state: count
                for state in states
                if (count := self.tracks[state] - (state in track_halo)) > 0
            },
            {
                cell: count
                for cell in vias
                if (count := self.vias[cell] - (cell in via_halo)) > 0
            },
        )


class Prices:
    """What the places on a grid cost while nets contest them."""

    # Rounds without a new low in contested places after which nets do not all fit.
    PATIENCE = 8
    GROWTH = 1.6
    HISTORY_STEP = 0.5

    def __init__(self, shape: GridShape, present: float = 0.0):
        """Start with places that nets have never contested.

        Inputs:
            shape: size and spacing of the grid.
            present: price now of a place another net claims.
        """
        self.present = present
        self.tracks = [0.0] * (shape.area * shape.layers)
        self.vias = [0.0] * shape.area
        self.lowest, self.stale = math.inf, 0
        self.pressure: Counter[str] = Counter()

    def rise(self, contested: dict[str, tuple[dict, dict]]) -> int:
        """Make contested places dearer for every later round.

        Inputs:
            contested: track states and via cells with their number of other nets, by
                net.
        Outputs:
            How many places are contested.
        """
        for name, (tracks, vias) in contested.items():
            for history, counts in ((self.tracks, tracks), (self.vias, vias)):
                for place, count in counts.items():
                    history[place] += self.HISTORY_STEP * count
            self.pressure[name] += len(tracks) + len(vias)
        total = sum(len(tracks) + len(vias) for tracks, vias in contested.values())
        self.stale = 0 if total < self.lowest else self.stale + 1
        self.lowest = min(total, self.lowest)
        self.present = self.present * self.GROWTH or 1.0
        return total

    @property
    def settled(self) -> bool:
        """Whether more rounds have stopped helping."""
        return self.stale >= self.PATIENCE
