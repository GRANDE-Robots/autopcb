"""take_back.py: take back copper that a run drafted, so that its place can be planned
again.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from core.kicad_campaign import CampaignPlanner
from core.kicad_sexpr import select_direct_children
from pcb.move_scope import moved_parts
from pcb.net_routing.culprits import Culprits
from pcb.route_optimizer import mm


class NextConnection:
    """Chooses the open connection whose surroundings are planned again next."""

    REACH_MM = 2

    def __call__(
        self, open_items: list[list[dict]], tries: dict[str, int]
    ) -> tuple[str, list[tuple[float, float]], float] | None:
        """The connection tried least, the shortest first among equals.

        Inputs:
            open_items: the open connections as native checks list them.
            tries: how often each connection was tried, by its key.
        Outputs:
            Its key, the places of its ends in mm and the reach in mm around them,
            which doubles with each try. None when no connection has a place.
        """
        choices = []
        for ends in open_items:
            places = [
                (end["pos"]["x"], end["pos"]["y"]) for end in ends if "pos" in end
            ]
            if places:
                key = " ".join(sorted(end["uuid"] for end in ends))
                length = math.dist(places[0], places[-1])
                choices.append((tries.get(key, 0), length, key, places))
        if not choices:
            return None
        count, _length, key, places = min(choices)
        return key, places, self.REACH_MM * 2**count


next_connection = NextConnection()


@dataclass(frozen=True)
class TrimmedDraft:
    """A draft without some of its copper.

    Inputs:
        board: the board file.
        nets: the nets that lost copper, sorted.
    """

    board: bytes
    nets: tuple[str, ...]


class DraftedCopper:
    """The copper that a run drafted beside that of the saved board."""

    def __init__(self, saved: Path, draft: Path):
        """Name the boards.

        Inputs:
            saved: the saved board, beside its project file.
            draft: the board with the drafted copper, in a project folder of its own.
        """
        self.saved, self.draft = saved, draft

    def without(
        self, places: Iterable[tuple[float, float]], reach: float
    ) -> TrimmedDraft | None:
        """The draft without its branches near some places.

        Branches that lead nowhere without them go too. A saved track that only they
        divided is whole again.

        Inputs:
            places: x and y in mm.
            reach: distance in mm around the box that spans the places. It doubles
                until it meets drafted copper.
        Outputs:
            None without drafted copper, or when the draft moved a part or replaced
            saved copper: what it would leave is not known then.
        """
        saved, draft = self.saved.read_bytes(), self.draft.read_bytes()
        if moved_parts(saved, draft):
            return None
        copper = Culprits(self.saved, self.draft, cut=True)
        if not copper.splits or not copper.branches:
            return None
        places = list(places)
        while not (near := self._near(copper, places, reach)):
            reach *= 2
        kept = copper.joining(copper.branches, near)
        items = {uuid for branch in kept for uuid in branch.items}
        left_out = copper.copper.keys() - items
        nets = {copper.copper[uuid].GetNetname() for uuid in left_out}
        gone, redrawn = copper.redrawn(kept, nets)
        changes = [
            {
                "document": "pcb",
                "target": {
                    "kind": "via" if track.GetClass() == "PCB_VIA" else "segment",
                    "uuid": uuid,
                },
                "op": "remove",
                "path": [],
            }
            for track in copper.source.GetTracks()
            if (uuid := track.m_Uuid.AsString()) in left_out | gone
        ]
        restored = [
            {
                "document": "pcb",
                "target": {"kind": "root"},
                "op": "insert",
                "path": [],
                "expression": track,
            }
            for track in select_direct_children(saved.decode("utf-8-sig"), "segment")
            if any(f'"{uuid}"' in track for uuid in gone)
        ]
        plan = CampaignPlanner(self.draft.parent).plan(
            "pcb", [*changes, *redrawn, *restored]
        )
        return TrimmedDraft(plan.after, tuple(sorted(nets)))

    @staticmethod
    def _near(copper: Culprits, places: list, reach: float) -> set:
        """The branches with a track or via that reaches into the box of some places."""
        import pcbnew

        columns, rows = zip(*places)
        low, high = (
            pcbnew.VECTOR2I(mm(pick(columns)), mm(pick(rows))) for pick in (min, max)
        )
        box = pcbnew.BOX2I(low, high - low)
        box.Inflate(mm(reach))
        return {
            branch
            for branch in copper.branches
            if any(copper.copper[uuid].HitTest(box, False) for uuid in branch.items)
        }


class TakeBack:
    """Takes drafted copper back, as a function that a worker process can run."""

    def __call__(
        self,
        saved: Path,
        draft: Path,
        places: list[tuple[float, float]],
        reach: float,
    ) -> TrimmedDraft | None:
        """See DraftedCopper."""
        return DraftedCopper(saved, draft).without(places, reach)


take_back = TakeBack()
