"""congestion.py: what the places of a planning grid cost while nets contest them.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from functools import cache
import math


@dataclass(frozen=True)
class GridShape:
    """The size of a planning grid.

    A state is one cell on one layer: ``layer * columns * rows + row * columns +
    column``. A track place is a state, or the middle of a diagonal step: ``states``
    plus the state in the corner of its square with the lowest row and column. The
    tracks of two nets are always closest at such places.

    Inputs:
        columns, rows, layers: number of cells along each axis.
    """

    columns: int
    rows: int
    layers: int

    @property
    def area(self) -> int:
        """Cells on one layer."""
        return self.columns * self.rows

    @property
    def states(self) -> int:
        """Cells on all layers."""
        return self.area * self.layers

    def middle(self, first: int, last: int) -> int | None:
        """The track place between two neighbouring states.

        Outputs:
            None unless the step from one to the other is a diagonal one.
        """
        (row, column), (other_row, other) = (
            divmod(state, self.columns) for state in (first, last)
        )
        if row == other_row or column == other:
            return None
        return self.states + min(row, other_row) * self.columns + min(column, other)

    @staticmethod
    def disc(reach: float, shift: float = 0.0) -> tuple[tuple[int, int], ...]:
        """Cell offsets no farther than a reach, as in the detailed router's masks.

        Inputs:
            reach: distance in cells.
            shift: what each offset counts beyond its cells, along both axes.
        """
        span = range(-math.ceil(reach) - 1, math.ceil(reach) + 2)
        return tuple(
            (dx, dy)
            for dx in span
            for dy in span
            if math.hypot(dx + shift, dy + shift) <= reach + 1e-9
        )

    def around(self, cell: int, disc: tuple[tuple[int, int], ...]):
        """Yield the cells of a disc around a cell, clipped to the grid."""
        row, column = divmod(cell, self.columns)
        for dx, dy in disc:
            x, y = column + dx, row + dy
            if 0 <= x < self.columns and 0 <= y < self.rows:
                yield y * self.columns + x


@dataclass(frozen=True)
class CopperSize:
    """The planned copper of a net and the gap it keeps, in cells.

    Inputs:
        track: track width.
        via: via diameter.
        gap: smallest gap to the copper of other nets.
    """

    track: float
    via: float
    gap: float


class Claims:
    """The places that the nets' planned copper keeps other nets out of.

    Two nets keep the larger of their gaps. What a place is to a net therefore depends on
    the size of its copper, and each size has counts of its own.
    """

    def __init__(self, shape: GridShape, sizes: dict[str, CopperSize]):
        """Start with no claims.

        Inputs:
            shape: size of the grid.
            sizes: copper size of each net.
        """
        self.shape, self._sizes = shape, sizes
        self._counts = {
            size: ([0] * (2 * shape.states), [0] * shape.area)
            for size in set(sizes.values())
        }
        self._halos: dict[str, dict[CopperSize, tuple[set[int], set[int]]]] = {}
        self._disc = cache(shape.disc)

    def counts(self, name: str) -> tuple[list[int], list[int]]:
        """How many nets keep a net out of each track place and via cell.

        The net itself counts too while it has claims.
        """
        return self._counts[self._sizes[name]]

    def release(self, name: str) -> None:
        """Drop a net's claims, if it has any."""
        for size, halo in self._halos.pop(name, {}).items():
            for counts, places in zip(self._counts[size], halo):
                for place in places:
                    counts[place] -= 1

    def claim(self, name: str, tracks: set[int], vias: set[int]) -> None:
        """Claim the surroundings of a net's planned copper.

        Inputs:
            name: net name.
            tracks: its track places.
            vias: via centre cells; a via claims every layer.
        """
        self._halos[name] = {
            size: self._halo(self._sizes[name], size, tracks, vias)
            for size in self._counts
        }
        for size, halo in self._halos[name].items():
            for counts, places in zip(self._counts[size], halo):
                for place in places:
                    counts[place] += 1

    def _halo(
        self, own: CopperSize, other: CopperSize, tracks: set[int], vias: set[int]
    ) -> tuple[set[int], set[int]]:
        """The track places and via cells too close to planned copper.

        Inputs:
            own: size of the planned copper.
            other: size of the copper that is kept out.
            tracks, vias: track places and via cells of the planned copper.
        """
        shape, disc = self.shape, self._disc
        gap = max(own.gap, other.gap)
        track_halo, via_halo = set(), set()
        for place in tracks:
            middle, state = divmod(place, shape.states)
            cell = state % shape.area
            for half in (0, 1):
                base = half * shape.states + state - cell
                near = disc((own.track + other.track) / 2 + gap, (half - middle) / 2)
                track_halo.update(base + c for c in shape.around(cell, near))
            near = disc((own.track + other.via) / 2 + gap, -middle / 2)
            via_halo.update(shape.around(cell, near))
        for cell in vias:
            via_halo.update(shape.around(cell, disc((own.via + other.via) / 2 + gap)))
            for half in (0, 1):
                near = disc((own.via + other.track) / 2 + gap, half / 2)
                for base in range(0, shape.states, shape.area):
                    base += half * shape.states
                    track_halo.update(base + c for c in shape.around(cell, near))
        return track_halo, via_halo

    def others(self, name: str, tracks: set[int], vias: set[int]):
        """Count the other nets too close to a net's planned copper.

        Outputs:
            Two maps, from track place and from via cell to the number of other nets,
            without the uncontested ones.
        """
        halos = self._halos[name][self._sizes[name]]
        return tuple(
            {
                place: count
                for place in places
                if (count := counts[place] - (place in halo)) > 0
            }
            for places, counts, halo in zip((tracks, vias), self.counts(name), halos)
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
            shape: size of the grid.
            present: price now of a place another net claims.
        """
        self.present = present
        self.tracks = [0.0] * (2 * shape.states)
        self.vias = [0.0] * shape.area
        self.lowest, self.stale = math.inf, 0
        self.pressure: Counter[str] = Counter()

    def rise(self, contested: dict[str, tuple[dict, dict]]) -> int:
        """Make contested places dearer for every later round.

        Inputs:
            contested: track places and via cells with their number of other nets, by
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
