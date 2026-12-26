"""culprits.py: find the new copper that makes a round fail the native checks.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
import math
from pathlib import Path

from core.pcb_io import copper_width
from pcb.net_routing.branches import Branch, NetBranches, NewTrack, NewVia, Place
from pcb.net_routing.mend import added
from pcb.net_routing.native import load_board
from pcb.route_cli import campaign_changes
from pcb.route_optimizer import Point, Route, Segment
from pcb.route_validation import RouteContract, _broken_existing_connections


class PassingNets:
    """Finds nets or branches that pass a check together, by halving their group."""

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


class SavedIslands:
    """The islands that the saved copper of a net forms, pours included."""

    # Spokes end on the edge of their pad, up to the rounding of curves.
    TOUCHING = 1000

    def __init__(self, board, net: str):
        """Read the islands.

        Inputs:
            board: the saved board with its zones filled and its connectivity built.
            net: net name.
        """
        import pcbnew

        self._point, self.board = pcbnew.VECTOR2I, board
        self._items = {
            item.m_Uuid.AsString(): item
            for item in (*board.GetPads(), *board.GetTracks())
            if item.GetNetname() == net
        }
        self._islands = {}
        for uuid, item in self._items.items():
            if uuid not in self._islands:
                # The connected copper includes the zones, which name no island.
                joined = board.GetConnectivity().GetConnectedItems(item)
                linked = {uuid, *(other.m_Uuid.AsString() for other in joined)}
                linked.intersection_update(self._items)
                self._islands.update(dict.fromkeys(linked, min(linked)))
        self._pours = [
            (layer, pcbnew.SHAPE_POLY_SET(fill.Outline(index)))
            for zone in board.Zones()
            if zone.GetNetname() == net and not zone.GetIsRuleArea()
            for layer in zone.GetLayerSet().CuStack()
            for fill in (zone.GetFilledPolysList(layer),)
            for index in range(fill.OutlineCount())
        ]

    def _touches(self, item, layer: int, piece) -> bool:
        """Whether a pad, track or via touches a piece of a filled zone."""
        import pcbnew

        if isinstance(item, pcbnew.PAD):
            shape = item.GetEffectivePolygon(layer, pcbnew.ERROR_INSIDE)
            return shape.Collide(piece, self.TOUCHING)
        return piece.Collide(
            pcbnew.SEG(item.GetStart(), item.GetEnd()), copper_width(item) // 2
        )

    def __call__(self, place: Place) -> str | None:
        """The island at a place, named by one of its pads or tracks; None beside it."""
        layer, at = self.board.GetLayerID(place[2]), self._point(*place[:2])
        for uuid, item in self._items.items():
            if item.IsOnLayer(layer) and item.HitTest(at):
                return self._islands[uuid]
        return next(
            (
                self._islands[uuid]
                for on, piece in self._pours
                if on == layer and piece.Contains(at)
                for uuid, item in self._items.items()
                if item.IsOnLayer(layer) and self._touches(item, layer, piece)
            ),
            None,
        )

    def site(self, island: str) -> tuple[Point, str]:
        """A point on the pad or track that names an island, and its copper layer."""
        item = self._items[island]
        at = item.GetPosition()
        layer = next(iter(item.GetLayerSet().CuStack()))
        return Point(int(at.x), int(at.y)), self.board.GetStandardLayerName(layer)


class Culprits:
    """Names the new copper of a round that a failed native check points at.

    ``branches`` holds the copper that may be left out, in routing order. ``splits``
    tells whether the round removes saved tracks only to put their pieces in their
    place; the search needs that.
    """

    def __init__(self, original: Path, candidate: Path, names: tuple[str, ...]):
        """Load the boards.

        Inputs:
            original: the board the round started from, beside its project file.
            candidate: that board with the new copper of every net.
            names: the nets with new copper, in routing order.
        """
        import pcbnew

        self.original = load_board(original, refill_zones=True)
        # A second copy receives the copper under test.
        self.board = load_board(original)
        self.poured = {
            layer
            for zone in self.board.Zones()
            if not zone.GetIsRuleArea()
            for layer in zone.GetLayerSet().CuStack()
        }
        self.source = load_board(candidate)
        known = {item.m_Uuid.AsString(): item for item in self.original.GetTracks()}
        present = {item.m_Uuid.AsString(): item for item in self.source.GetTracks()}
        gone = {uuid: item for uuid, item in known.items() if uuid not in present}
        self.copper, self._pieces = {}, {uuid: [] for uuid in gone}
        for uuid, item in present.items():
            if uuid not in known:
                split = next((u for u in gone if self._piece(item, gone[u])), None)
                if split is None:
                    self.copper[uuid] = item
                else:
                    self._pieces[split].append(item)
        self.splits = all(
            track.Type() != pcbnew.PCB_VIA_T
            and math.isclose(
                track.GetLength(),
                sum(piece.GetLength() for piece in self._pieces[uuid]),
                rel_tol=1e-6,
            )
            for uuid, track in gone.items()
        )
        self.islands = {name: SavedIslands(self.original, name) for name in names}
        self.nets = {name: self._divided(name) for name in names}
        self.branches = tuple(b for net in self.nets.values() for b in net.branches)
        self._holding = defaultdict(set)
        for branch in self.branches:
            for uuid in branch.items:
                self._holding[uuid].add(branch)
        self.placed = {}
        self._ends, self._straight = set(), {}

    @staticmethod
    def _piece(item, track) -> bool:
        """Whether a new track lies on a removed one."""
        import pcbnew

        if pcbnew.PCB_VIA_T in (item.Type(), track.Type()):
            return False
        line = pcbnew.SEG(track.GetStart(), track.GetEnd())
        return (
            item.GetNetname() == track.GetNetname()
            and item.GetLayer() == track.GetLayer()
            and all(line.Distance(end) <= 1 for end in (item.GetStart(), item.GetEnd()))
        )

    def _track(self, item) -> NewTrack:
        """A track of the candidate board."""
        start, end = item.GetStart(), item.GetEnd()
        layer = self.source.GetStandardLayerName(item.GetLayer())
        return NewTrack(
            item.m_Uuid.AsString(),
            (int(start.x), int(start.y), layer),
            (int(end.x), int(end.y), layer),
            copper_width(item),
        )

    def _divided(self, name: str) -> NetBranches:
        """The new copper of a net as branches."""
        import pcbnew

        tracks, vias = [], []
        for uuid, item in self.copper.items():
            if item.GetNetname() != name:
                continue
            if item.Type() == pcbnew.PCB_VIA_T:
                at = item.GetPosition()
                layers = map(
                    self.source.GetStandardLayerName, item.GetLayerSet().CuStack()
                )
                vias.append(NewVia(uuid, int(at.x), int(at.y), tuple(layers)))
            else:
                tracks.append(self._track(item))
        return NetBranches(name, tracks, vias, self.islands[name])

    def hold(self, candidate: Path, mended: frozenset[str]) -> None:
        """Keep the new tracks that join the pieces of pours in every further test.

        Inputs:
            candidate: a board with these tracks.
            mended: UUIDs of these tracks and vias.
        """
        board = load_board(candidate)
        for item in board.GetTracks():
            if item.m_Uuid.AsString() in mended:
                self._place(item)
                self._ends.update(
                    (int(end.x), int(end.y), board.GetStandardLayerName(layer))
                    for end in (item.GetStart(), item.GetEnd())
                    for layer in item.GetLayerSet().CuStack()
                )

    def _place(self, item):
        """Add a copy of a track or via to the board under test and return it."""
        copy = item.Duplicate()
        copy.SetNet(self.board.FindNet(item.GetNetname()))
        self.board.Add(copy)
        return copy

    def __call__(self, kept: tuple[Branch, ...], evidence: dict) -> set[Branch]:
        """Find the branches whose copper breaks a rule.

        Inputs:
            kept: the branches that were checked, in routing order.
            evidence: what the native validation found.
        Outputs:
            For each finding on new copper, those with the track or via routed last, and
            for each pad short of thermal spokes, the nearest one on a poured layer.
            Empty when the findings point at none.
        """
        order = {branch: index for index, branch in enumerate(kept)}

        def last(uuids) -> set[Branch]:
            """The branches of the one of some tracks and vias that was routed last."""
            holding = [self._holding[uuid].intersection(kept) for uuid in uuids]
            return max(
                filter(None, holding),
                key=lambda group: max(map(order.get, group)),
                default=set(),
            )

        found = set().union(*map(last, evidence["new_style_tracks"]))
        for violation in evidence["new_violations"]:
            faulty = last(item.get("uuid") for item in violation["items"])
            if not faulty and violation["type"] == "starved_thermal":
                faulty = self._nearest(violation["items"], kept)
            found |= faulty
        return found

    def _nearest(self, items: list[dict], kept: tuple[Branch, ...]) -> set[Branch]:
        """The branch on a poured layer that is nearest to a pad of another net."""
        import pcbnew

        listed = {item.get("uuid") for item in items}
        nearest = {
            pcbnew.SEG(item.GetStart(), item.GetEnd()).Distance(
                pad.GetPosition()
            ): branch
            for pad in self.original.GetPads()
            if pad.m_Uuid.AsString() in listed
            for branch in kept
            if branch.net != pad.GetNetname()
            for item in self._on_pours(branch)
        }
        return {nearest[min(nearest)]} if nearest else set()

    def _on_pours(self, branch: Branch) -> list:
        """The tracks and vias of a branch on layers with a pour."""
        return [
            item
            for item in map(self.copper.get, sorted(branch.items))
            if any(item.IsOnLayer(layer) for layer in self.poured)
        ]

    def cutting(self, kept: tuple[Branch, ...]) -> set[Branch]:
        """The branches that have to go for the others and the pours to join their nets.

        Inputs:
            kept: the branches that may stay, in routing order.
        Outputs:
            Some of those on layers with a pour; none when the others fail on their own.
        """
        suspects = tuple(branch for branch in kept if self._on_pours(branch))
        beside = tuple(branch for branch in kept if branch not in suspects)
        if not self._cut(kept) or self._cut(beside):
            return set()
        stay, _ = passing_nets(
            suspects,
            lambda group: None if self._cut((*beside, *group)) else {},
            math.inf,
        )
        return set(suspects).difference(stay)

    def _cut(self, kept: tuple[Branch, ...]) -> bool:
        """Whether branches part copper that was joined or that they claim to join."""
        import pcbnew

        wanted = {uuid for branch in kept for uuid in branch.items}
        for uuid in self.placed.keys() - wanted:
            self.board.Delete(self.placed.pop(uuid))
        for uuid in sorted(wanted - self.placed.keys()):
            self.placed[uuid] = self._place(self.copper[uuid])
        self.board.GetConnectivity().Build(self.board)
        if not pcbnew.ZONE_FILLER(self.board).Fill(self.board.Zones()):
            raise RuntimeError("KiCad could not refill temporary copper zones")
        self.board.GetConnectivity().Build(self.board)
        if _broken_existing_connections(self.original, self.board, set()):
            return True
        items = {
            item.m_Uuid.AsString(): item
            for item in (*self.board.GetPads(), *self.board.GetTracks())
        }
        joined = self.board.GetConnectivity().GetConnectedItems
        return any(
            other not in {item.m_Uuid.AsString() for item in joined(items[first])}
            for net in self.nets.values()
            for first, other in net.joined(set(kept).intersection(net.branches))
        )

    def straightened(
        self, kept: tuple[Branch, ...], names: set[str]
    ) -> tuple[frozenset[str], tuple[dict, ...]]:
        """Make one track of straight pieces that no longer meet other copper.

        Inputs:
            kept: the branches that stay.
            names: the nets that lose a branch.
        Outputs:
            The UUIDs of the pieces, and of each saved track that needs no split, and
            the changes that add the tracks in the place of the other pieces.
        """
        gone, tracks = set(), []
        for name in sorted(names):
            net = self.nets[name]
            split = {
                uuid: tuple(map(self._track, items))
                for uuid, items in self._pieces.items()
                if items and items[0].GetNetname() == name
            }
            whole = {
                frozenset(piece.uuid for piece in pieces): uuid
                for uuid, pieces in split.items()
            }
            for pieces, *ends in net.straightened(
                set(kept).intersection(net.branches), split.values(), self._ends
            ):
                uuids = frozenset(piece.uuid for piece in pieces)
                gone |= uuids
                if uuids in whole:
                    gone.add(whole[uuids])
                else:
                    tracks.append(self._line(name, uuids, pieces[0].width, *ends))
        return frozenset(gone), tuple(tracks)

    def _line(
        self, name: str, pieces: frozenset[str], width: int, start: Place, end: Place
    ) -> dict:
        """The change that adds one track in the place of its pieces.

        Inputs:
            name: net name.
            pieces: UUIDs of the pieces; the same ones always give the same change.
            width: track width in nm.
            start, end: the ends of the track.
        """
        if pieces not in self._straight:
            line = Segment(Point(*start[:2]), Point(*end[:2]), start[2])
            (change,) = campaign_changes(
                Route((line,), (), (), 0, 0, 0, 0), name, width, 0, 0
            )
            self._straight[pieces] = change
            (uuid,) = added([change])
            self._holding[uuid] = set().union(*(self._holding[u] for u in pieces))
        return self._straight[pieces]

    def joining(
        self, kept: tuple[Branch, ...], dropped: set[Branch]
    ) -> tuple[Branch, ...]:
        """Those of some branches that still join saved copper without the dropped."""
        return tuple(
            branch
            for net in self.nets.values()
            for branch in net.joining(
                b for b in kept if b.net == net.name and b not in dropped
            )
        )

    def contracts(self, name: str, kept: tuple[Branch, ...]) -> list[RouteContract]:
        """The connections that the kept branches of a net make."""
        site = self.islands[name].site
        return [
            RouteContract(name, *site(first), *site(other))
            for first, other in self.nets[name].joined(b for b in kept if b.net == name)
        ]
