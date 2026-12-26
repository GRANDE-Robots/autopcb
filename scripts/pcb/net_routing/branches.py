"""branches.py: divide the new copper of a net where it forks and where it meets saved
copper, so that a part of it can be left out.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Hashable, Iterable
from dataclasses import dataclass
from itertools import groupby

Place = tuple[int, int, str]


@dataclass(frozen=True)
class NewTrack:
    """A new track.

    Inputs:
        uuid: its identifier on the board.
        start, end: its ends as x and y in nm and the copper layer.
        width: its width in nm.
    """

    uuid: str
    start: Place
    end: Place
    width: int

    def beyond(self, place: Place) -> Place:
        """The end of the track that is not at a place."""
        return self.end if place == self.start else self.start

    def _products(self, other: NewTrack, joint: Place) -> tuple[int, int]:
        """The cross and dot products of two tracks as vectors from the same place."""
        a, b = self.beyond(joint), other.beyond(joint)
        ax, ay, bx, by = (end[axis] - joint[axis] for end in (a, b) for axis in (0, 1))
        return ax * by - ay * bx, ax * bx + ay * by

    def continues(self, other: NewTrack, joint: Place) -> bool:
        """Whether another track from the same place goes on straight ahead."""
        cross, dot = self._products(other, joint)
        return self.width == other.width and cross == 0 and dot < 0

    def squares(self, other: NewTrack, joint: Place) -> bool:
        """Whether another track from the same place forms a right angle.

        Only tracks at a multiple of 45 degrees count.
        """
        _, dot = self._products(other, joint)
        dx, dy = (abs(self.end[axis] - self.start[axis]) for axis in (0, 1))
        return self.width == other.width and dot == 0 and (not dx * dy or dx == dy)


@dataclass(frozen=True)
class NewVia:
    """A new via.

    Inputs:
        uuid: its identifier on the board.
        x, y: its position in nm.
        layers: the copper layers it joins.
    """

    uuid: str
    x: int
    y: int
    layers: tuple[str, ...]

    @property
    def places(self) -> set[Place]:
        """Its position on each layer."""
        return {(self.x, self.y, layer) for layer in self.layers}


@dataclass(frozen=True)
class Branch:
    """New copper of a net without a fork, which stays or goes as a whole.

    Inputs:
        net: net name.
        items: UUIDs of its tracks and vias. A via that joins more than two runs is in
            each of them.
        ends: the forks, loose ends, islands of saved copper and pieces of pours at its
            two ends.
    """

    net: str
    items: frozenset[str]
    ends: tuple[Hashable, Hashable]


class SharedEnds:
    """Joins places that are one conductor."""

    def __init__(self):
        """Start with every place on its own."""
        self._parents: dict[Hashable, Hashable] = {}

    def __getitem__(self, place: Hashable) -> Hashable:
        """The representative of the conductor of a place."""
        while (parent := self._parents.get(place, place)) != place:
            place = parent
        return place

    def join(self, place: Hashable, other: Hashable) -> None:
        """Make two places one conductor, represented by that of the second."""
        self._parents[self[place]] = self[other]


class NetBranches:
    """The new copper of one net as branches between its forks and the saved copper."""

    def __init__(
        self,
        net: str,
        tracks: Iterable[NewTrack],
        vias: Iterable[NewVia],
        island: Callable[[Place], Hashable | None],
        piece: Callable[[Place], Hashable | None],
        poured: Callable[[Place], bool],
    ):
        """Divide the copper.

        Inputs:
            net: net name.
            tracks, vias: its new copper; tracks that touch share an end or a via.
            island: the island of the net's saved copper at a place, or None.
            piece: the piece of a pour at a place, or None. One that touches no saved
                copper is no island, but it joins the new copper that ends on it.
            poured: whether only a pour is at a place of an island or a piece.
        """
        self.name = net
        shared, self.islands, self._poured = SharedEnds(), set(), set()
        met = set()
        self.tracks, self.vias = tuple(tracks), tuple(vias)
        places = {end for track in self.tracks for end in (track.start, track.end)}
        for place in sorted(places.union(*(via.places for via in self.vias))):
            if (found := island(place)) is not None:
                self.islands.add(found)
            else:
                found = piece(place)
            if found is not None:
                met.add(found)
                shared.join(place, found)
                if poured(place):
                    self._poured.add(place)
        # A via is a fork of its own with an edge to the copper on each layer.
        edges = [
            (track.uuid, shared[track.start], shared[track.end])
            for track in self.tracks
        ]
        used = {end for _, *ends in edges for end in ends}
        for via in self.vias:
            ends = [shared[place] for place in sorted(via.places)]
            edges.extend((via.uuid, via, end) for end in ends if end in used | met)
        self.branches = tuple(self._runs(net, edges))

    def _runs(self, net: str, edges: list[tuple[str, Hashable, Hashable]]):
        """The branches that edges between places form."""
        at = defaultdict(list)
        for index, (_, *ends) in enumerate(edges):
            for end in ends:
                at[end].append(index)
        passing = {
            place
            for place, met in at.items()
            if len(met) == 2 and place not in self.islands
        }
        left = set(range(len(edges)))
        for first in range(len(edges)):
            if first not in left:
                continue
            left.remove(first)
            uuid, *ends = edges[first]
            items = {uuid}
            for side in (0, 1):
                while ends[side] in passing:
                    onward = [index for index in at[ends[side]] if index in left]
                    if not onward:
                        break
                    left.remove(onward[0])
                    uuid, start, end = edges[onward[0]]
                    items.add(uuid)
                    ends[side] = end if start == ends[side] else start
            yield Branch(net, frozenset(items), tuple(ends))

    def joining(self, kept: Iterable[Branch]) -> tuple[Branch, ...]:
        """Those of some branches that join saved copper when no others are there."""
        kept = tuple(kept)
        while True:
            met = Counter(end for branch in kept for end in branch.ends)
            loose = self._loose(kept)
            useful = tuple(
                branch
                for branch in kept
                if all(met[end] > 1 or end in self.islands for end in branch.ends)
                and (branch.ends[0] != branch.ends[1] or not branch.items & loose)
            )
            if len(useful) == len(kept):
                break
            kept = useful
        shared, joined = self._joined(kept)
        return tuple(
            branch for branch in kept if len(joined[shared[branch.ends[0]]]) > 1
        )

    def _loose(self, kept: tuple[Branch, ...]) -> set[str]:
        """The tracks of branches with an end that meets nothing but a pour."""
        items = {uuid for branch in kept for uuid in branch.items}
        tracks = [track for track in self.tracks if track.uuid in items]
        met = Counter(end for track in tracks for end in (track.start, track.end))
        for via in self.vias:
            if via.uuid in items:
                met.update(via.places)
        return {
            track.uuid
            for track in tracks
            for end in (track.start, track.end)
            if met[end] == 1 and end in self._poured
        }

    def joined(self, kept: Iterable[Branch]) -> list[tuple[Hashable, Hashable]]:
        """Pairs of saved islands that branches connect, enough to name each group."""
        _, joined = self._joined(kept)
        return [
            (first, other) for first, *others in joined.values() for other in others
        ]

    def _joined(
        self, kept: Iterable[Branch]
    ) -> tuple[SharedEnds, dict[Hashable, list[Hashable]]]:
        """The conductors that branches form and the saved islands of each."""
        shared = SharedEnds()
        for branch in kept:
            shared.join(*branch.ends)
        joined = defaultdict(list)
        for island in sorted(self.islands, key=str):
            joined[shared[island]].append(island)
        return shared, joined

    def redrawn(
        self,
        kept: Iterable[Branch],
        split: Iterable[tuple[NewTrack, ...]] = (),
        tied: Iterable[Place] = (),
    ) -> list[tuple[tuple[NewTrack, ...], tuple[Place, ...]]]:
        """Find the tracks to draw anew where a fork has lost its other branches.

        Pieces that go on straight ahead become one track. A right angle, which only a
        fork may have, loses its corner.

        Inputs:
            kept: the branches that stay.
            split: the pieces of each saved track that the new copper divides.
            tied: places where other copper holds the ends of the tracks.
        Outputs:
            The pieces of each such way and the places that the new tracks join.
        """
        items = {uuid for branch in kept for uuid in branch.items}
        at = defaultdict(list)
        for track in (
            *(track for track in self.tracks if track.uuid in items),
            *(piece for pieces in split for piece in pieces),
        ):
            at[track.start].append(track)
            at[track.end].append(track)
        fixed = set(tied).union(*(via.places for via in self.vias if via.uuid in items))
        joints = {
            place
            for place, met in at.items()
            if len(met) == 2
            and place not in fixed
            and (met[0].continues(met[1], place) or met[0].squares(met[1], place))
        }
        found = []
        while joints:
            joint = min(joints)
            joints.remove(joint)
            pieces, sides = list(at[joint]), []
            for track in at[joint]:
                sides.append([track.beyond(joint)])
                while (place := sides[-1][-1]) in joints:
                    joints.remove(place)
                    track = next(met for met in at[place] if met is not track)
                    pieces.append(track)
                    sides[-1].append(track.beyond(place))
            way = [*reversed(sides[0]), joint, *sides[1]]
            found.append((tuple(pieces), self._drawn(way, pieces[0].width)))
        return found

    @staticmethod
    def _drawn(way: list[Place], width: int) -> tuple[Place, ...]:
        """A way of straight joints and right angles, redrawn without either.

        Inputs:
            way: the places that its pieces join, in order.
            width: how much of each side of a right angle goes, in nm; less when a side
                is short.
        """
        corners = [
            place
            for before, place, after in zip(way, way[1:], way[2:])
            if (place[0] - before[0]) * (after[1] - place[1])
            != (place[1] - before[1]) * (after[0] - place[0])
        ]
        ends = [way[0], *corners, way[-1]]
        drawn = [way[0]]
        for before, corner, after in zip(ends, ends[1:], ends[2:]):
            sides = [
                (end[0] - corner[0], end[1] - corner[1]) for end in (before, after)
            ]
            cut = min(width, *(max(abs(x), abs(y), 3) // 3 for x, y in sides))
            drawn.extend(
                (
                    corner[0] + cut * ((x > 0) - (x < 0)),
                    corner[1] + cut * ((y > 0) - (y < 0)),
                    corner[2],
                )
                for x, y in sides
            )
        return tuple(place for place, _ in groupby((*drawn, way[-1])))
