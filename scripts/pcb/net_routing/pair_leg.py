"""pair_leg.py: find one leg of a coupled pair between two couples of pads.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from itertools import groupby, product
import math

from pcb.net_routing.pair_geometry import Lane, Launch, coupled_tracks, segments_near
from pcb.route_optimizer import (
    DIRECTIONS,
    GridRouter,
    NoGridRoute,
    Obstacle,
    Point,
    Route,
    SearchLimitReached,
    Segment,
    Weights,
    _point_near_segment,
    mm,
    staircase_history,
)


class PairBlocked(RuntimeError):
    """Why a pair could not be routed, as the report says it."""


@dataclass(frozen=True)
class PairVias:
    """Dimensions in nm of two vias side by side, with which a pair changes layers.

    Inputs:
        size, drill: diameters of a via and of its hole.
        pitch: distance between the centres of the two vias.
        apart: least distance from a via's centre to the edge of the other net's track.
    """

    size: int
    drill: int
    pitch: int
    apart: int


@dataclass(frozen=True)
class PairRules:
    """Dimensions of a pair in nm.

    Inputs:
        nets: the two net names.
        width, gap: track width and the gap that is drawn between the tracks.
        between: least gap between copper of the two nets.
        clearance: least gap to copper of other nets.
        vias: how the pair changes layers.
    """

    nets: tuple[str, str]
    width: int
    gap: int
    between: int
    clearance: int
    vias: PairVias

    @property
    def pitch(self) -> int:
        """Distance between the track centres."""
        return self.width + self.gap

    @property
    def half(self) -> int:
        """Distance of a track centre from the centre line."""
        return (self.pitch + 1) // 2

    @property
    def body(self) -> int:
        """Width of a centre track that covers both tracks, also in a 45-degree bend."""
        return self.width + math.ceil(self.pitch / math.cos(math.pi / 8))


@dataclass(frozen=True)
class PairCopper:
    """Tracks and vias of a pair, each in the order of its nets.

    Inputs:
        tracks: the segments of each net, from one end to the other.
        vias: the via centres of each net.
    """

    tracks: tuple[tuple[Segment, ...], tuple[Segment, ...]]
    vias: tuple[tuple[Point, ...], tuple[Point, ...]] = ((), ())


@dataclass(frozen=True)
class Couple:
    """Two pads of a part, one on each net, that a leg can start from.

    Inputs:
        part: reference of the part.
        layers: copper layers that both pads are on.
        ends: pad centres in the order of the nets.
        room: distance in nm from its centre within which a track may end on a pad.
        inner: whether other pads of the pair lie on both sides of these two.
    """

    part: str
    layers: tuple[str, ...]
    ends: tuple[Point, Point]
    room: int
    inner: bool = False

    @property
    def middle(self) -> Point:
        """The point halfway between the pads."""
        first, second = self.ends
        return Point((first.x + second.x) // 2, (first.y + second.y) // 2)

    @property
    def headings(self) -> tuple[int, int]:
        """The two headings that are most nearly square to the line of the pads."""
        first, second = self.ends
        across = second.x - first.x, second.y - first.y

        def slope(heading: int) -> float:
            """How far a heading points along the line of the pads."""
            dx, dy = DIRECTIONS[heading]
            return abs(across[0] * dx + across[1] * dy) / math.hypot(dx, dy)

        heading = min(range(4), key=slope)
        return heading, heading + 4


class LegRoom:
    """Checks the copper of a leg exactly, apart from KiCad."""

    def __init__(
        self,
        rules: PairRules,
        obstacles: list[Obstacle],
        layers: tuple[str, ...],
        window: tuple[Point, Point],
        step: int,
        check_budget: Callable[[], None] | None = None,
    ):
        """Prepare the routers of a window.

        Inputs:
            obstacles: the board's copper, with each other net's own clearance in it.
            layers: copper layers that the leg may use.
            window: corners of the search area.
            step: grid step in nm.
            check_budget: as for ``GridRouter``.
        """
        self.rules, self.layers = rules, layers
        self.body = self._router(
            rules.body,
            obstacles,
            window,
            step,
            check_budget,
            weights=Weights(bend=0.5, diagonal=0),
            max_expansions=100_000,
            forbid_staircase=True,
            gentle_turns=True,
            straight_vias=True,
            min_segment_length=rules.pitch,
            enforce_endpoint_spacing=True,
            topology_heuristic=True,
            heuristic_weight=1.5,
        )
        others = [item for item in obstacles if item.net not in rules.nets]
        self._track = self._router(rules.width, others, window, step, check_budget)
        self._mates = [
            [item for item in obstacles if item.net == net]
            for net in reversed(rules.nets)
        ]

    def _router(self, width, obstacles, window, step, check_budget, **options):
        """A router of this layer to which the pads of both nets are foreign."""
        return GridRouter(
            *window,
            step,
            self.layers,
            "\0pair",
            width,
            self.rules.clearance,
            # One via that covers both of the pair in any direction.
            self.rules.vias.pitch + self.rules.vias.size,
            self.rules.vias.drill,
            obstacles,
            max_cells=10**7,
            allowed_reused_vias=frozenset(),
            check_budget=check_budget,
            **options,
        )

    def __call__(self, copper: PairCopper) -> bool:
        """Whether the copper keeps every gap and the routing style.

        The vias keep their distance to other nets already, because the centre line
        changes layers only where one via that covers both has room.
        """
        rules, tracks = self.rules, copper.tracks
        half = (rules.width + 1) // 2
        return (
            all(
                self._track.edge_clear(part.start, part.end, part.layer)
                for track in tracks
                for part in track
            )
            and not any(
                part.layer in mate.layers
                and GridRouter._intersects_box(
                    part.start,
                    part.end,
                    mate,
                    half + max(rules.between, mate.min_track_clearance),
                )
                for track, mates in zip(tracks, self._mates)
                for part in track
                for mate in mates
            )
            and not any(
                first.layer == second.layer
                and segments_near(first, second, rules.width + rules.between - 1)
                for first in tracks[0]
                for second in tracks[1]
            )
            and not any(
                _point_near_segment(
                    via, part.start, part.end, half + rules.vias.apart - 1
                )
                for track, vias in zip(tracks, reversed(copper.vias))
                for part in track
                for via in vias
            )
            and not any(GridRouter.staircase_count(list(track)) for track in tracks)
        )


class PairLeg:
    """Finds the copper of a leg: straight, else along a centre line that it searches."""

    REACH = mm(3)
    FIRST_EXPANSIONS = 8_000
    INNER_COST = mm(4)

    def __init__(self, room: LegRoom):
        """Search in a prepared window."""
        self.room = room

    def __call__(self, firsts: list[Couple], lasts: list[Couple]) -> PairCopper:
        """Route between any couple of one part and any couple of another.

        Raises PairBlocked with the reason when there is no leg.
        """
        for first in firsts:
            for last in lasts:
                for layer in self.room.layers:
                    if layer in first.layers and layer in last.layers:
                        if copper := self._straight(first, last, layer):
                            return copper
        return self._searched(firsts, lasts)

    @staticmethod
    def _length(copper: PairCopper) -> float:
        """The length of both tracks in nm."""
        return sum(
            math.dist((part.start.x, part.start.y), (part.end.x, part.end.y))
            for track in copper.tracks
            for part in track
        )

    def _straight(self, first: Couple, last: Couple, layer: str) -> PairCopper | None:
        """The shortest leg on a layer with one straight centre line, or None."""
        found = []
        for ahead in first.headings:
            start = Launch(first.ends, layer, first.room, ahead)
            end = Launch(last.ends, layer, last.room, (ahead + 4) % 8)
            if start.side != -end.side:
                continue
            near = Lane.through(first.middle, ahead).constant
            far = Lane.through(last.middle, ahead).constant
            for constant in {near, far, (near + far) // 2}:
                lane = Lane(ahead, constant)
                ends = self._reached(start, lane), self._reached(end, lane.reverse())
                if None in ends:
                    continue
                tracks = coupled_tracks(ends[0], [lane], ends[1], self.room.rules.half)
                if tracks and self.room(copper := PairCopper(tracks)):
                    found.append(copper)
        return min(found, key=self._length, default=None)

    def _reached(self, launch: Launch, lane: Lane) -> Launch | None:
        """The launch with the shortest straight run that reaches a lane between its
        pads."""
        if not launch.between(lane):
            return None
        half = self.room.rules.half
        for reach in range(0, self.REACH, self.room.body.step):
            longer = replace(launch, reach=reach)
            until = lane.ahead(launch.ends[0], 2 * self.REACH)
            tracks = coupled_tracks.start(longer, lane, half, until)
            # Only the launch counts here: the run along the lane is checked later.
            if tracks and self.room(PairCopper(tuple(track[:-1] for track in tracks))):
                return longer
        return None

    def _poses(self, couple: Couple) -> Iterator[tuple[Launch, Point, int]]:
        """The launches that are clear, each with the start and heading of its body."""
        room, body, half = self.room, self.room.body, self.room.rules.half
        for layer, heading, turn in product(
            [layer for layer in room.layers if layer in couple.layers],
            couple.headings,
            (0, 1, 7),
        ):
            launch = Launch(couple.ends, layer, couple.room, heading)
            sides = launch.side, -launch.side
            axis = Lane.through(couple.middle, heading)
            ahead = (heading + turn) % 8
            for reach in range(body.step, self.REACH, body.step):
                start = self._on_grid(axis.ahead(couple.middle, reach))
                lane = Lane.through(start, ahead)
                own = [lane.beside(side * half) for side in sides]
                leads = [launch.lines(net, line)[1] for net, line in enumerate(own)]
                if turn:
                    meets = [
                        lane.along(start, lead[0].meet(line))
                        for lead, line in zip(leads, own)
                    ]
                    dx, dy = DIRECTIONS[ahead]
                    stride = (dx * dx + dy * dy) * body.step
                    steps = (max(0, *meets) // stride + 1) * body.step
                    start = Point(start.x + dx * steps, start.y + dy * steps)
                elif any(leads):
                    break
                tracks = coupled_tracks.start(launch, lane, half, start)
                beyond = lane.ahead(start, room.rules.pitch)
                if (
                    tracks
                    and room(PairCopper(tracks))
                    and body.edge_clear(start, beyond, layer)
                ):
                    yield launch, start, ahead
                    break

    def _on_grid(self, place: Point) -> Point:
        """The grid point nearest to a place."""
        body = self.room.body
        return Point(
            body.lower.x + round((place.x - body.lower.x) / body.step) * body.step,
            body.lower.y + round((place.y - body.lower.y) / body.step) * body.step,
        )

    def _searched(self, firsts: list[Couple], lasts: list[Couple]) -> PairCopper:
        """A leg along a centre line that the router finds, or PairBlocked."""
        rules, body = self.room.rules, self.room.body
        ends = [
            [(pose, couple.inner) for couple in couples for pose in self._poses(couple)]
            for couples in (firsts, lasts)
        ]
        for poses, couples in zip(ends, (firsts, lasts)):
            if not poses:
                raise PairBlocked(
                    f"two tracks of {rules.width / 1e6:g} mm with a gap of "
                    f"{rules.gap / 1e6:g} mm do not fit between the pads of "
                    f"{couples[0].part}"
                )
        options = sorted(
            (
                (
                    first,
                    last,
                    self.INNER_COST * (inner + other)
                    + mm(body.weights.via) * (first[0].layer != last[0].layer),
                )
                for first, inner in ends[0]
                for last, other in ends[1]
                if first[0].side == -last[0].side and first[1] != last[1]
            ),
            key=lambda option: option[2] + self._apart(option[0][1], option[1][1]),
        )
        body.aim_at((end, landing.layer) for (landing, end, _), _ in ends[1])
        for expansions in (self.FIRST_EXPANSIONS, body.max_expansions):
            unknown = []
            for option in options:
                try:
                    return self._between(option[0], option[1], expansions)
                except NoGridRoute:
                    continue
                except SearchLimitReached:
                    unknown.append(option)
            options = unknown
        raise PairBlocked(
            "no way was found within the search limits"
            if options
            else "no way was found for both tracks side by side on "
            + " and ".join(self.room.layers)
        )

    @staticmethod
    def _apart(first: Point, last: Point) -> float:
        """The length of the shortest 45-degree track between two points in nm."""
        x, y = abs(first.x - last.x), abs(first.y - last.y)
        return max(x, y) + (math.sqrt(2) - 1) * min(x, y)

    def _between(self, first, last, expansions: int) -> PairCopper:
        """The copper along the centre line that joins two poses.

        Raises NoGridRoute when the grid has none and SearchLimitReached when the
        search gave up.
        """
        (launch, start, heading), (landing, end, away) = first, last
        body = self.room.body
        body.initial_directions = frozenset({heading})
        body.final_directions = frozenset({(away + 4) % 8})
        lead = (launch.heading,) if launch.heading != heading else ()
        body.initial_chain = staircase_history.follow(lead, True)
        found = []

        def fits(route: Route) -> bool:
            """Keep the copper of a centre line when it fits."""
            copper = self._drawn(launch, route, landing)
            if copper is None or not self.room(copper):
                return False
            found.append(copper)
            return True

        body.route(
            start,
            launch.layer,
            end,
            landing.layer,
            _expansion_budget=expansions,
            candidate_check=fits,
        )
        return found[-1]

    def _drawn(
        self, launch: Launch, route: Route, landing: Launch
    ) -> PairCopper | None:
        """The copper along a centre line, or None when one of its runs is too short.

        The bend next to a pair of vias also brings the tracks together; the straight
        run between them has no lanes of its own. Without a bend the tracks taper.
        """
        rules, side = self.room.rules, launch.side
        sections = [
            [
                Lane.through(part.start, GridRouter._direction(part.start, part.end))
                for part in parts
            ]
            for _, parts in groupby(route.segments, key=lambda part: part.layer)
        ]
        tracks, vias = ([], []), ([], [])
        for index, runs in enumerate(sections):
            stop, onward = landing, None
            # A diagonal run between two pairs of vias tapers without a staircase.
            body = runs[bool(index) : len(runs) - (index < len(route.vias))] or [
                max(runs, key=lambda lane: lane.heading % 2)
            ]
            if index < len(route.vias):
                via = route.vias[index]
                lane = runs[-1]
                ends = tuple(
                    lane.beside(way * (rules.vias.pitch + 1) // 2).foot(via.at)
                    for way in (side, -side)
                )
                stop = Launch(ends, via.from_layer, 0, (lane.heading + 4) % 8)
                onward = Launch(ends, via.to_layer, 0, lane.heading)
                for net, end in enumerate(ends):
                    vias[net].append(end)
            drawn = coupled_tracks(launch, body, stop, rules.half)
            if drawn is None:
                return None
            for net, track in enumerate(drawn):
                tracks[net].extend(track)
            launch = onward
        return PairCopper(tuple(map(tuple, tracks)), tuple(map(tuple, vias)))
