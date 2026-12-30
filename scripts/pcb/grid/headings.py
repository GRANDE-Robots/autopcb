"""headings.py: the eight octilinear headings and the turn sequences a track may take.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from typing import Iterable


DIRECTIONS = ((1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1), (0, -1), (1, -1))


class StaircaseTriplet:
    """Recognizes the heading triple that forms a staircase."""

    def __call__(self, first: int, middle: int, last: int) -> bool:
        """Match diagonal, cardinal, then the same diagonal direction."""
        return first == last and first % 2 == 1 and middle % 2 == 0


is_staircase_triplet = StaircaseTriplet()


class StandardDogleg:
    """Recognizes the heading sequence of an allowed two-chamfer dogleg."""

    def __call__(self, directions: Iterable[int]) -> bool:
        """Recognize two 45-degree chamfers around one perpendicular cardinal run."""
        directions = tuple(directions)
        if len(directions) != 5:
            return False
        first, diagonal, middle, other_diagonal, last = directions
        return (
            first == last
            and diagonal == other_diagonal
            and first % 2 == middle % 2 == 0
            and diagonal % 2 == 1
            and (first - middle) % 8 in {2, 6}
            and (diagonal - first) % 8 in {1, 7}
            and (diagonal - middle) % 8 in {1, 7}
        )


is_standard_dogleg = StandardDogleg()


class StaircaseHistory:
    """Tracks the earlier runs of a search path to refuse a staircase as it forms.

    A chain is closed when its first run is known: it began on same-net pad or via
    copper and has touched no other same-net copper since. Its runs are then the whole
    chain that the check of the finished route sees. A memory of -1 or a nonnegative
    code is a closed chain; a memory of -2 or less is an open one.
    """

    CLOSED = -1
    OPEN = -2

    @staticmethod
    def _runs(memory: int) -> tuple[bool, list[int]]:
        """Split a memory into its open flag and its run headings, oldest first."""
        opened = memory <= -2
        value = -memory - 2 if opened else max(0, memory)
        history = []
        while value:
            history.append(value % 9 - 1)
            value //= 9
        history.reverse()
        return opened, history

    @staticmethod
    def _code(runs, opened: bool) -> int:
        """Pack run headings, oldest first, into a memory."""
        result = 0
        for direction in runs:
            result = result * 9 + direction + 1
        return -result - 2 if opened else result

    def opened(self, memory: int, current: int) -> int:
        """The same chain once it touches same-net copper of unknown extent.

        A closed chain keeps two runs because a staircase in it always has its dogleg
        entry; opening restores that entry so the exit is still checked.
        """
        opened, history = self._runs(memory)
        if opened:
            return memory
        if len(history) == 2 and is_staircase_triplet(*history, current):
            history = [(2 * current - history[-1]) % 8, *history]
        return self._code(history, True)

    def ends_in_staircase(self, memory: int, current: int) -> bool:
        """Whether a closed chain that stops now ends in a staircase with no exit."""
        opened, history = self._runs(memory)
        return (
            not opened
            and current >= 0
            and len(history) >= 2
            and is_staircase_triplet(*history[-2:], current)
        )

    def follow(self, runs: Iterable[int], closed: bool) -> tuple[int, int]:
        """The memory and heading of a chain after a series of legal runs."""
        memory, current = self.CLOSED if closed else self.OPEN, -1
        for heading in runs:
            memory = self(memory, current, heading)
            if memory is None:
                return self.OPEN, -1
            current = heading
        return memory, current

    def __call__(
        self, memory: int, current: int, following: int, anchored: bool = False
    ) -> int | None:
        """Record a turn, or refuse one that commits the path to a staircase.

        On a closed chain a diagonal/cardinal/diagonal is refused as its last run
        starts unless the run before it makes a standard dogleg possible; its exit must
        then complete that dogleg. On an open chain only a staircase whose entry and
        exit are both known is refused, and the check of the finished route decides the
        rest. A turn inside same-net pad copper ends the chain there. A reversal is
        always refused, because it retraces the copper just laid.

        Inputs:
            memory: the chain before the turn.
            current: heading of the run that ends, or -1 at the start of a chain.
            following: heading of the run that starts.
            anchored: whether the turn lies on same-net pad copper.
        Outputs:
            The memory after the turn, or None when the turn is refused.
        """
        if current < 0 or current == following:
            return memory
        if (following - current) % 8 == 4:
            return None
        opened, history = self._runs(memory)
        if anchored:
            return (
                None
                if len(history) >= 2 and is_staircase_triplet(*history[-2:], current)
                else self.CLOSED
            )
        if opened:
            context = [*history, current, following]
            if (
                len(context) == 5
                and is_staircase_triplet(*context[1:4])
                and not is_standard_dogleg(context)
            ):
                return None
            return self._code((*history, current)[-3:], True)
        if (
            len(history) == 2
            and is_staircase_triplet(*history, current)
            and following != (2 * current - history[-1]) % 8
        ):
            return None
        if (
            history
            and is_staircase_triplet(history[-1], current, following)
            and (
                len(history) == 1
                or not is_standard_dogleg(
                    (history[-2], history[-1], current, following, history[-2])
                )
            )
        ):
            return None
        return self._code((*history, current)[-2:], False)


staircase_history = StaircaseHistory()
