"""pair_leg.py: find one leg of a coupled pair between two couples of pads.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from heapq import heapify, heappop, heappush
from itertools import chain, combinations, groupby, product
import math

from pcb.net_routing.geometry import _line
from pcb.net_routing.pair_geometry import (
    Lane,
    Launch,
    coupled_gap,
    coupled_tracks,
    segments_near,
)
from pcb.grid.copper import Segment
from pcb.grid.headings import DIRECTIONS, staircase_history
from pcb.grid.obstacle import Obstacle
from pcb.grid.points import Point, _point_near_segment
from pcb.grid.route import NoGridRoute, Route, SearchLimitReached, Weights
from pcb.grid.router import GridRouter
from pcb.grid.units import mm


class PairBlocked(RuntimeError):
    """Why a pair could not be routed, as the report says it.

    Inputs:
        part: reference of the part whose pads the tracks cannot leave, if that is why.
    """

    def __init__(self, reason: str, part: str | None = None):
        """Keep the reason and the part."""
        super().__init__(reason)
        self.part = part


@dataclass(frozen=True)
class PairVias:
    """Dimensions in nm of two vias side by side, with which a pair changes layers.

    Inputs:
        size, drill: diameters of a via and of its hole.
        clearance: least gap from a via to copper of other nets.
        pitch: least distance between the centres of any two vias.
        to_mate: least distance from a via's centre to the edge of the other net's
            track.
    """

    size: int
    drill: int
    clearance: int
    pitch: int
    to_mate: int


@dataclass(frozen=True)
class PairRules:
    """Dimensions of a pair in nm.

    Inputs:
        nets: the two net names.
        width, gap: track width and the gap that is drawn between the tracks.
        between: least gap between copper of the two nets.
        clearance: least gap to copper of other nets.
        vias: how the pair changes layers.
        widest: largest gap that KiCad allows between the tracks, or None for any.
    """

    nets: tuple[str, str]
    width: int
    gap: int
    between: int
    clearance: int
    vias: PairVias
    widest: int | None = None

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

    @property
    def via_pitch(self) -> int:
        """Distance between the vias, also with room for one track to pass the other
        net's via at 45 degrees."""
        past = math.sqrt(2) * (self.vias.to_mate + self.width / 2)
        return max(self.pitch, self.vias.pitch, math.ceil(past) + 2)


@dataclass(frozen=True)
class PairCopper:
    """Tracks and vias of a pair, each in the order of its nets.

    Inputs:
        tracks: the segments of each net, from one end to the other.
        vias: the via centres of each net.
    """

    tracks: tuple[tuple[Segment, ...], tuple[Segment, ...]] = ((), ())
    vias: tuple[tuple[Point, ...], tuple[Point, ...]] = ((), ())

    def __add__(self, following: PairCopper) -> PairCopper:
        """This copper and the copper that goes on from its end."""
        return PairCopper(
            tuple(map(tuple.__add__, self.tracks, following.tracks)),
            tuple(map(tuple.__add__, self.vias, following.vias)),
        )

    def reverse(self) -> PairCopper:
        """The same copper from its other end."""
        return PairCopper(
            tuple(
                tuple(Segment(part.end, part.start, part.layer) for part in track[::-1])
                for track in self.tracks
            ),
            tuple(vias[::-1] for vias in self.vias),
        )

    @property
    def lengths(self) -> tuple[float, float]:
        """The length of each track in nm."""
        return tuple(
            sum(
                math.dist((part.start.x, part.start.y), (part.end.x, part.end.y))
                for part in track
            )
            for track in self.tracks
        )


@dataclass(frozen=True)
class Couple:
    """Two pads of a part, one on each net, that a leg can start from.

    Inputs:
        part: reference of the part.
        layers: copper layers that both pads are on.
        ends: pad centres in the order of the nets.
        room: distance in nm from its centre within which a track may end on a pad.
        two_parts: whether the pads are on two parts that each have one of the nets.
    """

    part: str
    layers: tuple[str, ...]
    ends: tuple[Point, Point]
    room: int
    two_parts: bool = False

    @property
    def middle(self) -> Point:
        """The point halfway between the pads."""
        first, second = self.ends
        return Point((first.x + second.x) // 2, (first.y + second.y) // 2)

    @property
    def distance(self) -> float:
        """The distance between the pad centres in nm."""
        first, second = self.ends
        return math.dist((first.x, first.y), (second.x, second.y))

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


@dataclass(frozen=True)
class Exit:
    """One way out of a couple of pads, up to a grid point of the centre line.

    Inputs:
        launch: how the tracks leave the pads, or the vias at the end of ``lead``.
        start, heading: where and in which direction the centre line goes on.
        cost: what this way out adds to the cost of a leg.
        lead: copper from the pads to a pair of vias, when the tracks go back below it.
    """

    launch: Launch
    start: Point
    heading: int
    cost: float = 0
    lead: PairCopper = PairCopper()


class LegRoom:
    """Checks the copper of a leg exactly, before KiCad does."""

    CELLS = 10**7
    # KiCad allows a gap this much wider than the largest one of its rules, in nm.
    EPSILON = 500
    # KiCad does not count the outermost micrometres of a pad as its copper.
    RIM = mm(0.01)

    def __init__(
        self,
        rules: PairRules,
        obstacles: list[Obstacle],
        layers: tuple[str, ...],
        window: tuple[Point, Point],
        step: int,
        check_budget: Callable[..., None] | None = None,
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
        self._around_vias: dict[tuple[int, int], list[tuple[Obstacle, int]]] = {}
        for item in obstacles:
            if item.stops(via=True):
                margin = (rules.vias.size + 1) // 2 + item.gap(
                    item.clearance(rules.vias.clearance), via=True
                )
                for cell in self._track._spatial_cells(item.lower, item.upper, margin):
                    self._around_vias.setdefault(cell, []).append((item, margin))
        self._own = [
            [item for item in obstacles if item.net == net] for net in rules.nets
        ]
        drawn = [
            [
                Segment(*item.centerline, item.layers[0])
                for item in own
                if self._is_track(item)
            ]
            for own in self._own
        ]
        self._drawn = [
            [part for part in own if part.start != part.end] for own in drawn
        ]
        self._vias = [part.start for part in chain(*drawn) if part.start == part.end]
        # The least gap in nm for which alone some tracks were refused.
        self.apart = math.inf

    def _router(self, width, obstacles, window, step, check_budget, **options):
        """A router of all layers that treats every obstacle as copper of another net."""
        return GridRouter(
            *window,
            step,
            self.layers,
            "\0pair",
            width,
            self.rules.clearance,
            # One via that covers both of the pair in any direction.
            self.rules.via_pitch + self.rules.vias.size,
            self.rules.vias.drill,
            obstacles,
            max_cells=self.CELLS,
            allowed_reused_vias=frozenset(),
            check_budget=check_budget,
            **options,
        )

    def __call__(self, copper: PairCopper) -> bool:
        """Whether the copper keeps every gap and the routing style."""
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
                    half + mate.gap(rules.between),
                )
                for track, mates in zip(tracks, reversed(self._own))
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
                    via, part.start, part.end, half + rules.vias.to_mate - 1
                )
                for track, vias in zip(tracks, reversed(copper.vias))
                for part in track
                for via in vias
            )
            and not any(
                _point_near_segment(first, second, second, rules.vias.pitch - 1)
                for first, second in combinations(chain(*copper.vias), 2)
            )
            and all(self._via_clear(via) for vias in copper.vias for via in vias)
            and not any(
                map(self._breaks_style, tracks, self._own, self._drawn, copper.vias)
            )
            and (rules.widest is None or self._together(copper))
        )

    def _together(self, copper: PairCopper) -> bool:
        """Whether the tracks of a leg and those of earlier legs keep the largest gap wherever
        KiCad measures it.

        It does not measure a track with both ends on one pad, since the pad is copper
        between that track and any other.
        """
        measured = tuple(
            [
                part
                for part in (*track, *drawn)
                if not any(self._on_pad(part, item) for item in own)
            ]
            for track, drawn, own in zip(copper.tracks, self._drawn, self._own)
        )
        gap = coupled_gap(
            measured,
            self.rules.width,
            [*chain(*copper.vias), *self._vias],
            self.rules.vias.size,
            self._crosses,
        )
        if gap <= self.rules.widest + self.EPSILON:
            return True
        self.apart = min(self.apart, gap)
        return False

    def _crosses(self, line: Segment) -> bool:
        """Whether a line crosses a pad, a via or a track of another net."""
        there = self._track._spatial[line.layer]
        return any(
            (item.kind in {"pad", "via"} or self._is_track(item))
            and self._meets(line, item)
            for cell in self._track._spatial_cells(line.start, line.end)
            for item in there.get(cell, ())
        )

    @staticmethod
    def _is_track(item: Obstacle) -> bool:
        """Whether an obstacle has the shape of a straight track, or of a via of an
        earlier leg.

        That of an arc is only a box around it, and that of an opening in the solder
        mask is no copper.
        """
        return (
            item.kind == "copper"
            and item.centerline is not None
            and not item.boundary_only
        )

    @staticmethod
    def _meets(line: Segment, item: Obstacle) -> bool:
        """Whether a line meets the copper of an obstacle.

        Of a square only the circle in it counts, as the obstacle of a via is the square
        around it.
        """
        size = item.upper.x - item.lower.x
        if item.lines or item.corner_radius or size != item.upper.y - item.lower.y:
            return GridRouter._intersects_box(line.start, line.end, item, 0)
        centre = Point(item.lower.x + size // 2, item.lower.y + size // 2)
        return _point_near_segment(centre, line.start, line.end, size // 2 - 1)

    @classmethod
    def _on_pad(cls, part: Segment, item: Obstacle) -> bool:
        """Whether an item is a pad that holds both ends of a track, ``RIM`` from its
        edge or more."""
        if item.kind != "pad" or part.layer not in item.layers:
            return False
        lane = Lane.through(part.start, GridRouter._direction(part.start, part.end))
        ends = lane.ahead(part.start, -cls.RIM), lane.ahead(part.end, cls.RIM)
        return all(GridRouter._intersects_box(end, end, item, 0) for end in ends)

    def _breaks_style(
        self,
        track: tuple[Segment, ...],
        own: list[Obstacle],
        drawn: list[Segment],
        vias: tuple[Point, ...],
    ) -> bool:
        """Whether a track has a staircase or runs along a track of an earlier leg.

        As in the check of a saved board, a bend on a pad or a via of the net ends a
        chain of bends.

        Inputs:
            own: the copper of the net that is there already.
            drawn: the tracks in it.
            vias: the vias of the track.
        """
        bends, reach = [], self.rules.vias.size // 2
        for part in track:
            if any(self._along(part, other) for other in drawn):
                return True
            at = part.start
            if any(
                GridRouter._intersects_box(at, at, item, 0)
                for item in own
                if item.kind == "pad" and part.layer in item.layers
            ) or any(math.dist((at.x, at.y), (via.x, via.y)) <= reach for via in vias):
                if GridRouter.staircase_count(bends):
                    return True
                bends = []
            bends.append(part)
        return bool(GridRouter.staircase_count(bends))

    @staticmethod
    def _along(part: Segment, earlier: Segment) -> bool:
        """Whether a piece of track and an earlier one overlap on one line."""
        line, first, last = _line(part)
        other, start, end = _line(earlier)
        return line == other and max(first, start) < min(last, end)

    def _via_clear(self, via: Point) -> bool:
        """Whether a via has room on every layer, also from the pads of the pair."""
        (cell,) = self._track._spatial_cells(via, via)
        return not any(
            GridRouter._intersects_box(via, via, item, margin)
            for item, margin in self._around_vias.get(cell, ())
        )


class PairLeg:
    """Finds the copper of a leg: straight, else along a centre line that it searches."""

    REACH = mm(3)
    LOOSE = mm(1.5)
    FIRST_EXPANSIONS = 8_000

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
        return min(found, key=lambda copper: sum(copper.lengths), default=None)

    def _reached(self, launch: Launch, lane: Lane) -> Launch | None:
        """The launch with the shortest straight run that reaches a lane between its
        pads."""
        if not launch.between(lane):
            return None
        half, reaches = self.room.rules.half, self._reaches(launch.ends)
        until = lane.ahead(launch.ends[0], 2 * reaches.stop)
        for reach in (0, *reaches):
            longer = replace(launch, reach=reach)
            tracks = coupled_tracks.start(longer, lane, half, until)
            # Only the launch counts here: the run along the lane is checked later.
            if tracks and self.room(PairCopper(tuple(track[:-1] for track in tracks))):
                return longer
        return None

    def _reaches(self, ends: tuple[Point, Point]) -> range:
        """The straight runs in nm to try ahead of two pads, longer for pads far apart."""
        first, second = ends
        distance = abs(first.x - second.x) + abs(first.y - second.y)
        return range(
            self.room.body.step, max(self.REACH, distance), self.room.body.step
        )

    def _exits(self, couple: Couple) -> Iterator[Exit]:
        """The ways out of a couple of pads that are clear."""
        room, body, rules = self.room, self.room.body, self.room.rules
        half, detours = rules.half, (0,)
        if rules.widest is not None:
            # A turn that keeps the largest gap can be too near the pads for the search,
            # which then starts this many steps further on.
            detours = 0, math.ceil(rules.pitch / body.step)
        for layer, heading in product(
            [layer for layer in room.layers if layer in couple.layers], couple.headings
        ):
            launch = Launch(couple.ends, layer, couple.room, heading)
            sides = launch.side, -launch.side
            axis = Lane.through(couple.middle, heading)
            yield from self._folded(launch, couple.middle)
            for launch, turn in product(self._starts(launch, axis), (0, 1, 7)):
                ahead = (heading + turn) % 8
                for detour, reach in product(detours, self._reaches(couple.ends)):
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
                        steps = (max(0, *meets) // stride + 1 + detour) * body.step
                        start = Point(start.x + dx * steps, start.y + dy * steps)
                    elif any(leads):
                        break
                    tracks = coupled_tracks.start(launch, lane, half, start)
                    beyond = lane.ahead(start, rules.pitch)
                    if (
                        tracks
                        and room(PairCopper(tracks))
                        and body.edge_clear(start, beyond, layer)
                    ):
                        yield Exit(launch, start, ahead)
                        break

    def _starts(self, launch: Launch, axis: Lane) -> Iterator[Launch]:
        """The launch from the middle of the pads and, when that is further apart than the
        rules allow, the one from places on the pads that are just as far apart.

        Two tracks that turn away from the pads are parallel before the turn. ``axis`` is
        the line between them.
        """
        yield launch
        rules, side = self.room.rules, launch.side
        if rules.widest is None:
            return
        half = (rules.widest + rules.width) // 2
        ends = tuple(
            axis.beside(way * half).foot(end)
            for way, end in zip((side, -side), launch.ends)
        )
        if launch.between(axis.beside(half)) and all(
            math.dist((at.x, at.y), (end.x, end.y)) <= launch.room
            for at, end in zip(ends, launch.ends)
        ):
            yield replace(launch, ends=ends, room=0)

    def _folded(self, launch: Launch, middle: Point) -> Iterator[Exit]:
        """The exits through the nearest vias and back below the pads.

        They swap the sides of the two nets, for a part that has them the other way
        round.
        """
        body, half = self.room.body, self.room.rules.half
        back = (launch.heading + 4) % 8
        lane = Lane.through(middle, launch.heading)
        launch = self._reached(launch, lane)
        for reach in self._reaches(launch.ends) if launch else ():
            place = self._on_grid(lane.ahead(middle, reach))
            if not body._inside_point(place, 0):
                return
            if body._index(place) in body.via_blocked:
                continue
            for vias in self._vias(place, Lane.through(place, back), -launch.side):
                stop = Launch(vias, launch.layer, 0, back)
                tracks = coupled_tracks(launch, [lane], stop, half)
                if tracks is None:
                    continue
                lead = PairCopper(tracks, tuple((via,) for via in vias))
                if self.room(lead):
                    for layer in self.room.layers:
                        if layer != launch.layer:
                            below = Launch(vias, layer, 0, back)
                            yield Exit(below, place, back, body.weights.via, lead)
                    return

    def _vias(self, place: Point, lane: Lane, side: int):
        """The two ways to set the pair of vias at a place of the centre line.

        One track runs straight into its via and the other makes a jog, so the tracks
        stay together up to the vias. ``side`` is that of the first net on the lane.
        """
        half, pitch = self.room.rules.half, self.room.rules.via_pitch
        for way in (1, -1):
            offsets = {way: way * (pitch - half), -way: -way * half}
            yield tuple(lane.beside(offsets[net]).foot(place) for net in (side, -side))

    def _on_grid(self, place: Point) -> Point:
        """The grid point nearest to a place."""
        body = self.room.body
        return Point(
            body.lower.x + round((place.x - body.lower.x) / body.step) * body.step,
            body.lower.y + round((place.y - body.lower.y) / body.step) * body.step,
        )

    def _searched(self, firsts: list[Couple], lasts: list[Couple]) -> PairCopper:
        """The cheapest leg along a centre line that the router finds, or
        PairBlocked."""
        rules, body = self.room.rules, self.room.body
        ends = []
        for couples in (firsts, lasts):
            self.room.apart = math.inf
            ends.append([way for couple in couples for way in self._exits(couple)])
            if not ends[-1]:
                part = couples[0].part
                raise PairBlocked(
                    f"no way was found to lead two tracks of {rules.width / 1e6:g} mm "
                    f"with a gap of {rules.gap / 1e6:g} mm away from the pads of {part}"
                    + self._too_wide,
                    part,
                )
        goals = {
            launch: [(way.start, way.launch.layer) for way in ways]
            for launch, ways in groupby(ends[1], key=lambda way: way.launch)
        }
        options = [
            (self._least_cost(first, last), number, False, first, last)
            for number, (first, last) in enumerate(product(*ends))
            if first.launch.side == -last.launch.side and first.start != last.start
        ]
        for expansions in (self.FIRST_EXPANSIONS, body.max_expansions):
            heapify(options)
            unknown, best = [], (math.inf, None)
            while options:
                least, number, aimed, first, last = option = heappop(options)
                if least >= best[0]:
                    break
                body.aim_at(goals[last.launch])
                if not aimed:
                    # The aim knows the walls and the layers that the distance ignores.
                    least = body.least_cost(first.start, first.launch.layer)
                    least += first.cost + last.cost
                    if least < math.inf:
                        heappush(options, (least, number, True, first, last))
                    continue
                try:
                    found = self._between(first, last, expansions)
                except NoGridRoute:
                    continue
                except SearchLimitReached:
                    unknown.append(option)
                    continue
                best = min(best, found, key=lambda leg: leg[0])
            if best[1]:
                return best[1]
            options = unknown
        raise PairBlocked(
            (
                "no way was found within the search limits"
                if options
                else "no way was found for both tracks side by side on "
                + " and ".join(self.room.layers)
            )
            + self._too_wide
        )

    @property
    def _too_wide(self) -> str:
        """What the reason adds when some tracks were refused only for their gap."""
        rules, apart = self.room.rules, self.room.apart
        if apart == math.inf:
            return ""
        return (
            f"; a custom rule allows a gap of {rules.widest / 1e6:g} mm at most, and some "
            f"ways need {round(apart / 1e6, 3):g} mm beside the pads or vias, which a "
            "later rule for the courtyards there can allow"
        )

    @staticmethod
    def _least_cost(first: Exit, last: Exit) -> float:
        """The cost of the shortest 45-degree track between two exits."""
        x, y = abs(first.start.x - last.start.x), abs(first.start.y - last.start.y)
        length = max(x, y) + (math.sqrt(2) - 1) * min(x, y)
        return length / 1e6 + first.cost + last.cost

    def _between(self, first: Exit, last: Exit, expansions: int):
        """The cost and the copper of the leg that joins two exits.

        Raises NoGridRoute when the grid has none and SearchLimitReached when the
        search gave up.
        """
        body, launch = self.room.body, first.launch
        body.initial_directions = frozenset({first.heading})
        body.final_directions = frozenset({(last.heading + 4) % 8})
        turned = launch.heading != first.heading
        body.initial_chain = staircase_history.follow(
            (launch.heading,) if turned else (), True
        )
        found = []

        def fits(route: Route) -> bool:
            """Keep the copper of a centre line when it fits."""
            copper = self._drawn(first, route, last)
            if not copper or not self.room(copper):
                return False
            found.append(copper)
            return True

        route = body.route(
            first.start,
            launch.layer,
            last.start,
            last.launch.layer,
            _expansion_budget=expansions,
            candidate_check=fits,
        )
        return route.cost + first.cost + last.cost, found[-1]

    def _drawn(self, first: Exit, route: Route, last: Exit) -> PairCopper | None:
        """The copper along a centre line, or None when one of its runs is too short."""
        sections = [
            list(parts)
            for _, parts in groupby(route.segments, key=lambda part: part.layer)
        ]
        return self._onward(sections, route.vias, first.launch, last, first.lead)

    def _onward(self, sections, changes, launch: Launch, last: Exit, copper):
        """The copper up to here and the rest of a leg, or None when it does not fit.

        Inputs:
            sections: the segments of the centre line, by layer.
            changes: the vias between the sections.
            launch: how the first section starts.
            copper: what is drawn already.
        """
        change = changes[0] if changes else None
        runs = [
            Lane.through(part.start, GridRouter._direction(part.start, part.end))
            for part in sections[0]
        ]
        # A short run next to vias can go: the bend behind it brings the tracks together.
        first, end = (
            range(1 + (vias and self._short(part)))
            for vias, part in (
                (any(copper.vias), sections[0][0]),
                (bool(change or any(last.lead.vias)), sections[0][-1]),
            )
        )
        side = launch.side
        for skipped, cut in product(first, end):
            body = runs[skipped : len(runs) - cut]
            if not body:
                continue
            for vias in self._vias(change.at, runs[-1], side) if change else ((),):
                stop = last.launch
                if change:
                    ahead = runs[-1].heading
                    stop = Launch(vias, change.from_layer, 0, (ahead + 4) % 8)
                tracks = coupled_tracks(launch, body, stop, self.room.rules.half)
                if tracks is None:
                    continue
                here = PairCopper(tracks, tuple((via,) for via in vias) or ((), ()))
                if not self.room(here):
                    continue
                if not change:
                    return copper + here + last.lead.reverse()
                onward = Launch(vias, change.to_layer, 0, ahead)
                if rest := self._onward(
                    sections[1:], changes[1:], onward, last, copper + here
                ):
                    return rest
        return None

    def _short(self, part: Segment) -> bool:
        """Whether two tracks may run along a segment without being side by side."""
        length = math.dist((part.start.x, part.start.y), (part.end.x, part.end.y))
        return length <= self.LOOSE
