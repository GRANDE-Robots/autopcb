"""open_ends.py: find where an open connection of a KiCad check is on its board.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from itertools import product


class OpenEnds:
    """Finds the two nearest places that an open connection would join."""

    def __init__(self, board):
        """List the copper of a pcbnew board that has a place of its own."""
        self.items = {
            item.m_Uuid.AsString(): item
            for item in (*board.GetPads(), *board.GetTracks(), *board.GetDrawings())
        }

    def __call__(self, ends: list[dict]) -> tuple | None:
        """Locate a connection.

        Inputs:
            ends: its two ends as KiCad's DRC report lists them.
        Outputs:
            Both places as pcbnew vectors, and the net. The places coincide when an end
            is a zone, which has no place of its own. None when neither end has one.
        """
        import pcbnew

        found = [self.items[e["uuid"]] for e in ends if e["uuid"] in self.items]
        if not found:
            return None
        places = [
            (item.GetStart(), item.GetEnd())
            if isinstance(item, pcbnew.PCB_TRACK)
            and not isinstance(item, pcbnew.PCB_VIA)
            else (item.GetPosition(),)
            for item in found
        ]
        start, end = min(
            product(places[0], places[-1]),
            key=lambda pair: (pair[0] - pair[1]).EuclideanNorm(),
        )
        return start, end, found[0].GetNetname()
