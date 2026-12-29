"""take_back.py: take back copper that a run drafted, so that its place can be planned
again.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator
from dataclasses import dataclass
from hashlib import sha256
from heapq import heapify, heappop, heapreplace
from pathlib import Path

from core.compat import strict_zip
from core.kicad_campaign import CampaignPlanner
from core.kicad_sexpr import select_direct_children
from pcb.move_scope import moved_parts
from pcb.net_routing.branches import Branch
from pcb.net_routing.culprits import Culprits
from pcb.net_routing.open_ends import OpenEnds
from pcb.net_routing.recovery import RecoveryPolicy
from pcb.route_native import native_zones
from pcb.route_optimizer import mm


class TakeBackTurns:
    """Shares the rounds of a run between ordinary ones and those that take drafted
    copper back.

    A kind of round goes on while it helps. One that brings nothing gives the turn to
    the other kind, and so does an ordinary one whose searches were all tried before.
    """

    FAILURES = 3

    @staticmethod
    def begin(single: bool, recovery: RecoveryPolicy) -> dict | None:
        """The turns of a run whose copper no round has taken back yet, as its state
        keeps them.

        Inputs:
            single: whether the run searches one net at a time.
            recovery: the limits of the run.
        Outputs:
            None when no round takes copper back, since these plan the whole board and
            replace copper.
        """
        if single or not recovery.rip_up_candidates:
            return None
        return {"next": False, "failed": 0, "tries": {}, "seen": []}

    def __init__(self, state: dict):
        """Read the turns of a run.

        Inputs:
            state: the state of the run. Its turns change in place.
        """
        self.state, self._turns = state, state.get("take_back")

    @property
    def tries(self) -> dict[str, int]:
        """How often the copper around each open connection was taken back."""
        return self._turns["tries"]

    @property
    def seen(self) -> list[str]:
        """Digests of the copper that was taken back from the retained preview."""
        return self._turns["seen"]

    def due(self) -> bool:
        """Whether the next round takes copper back.

        The rounds that plan the whole board come first. An empty queue holds no other
        round that could have the turn. The copper of a preview that a cleanup command
        changed stays.
        """
        state = self.state
        return bool(
            self._turns
            and (self._turns["next"] or not state["queue"])
            and self._turns["failed"] < self.FAILURES
            and state["best_preview_opens"]
            and state["accepted_preview_batches"]
            and "external_provenance" not in state
            and not any("joint" in r for round_ in state["queue"] for r in round_)
        )

    def helped(self, taken: bool) -> None:
        """Go on after a round that improved the preview.

        Inputs:
            taken: whether the round took copper back.
        """
        if self._turns:
            self._turns.update(next=taken, failed=0, seen=[])

    def failed(self, taken: bool) -> None:
        """Change turns after a round that brought nothing.

        Inputs:
            taken: whether the round took copper back.
        """
        if self._turns:
            self._turns["next"] = not taken
            self._turns["failed"] += taken

    def tried(self, connection: str, tries: int, digest: str) -> None:
        """Note what a round took back, and for which open connection."""
        self.tries[connection] = tries
        self.seen.append(digest)

    def exhausted(self) -> None:
        """Take no more copper back until the preview improves or a sweep begins."""
        self._turns["failed"] = self.FAILURES

    def renew(self) -> None:
        """Allow as many failures again, for a new sweep of the open nets."""
        if self._turns:
            self._turns["failed"] = 0


class NextConnection:
    """Orders the open connections whose surroundings may be planned again."""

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
    ) -> Iterator[tuple[str, tuple, float, int]]:
        """The choices, the connection tried least first and then the shortest.

        Inputs:
            open_items: the open connections as native checks list them.
            tries: how often each connection was tried, by its key.
        Outputs:
            For each choice the key of the connection, its two ends as pcbnew vectors,
            the reach in mm around them and how often it is tried then. The reach
            doubles with each try, until it takes in the whole board.
        """
        ends = {}
        for items in open_items:
            place = self.locate(items)
            if place and place[2] not in self.blocked:
                ends[" ".join(sorted(item["uuid"] for item in items))] = place[:2]
        choices = [
            (tries.get(key, 0), (start - end).EuclideanNorm(), key)
            for key, (start, end) in ends.items()
        ]
        heapify(choices)
        while choices:
            count, length, key = choices[0]
            reach = self.REACH_MM * 2**count
            if reach < DraftedCopper.WHOLE_BOARD_MM:
                heapreplace(choices, (count + 1, length, key))
            else:
                heappop(choices)
            yield key, ends[key], reach, count + 1


@dataclass(frozen=True)
class TrimmedDraft:
    """A draft without some of its copper.

    Inputs:
        board: the board file.
        nets: the nets that lost copper, sorted.
        beside: the nets with an open end near that connection or between two zones,
            sorted.
        connection: the key of the open connection that it was taken back for.
        tries: how often that connection has been tried with this one.
        digest: names the copper that is left and the nets above.
    """

    board: bytes
    nets: tuple[str, ...]
    beside: tuple[str, ...]
    connection: str
    tries: int
    digest: str


class DraftedCopper:
    """The copper that a run drafted beside that of the saved board."""

    WHOLE_BOARD_MM = 1000

    def __init__(self, saved: Path, draft: Path, fixed: Collection[str]):
        """Load both boards.

        Inputs:
            saved: the saved board, beside its project file.
            draft: the board with the drafted copper, in a project folder of its own.
            fixed: names of nets whose drafted copper stays.
        """
        self.draft, self.text = draft, saved.read_bytes()
        self.copper = Culprits(saved, draft, cut=True)
        self.branches = [b for b in self.copper.branches if b.net not in fixed]

    def known(self) -> bool:
        """Whether there is copper to take back, and the board without it is known: the
        draft moved no part and replaced no saved copper."""
        return bool(
            self.copper.splits
            and self.branches
            and not moved_parts(self.text, self.draft.read_bytes())
        )

    def around(self, places: Iterable, reach: float):
        """A box around some places that drafted copper reaches into.

        Inputs:
            places: pcbnew vectors.
            reach: distance in mm around the box that spans the places. It doubles
                until it meets drafted copper.
        Outputs:
            A pcbnew box, or None for the whole board, from 1 m on.
        """
        import pcbnew

        columns, rows = zip(*((place.x, place.y) for place in places))
        low, high = (pcbnew.VECTOR2I(pick(columns), pick(rows)) for pick in (min, max))
        while reach < self.WHOLE_BOARD_MM:
            box = pcbnew.BOX2I(low, high - low)
            box.Inflate(mm(reach))
            if self._reaching(box):
                return box
            reach *= 2
        return None

    def outside(self, box) -> tuple[Branch, ...]:
        """The branches that stay when those that reach into a box go.

        Branches that lead nowhere without them go too.

        Inputs:
            box: as from ``around``.
        """
        return self.copper.joining(self.copper.branches, self._reaching(box))

    def only(self, kept: tuple[Branch, ...]) -> tuple[bytes, tuple[str, ...]]:
        """The draft with only some of its branches.

        A saved track that only the others divided is whole again.

        Outputs:
            The board file and the nets that lose copper, sorted.
        """
        copper = self.copper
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
        return plan.after, tuple(sorted(nets))

    def _reaching(self, box) -> set[Branch]:
        """The branches with a track or via that reaches into a box, or all for None.

        Those of the fixed nets are left out.
        """
        copper = self.copper.copper
        return {
            branch
            for branch in self.branches
            if box is None
            or any(copper[uuid].HitTest(box, False) for uuid in branch.items)
        }


class TakeBack:
    """Takes the drafted copper around open connections back, in a worker process."""

    def __call__(
        self,
        saved: Path,
        draft: Path,
        open_items: list[list[dict]],
        tries: dict[str, int],
        seen: Collection[str],
        blocked: Collection[str],
        fixed: Collection[str],
        most: int,
    ) -> tuple[TrimmedDraft, ...]:
        """Take back what no round took back from this draft before.

        Inputs:
            saved, draft, fixed: as for DraftedCopper.
            open_items, tries, blocked: as for NextConnection.
            seen: digests of the trims of this draft that rounds have tried. The same
                copper may go again for a connection whose net was not planned then.
            most: number of trims to make, each of the whole draft.
        Outputs:
            Fewer trims when there is no more to take back.
        """
        copper = DraftedCopper(saved, draft, fixed)
        if not copper.known():
            return ()
        board = copper.copper.source
        locate = OpenEnds(board)
        places = list(map(locate, open_items))
        zones = {z.m_Uuid.AsString(): z.GetNetname() for z in native_zones(board)}
        # A connection of two zones has no place, so it never has a turn of its own.
        parted = {
            net
            for items, place in strict_zip(open_items, places)
            if not place and (net := zones.get(items[0]["uuid"]))
        }
        choices = NextConnection(locate, blocked)
        trims = {}
        for connection, ends, reach, count in choices(open_items, tries):
            box = copper.around(ends, reach)
            kept = copper.outside(box)
            left = sorted(uuid for branch in kept for uuid in branch.items)
            beside = parted.union(
                net
                for start, end, net in filter(None, places)
                if box is None or box.Contains(start) or box.Contains(end)
            )
            beside = tuple(sorted(beside))
            digest = sha256(" ".join((*left, *beside)).encode()).hexdigest()
            if digest not in seen and digest not in trims:
                trims[digest] = TrimmedDraft(
                    *copper.only(kept), beside, connection, count, digest
                )
            if len(trims) == most:
                break
        return tuple(trims.values())


take_back = TakeBack()
