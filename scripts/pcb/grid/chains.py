"""chains.py: judge the turns of whole track chains, as the saved-board style check
does.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from typing import Iterable
from pcb.grid.copper import Segment
from pcb.grid.headings import is_staircase_triplet
from pcb.grid.headings import is_standard_dogleg
from pcb.grid.headings import staircase_history
from pcb.grid.points import Point


class ChainRules:
    """The turn and staircase rules of a grid router's track chains."""

    @classmethod
    def _runs(cls, segments: Iterable[Segment]) -> list[Segment]:
        """Merge connected collinear pieces into directional runs."""
        merged: list[Segment] = []
        for segment in segments:
            direction = cls._direction(segment.start, segment.end)
            if (
                merged
                and merged[-1].layer == segment.layer
                and merged[-1].end == segment.start
                and cls._direction(merged[-1].start, merged[-1].end) == direction
            ):
                merged[-1] = Segment(merged[-1].start, segment.end, segment.layer)
            else:
                merged.append(segment)
        return merged

    @classmethod
    def staircase_windows(
        cls, segments: list[Segment]
    ) -> tuple[tuple[Segment, Segment, Segment], ...]:
        """Find local staircase windows after merging collinear chain pieces."""
        merged = cls._runs(segments)
        windows = []
        for index, (first, middle, last) in enumerate(
            zip(merged, merged[1:], merged[2:])
        ):
            if not (
                first.layer == middle.layer == last.layer
                and first.end == middle.start
                and middle.end == last.start
            ):
                continue
            directions = [cls._direction(s.start, s.end) for s in (first, middle, last)]
            if is_staircase_triplet(*directions):
                context = merged[index - 1 : index + 4] if index else []
                if (
                    len(context) == 5
                    and len({s.layer for s in context}) == 1
                    and all(a.end == b.start for a, b in zip(context, context[1:]))
                    and is_standard_dogleg(
                        cls._direction(s.start, s.end) for s in context
                    )
                ):
                    continue
                windows.append((first, middle, last))
        return tuple(windows)

    @classmethod
    def staircase_count(cls, segments: list[Segment]) -> int:
        """Count overlapping staircase windows in an oriented segment chain."""
        return len(cls.staircase_windows(segments))

    @classmethod
    def _has_staircase(cls, segments: list[Segment]) -> bool:
        """Reject candidate chains containing any staircase window."""
        return cls.staircase_count(segments) > 0

    def _staircase_off_pads(self, segments: Iterable[Segment]) -> bool:
        """Whether any chain of the segments forms a staircase.

        Each track chain between same-net pad copper is judged on its own, as the
        saved-board style check does.
        """
        chain: list[Segment] = []
        for segment in self._runs(segments):
            if chain and self.pad_copper.holds(segment.start, segment.layer):
                if self._has_staircase(chain):
                    return True
                chain = []
            chain.append(segment)
        return self._has_staircase(chain)

    def _illegal_turn(self, turn: int, at: Point, layer: str) -> bool:
        """Reversals are never legal; inside same-net pad copper any other turn is."""
        return (
            turn == 4
            or not self.pad_copper.holds(at, layer)
            and (turn in {2, 6} or (self.gentle_turns and turn in {3, 5}))
        )

    def _chain_at_start(self, start: Point, layer: str) -> tuple[int, int]:
        """Memory and heading of the staircase chain that a route from a point joins."""
        if not self.forbid_staircase:
            return staircase_history.CLOSED, -1
        if self.initial_chain is not None:
            return self.initial_chain
        if self.pad_copper.holds(start, layer):
            return staircase_history.CLOSED, -1
        return staircase_history.OPEN, -1

    def _chain_after(self, escape: list[Point], layer: str) -> tuple[int, int] | None:
        """The chain at the end of an endpoint's escape to the grid.

        Inputs:
            escape: points of the escape, from the endpoint to a grid vertex.
            layer: the endpoint's layer.
        Outputs:
            Memory and heading, or None when the escape itself completes a staircase.
        """
        memory, heading = self._chain_at_start(escape[0], layer)
        for first, last in zip(escape, escape[1:]) if self.forbid_staircase else ():
            following = self._direction(first, last)
            memory = staircase_history(
                memory, heading, following, self.pad_copper.holds(first, layer)
            )
            if memory is None:
                return None
            heading = following
        return memory, heading
