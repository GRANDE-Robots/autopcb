"""branches.py: divide the new copper of a net where it forks and where it meets saved
copper, so that a part of it can be left out.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Hashable, Iterable
from dataclasses import dataclass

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

    def continues(self, other: NewTrack, joint: Place) -> bool:
        """Whether another track from the same place goes on straight ahead."""
        a, b = self.beyond(joint), other.beyond(joint)
        ax, ay, bx, by = (end[axis] - joint[axis] for end in (a, b) for axis in (0, 1))
        return (
            self.width == other.width and ax * by == ay * bx and ax * bx + ay * by < 0
        )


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
        ends: the forks, loose ends and islands of saved copper at its two ends.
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
    ):
        """Divide the copper.

        Inputs:
            net: net name.
            tracks, vias: its new copper; tracks that touch share an end or a via.
            island: the island of the net's saved copper at a place, or None.
        """
        self.name = net
        shared, self.islands, self._saved = SharedEnds(), set(), set()
        self.tracks, self.vias = tuple(tracks), tuple(vias)
        places = {end for track in self.tracks for end in (track.start, track.end)}
        for place in sorted(places.union(*(via.places for via in self.vias))):
            if (found := island(place)) is not None:
                self._saved.add(place)
                self.islands.add(found)
                shared.join(place, found)
        # A via is a fork of its own with an edge to the copper on each layer.
        edges = [
            (track.uuid, shared[track.start], shared[track.end])
            for track in self.tracks
        ]
        used = {end for _, *ends in edges for end in ends}
        for via in self.vias:
            ends = {shared[place] for place in via.places}
            edges.extend(
                (via.uuid, via, end)
                for end in sorted(ends & (used | self.islands), key=str)
            )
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
            met = defaultdict(int)
            for branch in kept:
                for end in branch.ends:
                    met[end] += 1
            useful = tuple(
                branch
                for branch in kept
                if all(met[end] > 1 or end in self.islands for end in branch.ends)
            )
            if len(useful) == len(kept):
                break
            kept = useful
        shared, joined = self._joined(kept)
        return tuple(
            branch for branch in kept if len(joined[shared[branch.ends[0]]]) > 1
        )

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

    def straightened(
        self,
        kept: Iterable[Branch],
        split: Iterable[tuple[NewTrack, ...]] = (),
        tied: Iterable[Place] = (),
    ) -> list[tuple[tuple[NewTrack, ...], Place, Place]]:
        """Straight tracks in pieces that a fork without its other branches leaves.

        Inputs:
            kept: the branches that stay.
            split: the pieces of each saved track that the new copper divides.
            tied: places where other copper ends.
        Outputs:
            The pieces of each such track and its two ends.
        """
        items = {uuid for branch in kept for uuid in branch.items}
        at, cuts = defaultdict(list), set()
        for track in self.tracks:
            if track.uuid in items:
                at[track.start].append(track)
                at[track.end].append(track)
        for pieces in split:
            ends = [end for piece in pieces for end in (piece.start, piece.end)]
            cuts.update(end for end in ends if ends.count(end) == 2)
            for piece in pieces:
                at[piece.start].append(piece)
                at[piece.end].append(piece)
        fixed = (self._saved - cuts).union(
            tied, *(via.places for via in self.vias if via.uuid in items)
        )
        joints = {
            place
            for place, met in at.items()
            if len(met) == 2 and place not in fixed and met[0].continues(met[1], place)
        }
        found = []
        while joints:
            joint = min(joints)
            joints.remove(joint)
            pieces = list(at[joint])
            ends = [track.beyond(joint) for track in pieces]
            for side, track in enumerate(at[joint]):
                while (place := ends[side]) in joints:
                    joints.remove(place)
                    track = next(met for met in at[place] if met is not track)
                    pieces.append(track)
                    ends[side] = track.beyond(place)
            found.append((tuple(pieces), *ends))
        return found
