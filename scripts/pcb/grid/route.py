"""route.py: what a search is weighted by, what it finds and why it stops.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pcb.grid.copper import Segment
from pcb.grid.copper import Via


@dataclass(frozen=True)
class Weights:
    """Cost weights of a route search.

    Inputs:
        length: Cost per millimetre of track.
        bend: Cost per bend.
        via: Cost per new via.
        diagonal: Extra cost per millimetre of diagonal track.
        symmetry: Cost per millimetre of track, scaled by its distance in
            millimetres from the symmetry guide.
    """

    length: float = 1.0
    bend: float = 1.0
    via: float = 10.0
    diagonal: float = 1.0
    symmetry: float = 0.0

    def __post_init__(self) -> None:
        """Check the weights.

        Raises ValueError unless every weight is finite and nonnegative and the length
        weight is positive.
        """
        values = (self.length, self.bend, self.via, self.diagonal, self.symmetry)
        if (
            any(not math.isfinite(value) or value < 0 for value in values)
            or self.length == 0
        ):
            raise ValueError(
                "Weights must be finite and nonnegative, with positive length weight"
            )


@dataclass(frozen=True)
class Route:
    """A route found by a search.

    Inputs:
        segments: Track segments in order from start to end.
        vias: New vias the route needs.
        reused_vias: Existing same-net vias the route passes through.
        length_mm: Track length in millimetres.
        bends: Number of bends.
        cost: Total weighted cost.
        expanded: Search states expanded to find it.
        search_truncated: True when a limit or a shortcut ended the search, so a
            cheaper route may exist.
    """

    segments: tuple[Segment, ...]
    vias: tuple[Via, ...]
    reused_vias: tuple[Via, ...]
    length_mm: float
    bends: int
    cost: float
    expanded: int
    search_truncated: bool = False


class SearchBudgetExceeded(RuntimeError):
    """A shared search budget was exhausted."""


class SearchLimitReached(RuntimeError):
    """The search was stopped at its configured expansion limit."""

    def __init__(self, message: str, *, expanded: int = 0) -> None:
        """Store the message and the work done before the limit.

        Inputs:
            message: Description of the limit.
            expanded: Search states expanded before the stop.
        """
        super().__init__(message)
        self.expanded = expanded


class NoGridRoute(RuntimeError):
    """No route exists in the supplied discrete grid and obstacle model."""

    def __init__(self, message: str, *, expanded: int = 0) -> None:
        """Store the message and the work done before the search ended.

        Inputs:
            message: Description of the failure.
            expanded: Search states expanded before the stop.
        """
        super().__init__(message)
        self.expanded = expanded
