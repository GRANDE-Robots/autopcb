"""take_back.py: take back copper that a run drafted, so that its place can be planned
again.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from dataclasses import dataclass, replace
from pathlib import Path

from core.kicad_campaign import CampaignPlanner
from core.kicad_sexpr import select_direct_children
from pcb.move_scope import moved_parts
from pcb.net_routing.culprits import Culprits
from pcb.net_routing.open_ends import OpenEnds
from pcb.route_optimizer import mm


class NextConnection:
    """Chooses the open connection whose surroundings are planned again next."""

    REACH_MM = 2

    def __init__(self, locate: OpenEnds, blocked: Collection[str]):
        """Name the board and the nets that the run may not route.

        Inputs:
            locate: finds the ends of a connection on the board.
            blocked: net names.
        """
        self.locate, self.blocked = locate, blocked

    def __call__(
        self, open_items: list[list[dict]], tries: dict[str, int]
    ) -> tuple[str, tuple, float] | None:
        """The connection tried least, the shortest first among equals.

        Inputs:
            open_items: the open connections as native checks list them.
            tries: how often each connection was tried, by its key.
        Outputs:
            Its key, its two ends as pcbnew vectors and the reach in mm around them,
            which doubles with each try. None when no connection can be tried.
        """
        choices = []
        for items in open_items:
            place = self.locate(items)
            if place and place[2] not in self.blocked:
                key = " ".join(sorted(item["uuid"] for item in items))
                length = (place[0] - place[1]).EuclideanNorm()
                choices.append(((tries.get(key, 0), length, key), place[:2]))
        if not choices:
            return None
        (count, _length, key), ends = min(choices, key=lambda choice: choice[0])
        return key, ends, self.REACH_MM * 2**count


@dataclass(frozen=True)
class TrimmedDraft:
    """A draft without some of its copper.

    Inputs:
        board: the board file.
        nets: the nets that lost copper, sorted.
        connection: the key of the open connection it was taken back for, if any.
    """

    board: bytes
    nets: tuple[str, ...]
    connection: str | None = None


class DraftedCopper:
    """The copper that a run drafted beside that of the saved board."""

    WHOLE_BOARD_MM = 1000

    def __init__(self, saved: Path, draft: Path):
        """Load both boards.

        Inputs:
            saved: the saved board, beside its project file.
            draft: the board with the drafted copper, in a project folder of its own.
        """
        self.draft, self.text = draft, saved.read_bytes()
        self.copper = Culprits(saved, draft, cut=True)

    def without(self, places: Iterable, reach: float) -> TrimmedDraft | None:
        """The draft without its branches near some places.

        Branches that lead nowhere without them go too. A saved track that only they
        divided is whole again.

        Inputs:
            places: pcbnew vectors.
            reach: distance in mm around the box that spans the places. It doubles
                until it meets drafted copper. From 1 m on it takes in all of it.
        Outputs:
            None without drafted copper, or when the draft moved a part or replaced
            saved copper: what it would leave is not known then.
        """
        copper, places = self.copper, list(places)
        if (
            not copper.splits
            or not copper.branches
            or moved_parts(self.text, self.draft.read_bytes())
        ):
            return None
        while not (near := self._near(places, reach)):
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
            for track in select_direct_children(
                self.text.decode("utf-8-sig"), "segment"
            )
            if any(f'"{uuid}"' in track for uuid in gone)
        ]
        plan = CampaignPlanner(self.draft.parent).plan(
            "pcb", [*changes, *redrawn, *restored]
        )
        return TrimmedDraft(plan.after, tuple(sorted(nets)))

    def _near(self, places: list, reach: float) -> set:
        """The branches with a track or via that reaches into the box of some places."""
        import pcbnew

        if reach >= self.WHOLE_BOARD_MM:
            return set(self.copper.branches)
        columns, rows = zip(*((place.x, place.y) for place in places))
        low, high = (pcbnew.VECTOR2I(pick(columns), pick(rows)) for pick in (min, max))
        box = pcbnew.BOX2I(low, high - low)
        box.Inflate(mm(reach))
        copper = self.copper.copper
        return {
            branch
            for branch in self.copper.branches
            if any(copper[uuid].HitTest(box, False) for uuid in branch.items)
        }


class TakeBack:
    """Takes the drafted copper around an open connection back, in a worker process."""

    def __call__(
        self,
        saved: Path,
        draft: Path,
        open_items: list[list[dict]],
        tries: dict[str, int],
        blocked: Collection[str],
    ) -> TrimmedDraft | None:
        """Choose the connection and trim the draft: see NextConnection and
        DraftedCopper for the inputs. None when there is nothing to take back."""
        copper = DraftedCopper(saved, draft)
        choice = NextConnection(OpenEnds(copper.copper.source), blocked)(
            open_items, tries
        )
        if choice is None:
            return None
        connection, ends, reach = choice
        trimmed = copper.without(ends, reach)
        return trimmed and replace(trimmed, connection=connection)


take_back = TakeBack()
