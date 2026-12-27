"""cut_pours.py: show what new copper leaves of the pours on a saved board.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from pcb.net_routing.native import load_board


class CutPours:
    """Reads a saved board with its pours as new copper leaves them."""

    def __call__(self, saved: Path, copper: Iterable):
        """Fill the pours around the new copper and take it off again.

        Inputs:
            saved: the board without the new copper, beside its project file.
            copper: the new tracks and vias, on any board.
        Outputs:
            A native board, on which the pieces of a pour join only what they touch.
        """
        board = load_board(saved)
        placed = [self.place(item, board) for item in copper]
        self.fill(board)
        for item in placed:
            board.Delete(item)
        board.GetConnectivity().Build(board)
        return board

    def between(self, saved: Path, candidate: Path):
        """The same for the copper that a candidate of the board has on top of it."""
        known = {item.m_Uuid.AsString() for item in load_board(saved).GetTracks()}
        # The new copper belongs to this board, which has to outlive its use.
        board = load_board(candidate)
        new = [i for i in board.GetTracks() if i.m_Uuid.AsString() not in known]
        return self(saved, new)

    @staticmethod
    def place(item, board):
        """Add a copy of a track or via to a board and return it."""
        copy = item.Duplicate()
        copy.SetNet(board.FindNet(item.GetNetname()))
        board.Add(copy)
        return copy

    @staticmethod
    def fill(board) -> None:
        """Fill the pours of a board around its copper and connect both."""
        import pcbnew

        board.GetConnectivity().Build(board)
        if not pcbnew.ZONE_FILLER(board).Fill(board.Zones()):
            raise RuntimeError("KiCad could not refill temporary copper zones")
        board.GetConnectivity().Build(board)


cut_pours = CutPours()
