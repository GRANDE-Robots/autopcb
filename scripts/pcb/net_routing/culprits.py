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
from pcb.net_routing.geometry import on_segment
from pcb.net_routing.mend import added
from pcb.net_routing.native import load_board
from pcb.net_routing.pour_pieces import PourPieces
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

    def __init__(self, board, net: str):
        """Read the islands.

        Inputs:
            board: the saved board with its zones filled and its connectivity built.
            net: net name.
        """
        import pcbnew

        self._point, self.board = pcbnew.VECTOR2I, board
        self._pours = PourPieces(board, net)
        self._items = {item.m_Uuid.AsString(): item for item in self._pours.copper}
        self._islands = {}
        for uuid, item in self._items.items():
            if uuid not in self._islands:
                # The connected copper includes the zones, which name no island.
                joined = board.GetConnectivity().GetConnectedItems(item)
                linked = {uuid, *(other.m_Uuid.AsString() for other in joined)}
                linked.intersection_update(self._items)
                self._islands.update(dict.fromkeys(linked, min(linked)))

    def _found(self, place: Place) -> str | None:
        """The UUID of a pad, track or via at a place, or None."""
        layer, at = self.board.GetLayerID(place[2]), self._point(*place[:2])
        return next(
            (
                uuid
                for uuid, item in self._items.items()
                if item.IsOnLayer(layer) and item.HitTest(at)
            ),
            None,
        )

    def poured(self, place: Place) -> bool:
        """Whether a place of an island is on a pour without a pad, track or via."""
        return self._found(place) is None

    def __call__(self, place: Place) -> str | None:
        """The island at a place, named by one of its pads or tracks; None beside it."""
        if found := self._found(place):
            return self._islands[found]
        layer, at = self.board.GetLayerID(place[2]), self._point(*place[:2])
        touching = next(self._pours.at(layer, at), None)
        return touching and self._islands[touching.m_Uuid.AsString()]

    def piece(self, place: Place) -> int | None:
        """The number of the piece of a pour at a place; None beside the pours."""
        return self._pours.piece(
            self.board.GetLayerID(place[2]), self._point(*place[:2])
        )

    def holds(self, place: Place) -> bool:
        """Whether a saved pad or via is at a place or a saved track ends there."""
        import pcbnew

        layer, at = self.board.GetLayerID(place[2]), self._point(*place[:2])
        return any(
            item.HitTest(at)
            if isinstance(item, (pcbnew.PAD, pcbnew.PCB_VIA))
            else at in (item.GetStart(), item.GetEnd())
            for item in self._items.values()
            if item.IsOnLayer(layer)
        )

    def site(self, island: str) -> tuple[Point, str]:
        """A point on the pad or track that names an island, and its copper layer."""
        import pcbnew

        item = self._items[island]
        # The position of an arc is its centre.
        at = item.GetPosition() if isinstance(item, pcbnew.PAD) else item.GetStart()
        layer = next(iter(item.GetLayerSet().CuStack()))
        return Point(int(at.x), int(at.y)), self.board.GetStandardLayerName(layer)


class Culprits:
    """Names the new copper of a round that a failed native check points at.

    ``branches`` holds the copper that may be left out, in routing order. ``splits``
    tells whether the round removes saved tracks only to put their pieces in their
    place; the search needs that.
    """

    def __init__(
        self,
        original: Path,
        candidate: Path,
        names: tuple[str, ...] | None = None,
        *,
        cut: bool = False,
    ):
        """Load the boards.

        Inputs:
            original: the board the round started from, beside its project file.
            candidate: that board with the new copper of every net.
            names: the nets with new copper, in routing order; None for all of them,
                sorted.
            cut: whether the pieces that the new copper leaves of a pour are islands of
                their own. Tracks that join them lead somewhere then. Otherwise the
                pours are those of the original board, and one that touches no copper
                there joins none, since the new copper may cut it.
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
        if names is None:
            names = sorted({item.GetNetname() for item in self.copper.values()})
        poured = self._cut_pours(original) if cut else self.original
        self.islands = {name: SavedIslands(poured, name) for name in names}
        self.nets = {name: self._divided(name, cut) for name in names}
        self.branches = tuple(b for net in self.nets.values() for b in net.branches)
        self._holding = defaultdict(set)
        for branch in self.branches:
            for uuid in branch.items:
                self._holding[uuid].add(branch)
        self.placed = {}
        self._mended, self._ends, self._whole = [], set(), frozenset()
        self._redrawn, self._passed = {}, set()

    @staticmethod
    def _piece(item, track) -> bool:
        """Whether a new track lies on a removed one.

        A track is only divided at whole nanometres, so its pieces lie on it exactly.
        """
        import pcbnew

        if pcbnew.PCB_VIA_T in (item.Type(), track.Type()):
            return False
        line = Segment(track.GetStart(), track.GetEnd(), "")
        return (
            item.GetNetname() == track.GetNetname()
            and item.GetLayer() == track.GetLayer()
            and all(on_segment(end, line) for end in (item.GetStart(), item.GetEnd()))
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

    def _divided(self, name: str, cut: bool) -> NetBranches:
        """The new copper of a net as branches.

        Inputs:
            name: net name.
            cut: whether a piece of a pour that touches no saved copper joins them.
        """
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
        islands = self.islands[name]
        piece = islands.piece if cut else lambda _: None
        return NetBranches(name, tracks, vias, islands, piece, islands.poured)

    def hold(
        self, candidate: Path, mended: frozenset[str], whole: frozenset[str]
    ) -> None:
        """Keep the new tracks that join the pieces of pours in every further test.

        Inputs:
            candidate: a board with these tracks.
            mended: UUIDs of these tracks and vias.
            whole: UUIDs of the saved tracks that the round had left in one piece when
                these tracks were found, which they may divide themselves.
        """
        board = load_board(candidate)
        self._whole = whole.intersection(self._pieces)
        for item in board.GetTracks():
            if item.m_Uuid.AsString() in mended:
                self._mended.append(self._place(item, self.board))
                self._ends.update(
                    (int(end.x), int(end.y), board.GetStandardLayerName(layer))
                    for end in (item.GetStart(), item.GetEnd())
                    for layer in item.GetLayerSet().CuStack()
                )
        # The tracks that these divide there are drawn anew and go for their parts.
        self._ends -= self._passed

    @staticmethod
    def _place(item, board):
        """Add a copy of a track or via to a board and return it."""
        copy = item.Duplicate()
        copy.SetNet(board.FindNet(item.GetNetname()))
        board.Add(copy)
        return copy

    @staticmethod
    def _pour(board) -> None:
        """Fill the pours of a board around its copper and connect both."""
        import pcbnew

        board.GetConnectivity().Build(board)
        if not pcbnew.ZONE_FILLER(board).Fill(board.Zones()):
            raise RuntimeError("KiCad could not refill temporary copper zones")
        board.GetConnectivity().Build(board)

    def _cut_pours(self, original: Path):
        """The original board with its pours as the new copper leaves them."""
        board = load_board(original)
        placed = [self._place(item, board) for item in self.copper.values()]
        self._pour(board)
        for item in placed:
            board.Delete(item)
        board.GetConnectivity().Build(board)
        return board

    def __call__(self, kept: tuple[Branch, ...], evidence: dict) -> set[Branch]:
        """Find the branches whose copper breaks a rule.

        Inputs:
            kept: the branches that were checked, in routing order.
            evidence: what the native validation found.
        Outputs:
            For each finding on new copper, those with the track or via routed last.
            For each pad short of thermal spokes, those that reach it when it stands
            alone on its pieces of the pours, else those with the nearest track or via
            on a poured layer of the pad.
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
        starved = []
        for violation in evidence["new_violations"]:
            faulty = last(item.get("uuid") for item in violation["items"])
            if not faulty and violation["type"] == "starved_thermal":
                starved.append(violation["items"])
            found |= faulty
        if starved:
            self._fill(kept)
        for items in starved:
            reaching = self._reaching_alone(items)
            if reaching:
                found.update(*(self._holding[uuid] for uuid in reaching))
            else:
                found |= self._nearest(items, kept)
        return found.intersection(kept)

    def _reaching_alone(self, items: list[dict]) -> list[str]:
        """The new copper that reaches a pad which stands alone on its pour pieces.

        KiCad counts spokes to such pieces only while no track leaves the pad to end
        above or below the pour.

        Outputs:
            UUIDs of the tracks of branches that do.
        """
        listed = {item.get("uuid") for item in items}
        found = []
        for pad in self.board.GetPads():
            if pad.m_Uuid.AsString() not in listed:
                continue
            pieces = PourPieces(self.board, pad.GetNetname())
            alone = pieces.alone(pad)
            for uuid, item in self.placed.items():
                ends = item.GetStart(), item.GetEnd()
                if item.GetNetname() == pad.GetNetname() and any(
                    pad.HitTest(near) and pieces.piece(layer, far) is not None
                    for near, far in (ends, ends[::-1])
                    for layer in alone
                ):
                    found.append(uuid)
        return found

    def _nearest(self, items: list[dict], kept: tuple[Branch, ...]) -> set[Branch]:
        """The branches of the track or via that is nearest to a pad of another net.

        Outputs:
            Those with the nearest one on a layer where the pad may meet the pour. Empty
            when a track that joins the pieces of a pour is nearer.
        """
        import pcbnew

        listed = {item.get("uuid") for item in items}
        layers = {
            layer
            for zone in self.original.Zones()
            if zone.m_Uuid.AsString() in listed
            for layer in zone.GetLayerSet().CuStack()
        } or self.poured
        found = [
            (
                pcbnew.SEG(item.GetStart(), item.GetEnd()).Distance(pad.GetPosition()),
                item.m_Uuid.AsString(),
            )
            for pad in self.original.GetPads()
            if pad.m_Uuid.AsString() in listed
            for item in (
                *(self.copper[uuid] for branch in kept for uuid in branch.items),
                *self._mended,
            )
            if item.GetNetname() != pad.GetNetname()
            and any(item.IsOnLayer(on) and pad.IsOnLayer(on) for on in layers)
        ]
        return self._holding[min(found)[1]].intersection(kept) if found else set()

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

    def _fill(self, kept: tuple[Branch, ...]) -> None:
        """Put the copper of some branches on the board under test and fill its pours."""
        wanted = {uuid for branch in kept for uuid in branch.items}
        for uuid in self.placed.keys() - wanted:
            self.board.Delete(self.placed.pop(uuid))
        for uuid in sorted(wanted - self.placed.keys()):
            self.placed[uuid] = self._place(self.copper[uuid], self.board)
        self._pour(self.board)

    def _cut(self, kept: tuple[Branch, ...]) -> bool:
        """Whether branches part copper that was joined or that they claim to join."""
        self._fill(kept)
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

    def redrawn(
        self, kept: tuple[Branch, ...], names: set[str]
    ) -> tuple[frozenset[str], tuple[dict, ...]]:
        """Draw tracks anew where they no longer meet the copper that is left out.

        Inputs:
            kept: the branches that stay.
            names: the nets that lose a branch.
        Outputs:
            The UUIDs of the tracks that go for it, and of each saved track that needs no
            split, and the changes that add the tracks in the place of the others.
        """
        gone, tracks = set(), []
        for name in sorted(names):
            net = self.nets[name]
            split = {}
            for uuid, items in self._pieces.items():
                if items and items[0].GetNetname() == name:
                    split[uuid] = tuple(map(self._track, items))
            whole = {
                frozenset(piece.uuid for piece in pieces): uuid
                for uuid, pieces in split.items()
            }
            for uuid in self._whole.intersection(split):
                gone.update((uuid, *(piece.uuid for piece in split.pop(uuid))))
            ends = {
                end
                for track in (
                    *net.tracks,
                    *(p for pieces in split.values() for p in pieces),
                )
                for end in (track.start, track.end)
            }
            tied = self._ends.union(filter(self.islands[name].holds, ends))
            for pieces, way in net.redrawn(
                set(kept).intersection(net.branches), split.values(), tied
            ):
                uuids = frozenset(piece.uuid for piece in pieces)
                gone |= uuids
                ends = {end for piece in pieces for end in (piece.start, piece.end)}
                self._passed |= ends.difference((way[0], way[-1]))
                if uuids in whole:
                    gone.add(whole[uuids])
                else:
                    tracks.extend(self._tracks(name, uuids, pieces[0].width, way))
        return frozenset(gone), tuple(tracks)

    def _tracks(
        self, name: str, pieces: frozenset[str], width: int, way: tuple[Place, ...]
    ) -> list[dict]:
        """The changes that add tracks in the place of some pieces.

        Inputs:
            name: net name.
            pieces: UUIDs of the pieces; the same ones always give the same changes.
            width: track width in nm.
            way: the places that the tracks join, all on one layer.
        """
        if pieces not in self._redrawn:
            points = [Point(*place[:2]) for place in way]
            segments = tuple(
                Segment(start, end, way[0][2]) for start, end in zip(points, points[1:])
            )
            changes = campaign_changes(
                Route(segments, (), (), 0, 0, 0, 0), name, width, 0, 0
            )
            self._redrawn[pieces] = changes
            for uuid in added(changes):
                self._holding[uuid] = set().union(*(self._holding[u] for u in pieces))
        return self._redrawn[pieces]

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
