"""culprits.py: find the nets whose new copper makes a round fail the native checks.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
import math
from pathlib import Path

from pcb.net_routing.native import load_board
from pcb.route_validation import _broken_existing_connections


class PassingNets:
    """Finds nets of a rejected round that pass a check together, by halving it."""

    CHECKS = 24

    def __call__(
        self,
        names: tuple[str, ...],
        check: Callable[[tuple[str, ...]], dict | None],
        most: float = CHECKS,
    ) -> tuple[tuple[str, ...], dict | None]:
        """Add groups of nets to those that passed; halve each group that fails.

        Inputs:
            names: the nets that failed together, in routing order.
            check: returns the evidence for a group of nets, or None when it fails.
            most: number of checks after which a net whose group is still open is left
                out.
        Outputs:
            The nets that passed together and the evidence for them.
        """
        kept: tuple[str, ...] = ()
        evidence = None
        failed = {frozenset(names)}
        pending = self._halves(names)
        checks = 0
        while pending and checks < most:
            group = pending.pop(0)
            trial = (*kept, *group)
            answer = None
            if frozenset(trial) not in failed:
                answer = check(trial)
                checks += 1
            if answer is not None:
                kept, evidence = trial, answer
                continue
            failed.add(frozenset(trial))
            pending[:0] = self._halves(group)
        return kept, evidence

    @staticmethod
    def _halves(group: tuple[str, ...]) -> list[tuple[str, ...]]:
        """The two halves of a group; none for a single net."""
        middle = len(group) // 2
        return [group[:middle], group[middle:]] if middle else []


passing_nets = PassingNets()


class Culprits:
    """Names the nets of a round that a failed native check points at."""

    def __init__(
        self, original: Path, candidate: Path, mended: frozenset[str] = frozenset()
    ):
        """Load the boards.

        Inputs:
            original: the board the round started from, beside its project file.
            candidate: that board with the new copper of every net.
            mended: UUIDs of the new tracks and vias that join the pieces of pours. They
                belong to no net of the round and stay in every test.
        """
        self.original = load_board(original, refill_zones=True)
        # A second copy receives the copper of the nets under test.
        self.board = load_board(original)
        self.poured = {
            layer
            for zone in self.board.Zones()
            if not zone.GetIsRuleArea()
            for layer in zone.GetLayerSet().CuStack()
        }
        known = {item.m_Uuid.AsString() for item in self.original.GetTracks()}
        self.source = load_board(candidate)
        self.copper = defaultdict(list)
        self.nets = {}
        for item in self.source.GetTracks():
            identifier = item.m_Uuid.AsString()
            if identifier in mended:
                self._place(item)
            elif identifier not in known:
                self.copper[item.GetNetname()].append(item)
                self.nets[identifier] = item.GetNetname()
        self.placed = {}

    def _place(self, item):
        """Add a copy of a track or via to the board under test and return it."""
        copy = item.Duplicate()
        copy.SetNet(self.board.FindNet(item.GetNetname()))
        self.board.Add(copy)
        return copy

    def __call__(self, names: tuple[str, ...], evidence: dict) -> set[str]:
        """Find the nets whose new copper breaks a rule.

        Inputs:
            names: the nets that were checked, in routing order.
            evidence: what the native validation found.
        Outputs:
            For each finding on new copper, the net routed last; for each pad short of
            thermal spokes, the nearest net on a poured layer; and the nets with style
            issues. Empty when the findings point at none.
        """
        found = set(evidence["new_style_nets"])
        for violation in evidence["new_violations"]:
            nets = {self.nets.get(item.get("uuid")) for item in violation["items"]}
            nets.intersection_update(names)
            if not nets and violation["type"] == "starved_thermal":
                nets = self._nearest(violation["items"], names)
            if nets:
                found.add(max(nets, key=names.index))
        return found.intersection(names)

    def _nearest(self, items: list[dict], names: tuple[str, ...]) -> set[str]:
        """The net whose new copper on a poured layer is nearest to a pad of another."""
        import pcbnew

        listed = {item.get("uuid") for item in items}
        nearest = {
            pcbnew.SEG(track.GetStart(), track.GetEnd()).Distance(
                pad.GetPosition()
            ): name
            for pad in self.original.GetPads()
            if pad.m_Uuid.AsString() in listed
            for name in names
            if name != pad.GetNetname()
            for track in self._on_pours(name)
        }
        return {nearest[min(nearest)]} if nearest else set()

    def _on_pours(self, name: str) -> list:
        """The new tracks and vias of a net on layers with a pour."""
        return [
            item
            for item in self.copper[name]
            if any(item.IsOnLayer(layer) for layer in self.poured)
        ]

    def cutting(self, names: tuple[str, ...]) -> set[str]:
        """The nets that have to go for every pour to join what it joined before."""
        suspects = tuple(name for name in names if self._on_pours(name))
        if not self._cut(suspects):
            return set()
        kept, _ = passing_nets(
            suspects, lambda group: None if self._cut(group) else {}, math.inf
        )
        return set(suspects).difference(kept)

    def _cut(self, names: tuple[str, ...]) -> bool:
        """Whether the new copper of some nets separates copper that was joined."""
        import pcbnew

        for name in [name for name in self.placed if name not in names]:
            for item in self.placed.pop(name):
                self.board.Delete(item)
        for name in names:
            if name not in self.placed:
                self.placed[name] = [self._place(item) for item in self.copper[name]]
        self.board.GetConnectivity().Build(self.board)
        if not pcbnew.ZONE_FILLER(self.board).Fill(self.board.Zones()):
            raise RuntimeError("KiCad could not refill temporary copper zones")
        self.board.GetConnectivity().Build(self.board)
        return bool(_broken_existing_connections(self.original, self.board, set()))
