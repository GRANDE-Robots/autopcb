"""lean_path.py: leave out the copper of a new path that joins nothing.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import heapq
import math
from collections import defaultdict
from collections.abc import Hashable, Iterable, Iterator
from dataclasses import dataclass, replace
from itertools import count

from pcb.net_routing.geometry import intersection, on_segment
from pcb.net_routing.model import Net, Site
from pcb.net_routing.topology import EMPTY_ROUTE, Tree
from pcb.route_optimizer import Point, Route, Segment, Via


@dataclass(frozen=True, eq=False)
class Piece:
    """A stretch of a track, or a via on one of its layers.

    Inputs:
        source: the track or via.
        ends: the two places it connects, each a part of the net or a place of its own.
        track: the stretch, or None for a via.
    """

    source: Segment | Via
    ends: tuple[Hashable, Hashable]
    track: Segment | None = None

    @property
    def length(self) -> float:
        """Length in nm; 0 for a via."""
        if self.track is None:
            return 0.0
        a, b = self.track.start, self.track.end
        return math.hypot(a.x - b.x, a.y - b.y)


class LeanPath:
    """Keeps the copper of a path that its net needs.

    A path keeps clear of other nets only. Where it meets a part of its own net twice,
    the copper in between is a loop.
    """

    def __call__(self, path: Route, net: Net, parts: Iterable[Tree]) -> Route:
        """Leave out tracks and vias that connect what is connected without them.

        Inputs:
            path: new copper.
            net: its net.
            parts: the parts of the net before it.
        Outputs:
            The path itself when it has no loop, or else its copper, without measures,
            that joins the same parts without one. Raises RouteGeometryError when tracks
            cross between native integer coordinates.
        """
        copper = tuple(
            (frozenset(s for i in tree.connected for s in net.islands[i].sites), tree)
            for tree in parts
        )
        pieces = tuple(self._pieces(path, copper))
        needed = self._needed(pieces)
        if len(needed) == len(pieces):
            return path
        used = {piece.source for piece in needed}
        return replace(
            EMPTY_ROUTE,
            segments=tuple(
                track
                for source in path.segments
                for track in self._left(source, pieces, needed)
            ),
            vias=tuple(via for via in path.vias if via in used),
            reused_vias=tuple(via for via in path.reused_vias if via in used),
        )

    def _pieces(self, path: Route, copper: tuple) -> Iterator[Piece]:
        """Split a path wherever it meets itself or a part of its net."""
        vias = (*path.vias, *path.reused_vias)
        tracks = (*path.segments, *(s for _, t in copper for s in t.route.segments))
        holes = {v.at for v in (*vias, *(v for _, t in copper for v in t.route.vias))}
        sites = frozenset().union(*(sites for sites, _ in copper))
        for track in path.segments:
            cuts = holes | {s.point for s in sites if s.layer == track.layer}
            for other in tracks:
                if other.layer == track.layer:
                    cuts |= {other.start, other.end, intersection(track, other)}
            start = track.start
            ordered = sorted(
                (p for p in cuts - {None} if on_segment(p, track)),
                key=lambda p: math.hypot(p.x - start.x, p.y - start.y),
            )
            for a, b in zip(ordered, ordered[1:]):
                ends = tuple(self._place(p, track.layer, copper) for p in (a, b))
                yield Piece(track, ends, Segment(a, b, track.layer))
        for via in vias:
            hole = self._place(via.at, None, copper)
            for layer in (via.from_layer, via.to_layer):
                yield Piece(via, (hole, self._place(via.at, layer, copper)))

    @staticmethod
    def _place(point: Point, layer: str | None, copper: tuple) -> Hashable:
        """The index of the part of the net at a point, or else a site of its own.

        Inputs:
            layer: the layer, or None for a hole, which meets the copper of every layer.
        """
        for index, (sites, tree) in enumerate(copper):
            if (
                any(s.point == point and layer in (None, s.layer) for s in sites)
                or any(via.at == point for via in tree.route.vias)
                or any(
                    layer in (None, track.layer) and on_segment(point, track)
                    for track in tree.route.segments
                )
            ):
                return index
        return Site(point, layer)

    def _needed(self, pieces: tuple[Piece, ...]) -> set[Piece]:
        """The pieces on the shortest ways from one part of the net to the next."""
        around = defaultdict(list)
        for piece in pieces:
            first, second = piece.ends
            around[first].append((piece, second))
            around[second].append((piece, first))
        parts = [place for place in around if isinstance(place, int)]
        joined, needed = dict.fromkeys(parts[:1]), set()
        while way := self._way(around, joined, set(parts) - joined.keys()):
            needed.update(way)
            joined.update(dict.fromkeys(end for piece in way for end in piece.ends))
        return needed

    @staticmethod
    def _way(around: dict, joined: Iterable, wanted: set) -> list[Piece]:
        """The pieces between what is joined and the nearest wanted place, or none."""
        order = count()
        queue = [(0.0, next(order), place, None, None) for place in joined]
        back = {}
        while queue:
            length, _, place, piece, before = heapq.heappop(queue)
            if place in back:
                continue
            back[place] = piece, before
            if place in wanted:
                way = []
                while piece is not None:
                    way.append(piece)
                    piece, before = back[before]
                return way
            for piece, other in around[place]:
                step = length + piece.length
                heapq.heappush(queue, (step, next(order), other, piece, place))
        return []

    @staticmethod
    def _left(
        track: Segment, pieces: tuple[Piece, ...], needed: set[Piece]
    ) -> tuple[Segment, ...]:
        """The needed stretches of a track, or the track when it is needed whole."""
        own = [piece for piece in pieces if piece.source is track]
        left = tuple(piece.track for piece in own if piece in needed)
        return (track,) if len(left) == len(own) else left


lean_path = LeanPath()
