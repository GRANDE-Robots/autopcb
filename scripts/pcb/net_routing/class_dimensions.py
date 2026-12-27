"""class_dimensions.py: give each net of a routing policy the dimensions of its KiCad net
class.

A policy may leave out the track width, the clearance or the via. The board's net classes
then supply them, so a run follows the widths the designer set in KiCad.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar

from core.pcb_io import net_classes
from pcb.net_routing.isolation import run_native


class ClassDimensions:
    """Completes a policy with the dimensions of a board's net classes."""

    KEYS: ClassVar = ("width_mm", "clearance_mm", "via")

    @classmethod
    def missing(cls, policy: dict) -> tuple[str, ...]:
        """The dimensions that the policy's ``route`` section leaves out."""
        return tuple(key for key in cls.KEYS if key not in policy.get("route", {}))

    def __call__(self, policy: dict, board) -> dict:
        """Complete a routing policy.

        Inputs:
            policy: routing policy.
            board: loaded board of the policy's project.
        Outputs:
            The policy with a ``route`` section that holds the missing dimensions of the
            Default class, and with a ``net_overrides`` entry for every net whose class
            differs from it. Values the policy states are kept.
        """
        missing = self.missing(policy)
        if not missing:
            return policy
        default = self._dimensions(board, net_classes(board)["Default"], missing)
        overrides = dict(policy.get("net_overrides", {}))
        for name, net in board.GetNetsByName().items():
            values = self._dimensions(board, net.GetNetClassSlow(), missing)
            if str(name) and values != default:
                overrides[str(name)] = {**values, **overrides.get(str(name), {})}
        return {
            **policy,
            "route": {**default, **policy.get("route", {})},
            "net_overrides": overrides,
        }

    @staticmethod
    def _dimensions(board, netclass, names: tuple[str, ...]) -> dict:
        """Read dimensions of a net class, raised to the board's minima.

        Inputs:
            board: loaded board.
            netclass: KiCad net class with a value for every dimension.
            names: dimensions to return.
        Outputs:
            The named dimensions in mm, as in a ``route`` section.
        """
        limits = board.GetDesignSettings()
        size, drill = ClassDimensions.via(limits, netclass)
        values = {
            "width_mm": max(netclass.GetTrackWidth(), limits.m_TrackMinWidth) / 1e6,
            "clearance_mm": max(netclass.GetClearance(), limits.m_MinClearance) / 1e6,
            "via": {"size_mm": size / 1e6, "drill_mm": drill / 1e6},
        }
        return {name: values[name] for name in names}

    @staticmethod
    def via(limits, netclass) -> tuple[int, int]:
        """The diameters of a net class's via and of its hole in nm.

        Inputs:
            limits: the board's design settings, whose minima they are raised to.
            netclass: as for ``_dimensions``.
        """
        drill = max(netclass.GetViaDrill(), limits.m_MinThroughDrill)
        ring = drill + 2 * limits.m_ViasMinAnnularWidth
        return max(netclass.GetViaDiameter(), limits.m_ViasMinSize, ring), drill

    @staticmethod
    def pair_gap(board, pair: tuple[str, str]) -> tuple[int, int]:
        """The gap between two tracks of a pair and the clearance of its nets, in nm.

        Inputs:
            board: loaded board.
            pair: the names of the two nets.
        """
        least = board.GetDesignSettings().m_MinClearance
        classes = [board.FindNet(name).GetNetClassSlow() for name in pair]
        clearance = max(least, *(one.GetClearance() for one in classes))
        # A class without a gap has that of Default, and -1 when that has none either.
        gap = max(one.GetDiffPairGap() for one in classes)
        gap = max(least, gap if gap > 0 else clearance)
        # KiCad allows a gap below the clearance only between nets that it pairs itself.
        mate = board.DpCoupledNet(board.FindNet(pair[0]))
        if mate is None or mate.GetNetname() != pair[1]:
            gap = max(gap, clearance)
        return gap, clearance


class_dimensions = ClassDimensions()


class BoardPolicy:
    """Completes a policy with the net classes of a board file."""

    def __call__(self, policy: dict, board: Path) -> dict:
        """Complete a routing policy in a separate KiCad process.

        Inputs:
            policy: routing policy.
            board: board file beside its project file.
        Outputs:
            The policy as ``ClassDimensions`` returns it.
        """
        if not ClassDimensions.missing(policy):
            return policy
        return run_native(self._complete, policy, board)

    @staticmethod
    def _complete(policy: dict, board: Path) -> dict:
        """Load the board and complete the policy."""
        import pcbnew

        return class_dimensions(policy, pcbnew.LoadBoard(str(board)))


board_policy = BoardPolicy()
