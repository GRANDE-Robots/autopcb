"""pair_tree.py: join the parts of a coupled pair with two tracks side by side.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from itertools import combinations, product
import math
from pathlib import Path
from typing import ClassVar

from pcb.net_routing.model import Budget
from pcb.net_routing.native import Snapshot
from pcb.net_routing.pair_leg import (
    Couple,
    LegRoom,
    PairBlocked,
    PairCopper,
    PairLeg,
    PairRules,
    PairVias,
)
from pcb.net_routing.recovery import search_key
from pcb.net_routing.rules import RoutingRules
from pcb.net_routing.workflow import configurations
from pcb.route_cli import campaign_changes
from pcb.route_native import read_native_obstacles
from pcb.grid.copper import Via
from pcb.grid.obstacle import Obstacle
from pcb.grid.points import Point
from pcb.grid.route import Route, SearchBudgetExceeded
from pcb.grid.router import GridRouter
from pcb.grid.units import mm


@dataclass(frozen=True)
class PairLegCopper:
    """The copper of one leg and the parts that it joins.

    Inputs:
        first, last: references of the parts.
        copper: its tracks and vias, from the first part to the last.
    """

    first: str
    last: str
    copper: PairCopper


class PairOutOfTime(PairBlocked):
    """The time limit ended the search before it found a leg."""


class PairParts:
    """Finds the parts that a pair has to join, with the pads where a leg can start."""

    SPREAD = 1.2
    TOGETHER = mm(3)

    def __call__(
        self, board, nets: tuple[str, str], layers: tuple[str, ...]
    ) -> tuple[list[list[Couple]], dict[str, list[tuple[str, Point]]]]:
        """List the parts of a pair.

        Two parts with one of the nets each count as one when they stand together, such
        as the series resistors or the coupling capacitors of a pair.

        Inputs:
            board: loaded board.
            nets: names of the two nets.
            layers: copper layers that the pair may use.
        Outputs:
            The couples of pads of each part, in the order of their references, and the
            net and the position of each pad of the parts without one, by reference.
        """
        parts, single = [], ([], [])
        for footprint in sorted(
            board.GetFootprints(), key=lambda footprint: footprint.GetReference()
        ):
            pads = [self._pads(board, footprint, net, layers) for net in nets]
            if couples := self._couples(footprint.GetReference(), *pads):
                parts.append(couples)
                continue
            for own, side in zip(pads, single):
                if own:
                    side.append((footprint.GetReference(), own))
        beside = sorted(
            (
                (couples[0].distance, first, last, couples)
                for (first, (a, pads)), (last, (b, others)) in product(
                    *map(enumerate, single)
                )
                if (couples := self._couples(f"{a} and {b}", pads, others, True))
            ),
            key=lambda choice: choice[:3],
        )
        used = set(), set()
        for distance, first, last, couples in beside:
            if distance <= self.TOGETHER and not (first in used[0] or last in used[1]):
                used[0].add(first)
                used[1].add(last)
                parts.append(couples)
        alone = {}
        for net, side, taken in zip(nets, single, used):
            for number, (part, pads) in enumerate(side):
                if number not in taken:
                    alone.setdefault(part, []).extend((net, at) for at, *_ in pads)
        return parts, alone

    @classmethod
    def _couples(
        cls, part: str, firsts: list, seconds: list, two_parts: bool = False
    ) -> list[Couple]:
        """The couples of pads that are about as close as the closest, nearest first."""
        couples = [
            Couple(part, shared, (first, second), min(room, other), two_parts)
            for (first, layers, room), (second, others, other) in product(
                firsts, seconds
            )
            if (shared := tuple(layer for layer in layers if layer in others))
        ]
        couples.sort(key=lambda couple: couple.distance)
        return [
            couple
            for couple in couples
            if couple.distance <= cls.SPREAD * couples[0].distance
        ]

    @classmethod
    def _pads(cls, board, footprint, net: str, layers) -> list[tuple]:
        """The position, the layers and the room of each pad of a net on a part.

        A track may end anywhere within the room of the position. There is none on a pad
        whose copper need not surround its position evenly.
        """
        import pcbnew

        even = (
            pcbnew.PAD_SHAPE_CIRCLE,
            pcbnew.PAD_SHAPE_OVAL,
            pcbnew.PAD_SHAPE_RECT,
            pcbnew.PAD_SHAPE_ROUNDRECT,
        )
        found = []
        for pad in footprint.Pads():
            own = [name for name in layers if pad.IsOnLayer(board.GetLayerID(name))]
            if pad.GetNetname() != net or not own:
                continue
            rooms = []
            for layer in map(board.GetLayerID, own):
                size, offset = pad.GetSize(layer), pad.GetOffset(layer)
                centred = pad.GetShape(layer) in even and not (offset.x or offset.y)
                room = min(size.x, size.y) // 2 - LegRoom.RIM
                rooms.append(max(0, room) if centred else 0)
            at = pad.GetPosition()
            found.append((Point(at.x, at.y), tuple(own), min(rooms)))
        return found


class PairTree:
    """Joins the parts of a pair with legs, the two nearest parts first.

    Parts with both nets come before two parts with one each, such as test points, which
    only branch off. A part that no leg reaches does not keep the others apart.
    """

    # Pads this near to the legs may be joined by single tracks.
    NEAR = mm(3)
    MARGIN = mm(5)
    STEP = mm(0.1)
    LATE = "no way was found within the time limit"
    SINGLE = "it has a pad of only one of the two nets, 3 mm or more from its tracks"

    def __call__(
        self,
        rules: PairRules,
        parts: list[list[Couple]],
        single: dict[str, list[tuple[str, Point]]],
        obstacles: list[Obstacle],
        layers: tuple[str, ...],
        check_budget: Callable[..., None],
    ) -> tuple[list[PairLegCopper], dict[str, str]]:
        """Find the legs.

        Inputs:
            parts, single: what ``PairParts`` lists.
            obstacles: the board's copper, with each other net's own clearance in it.
            layers: copper layers that the legs may use.
            check_budget: raises SearchBudgetExceeded when the time is up. The legs that
                are there then stay.
        Outputs:
            At least one leg, and the reason why none reaches a part, by the name of
            each part that is not near the largest group of joined parts. Raises
            PairBlocked with the first reason when there is no leg, and PairOutOfTime
            when the time was up before the first one.
        """
        legs, blocked = [], []
        joined = [{number} for number in range(len(parts))]
        ends = combinations(range(len(parts)), 2)
        for first, last in sorted(ends, key=lambda two: self._order(parts, two)):
            if last in joined[first]:
                continue
            couples = parts[first], parts[last]
            window, step = self.window([*couples[0], *couples[1]], len(layers))
            try:
                copper = PairLeg(
                    LegRoom(rules, obstacles, layers, window, step, check_budget)
                )(*couples)
            except PairBlocked as error:
                blocked.append(({first, last}, error))
                continue
            except SearchBudgetExceeded as error:
                if not legs:
                    raise PairOutOfTime(
                        f"{self.LATE}; to try it again, resume the run on the command "
                        "line with more --seconds"
                    ) from error
                break
            legs.append(PairLegCopper(couples[0][0].part, couples[1][0].part, copper))
            obstacles = [*obstacles, *self._obstacles(rules, copper, layers)]
            joined[first] |= joined[last]
            for number in joined[first]:
                joined[number] = joined[first]
        if not legs:
            raise (
                blocked[0][1]
                if blocked
                else PairBlocked("no two parts have pads of both nets on one layer")
            )
        group = max(joined, key=len)
        names = {parts[number][0].part for number in group}
        drawn = [
            obstacle
            for leg in legs
            if leg.first in names
            for obstacle in self._obstacles(rules, leg.copper, layers)
        ]
        unreached = {
            couples[0].part: self._reason(number, couples[0].part, blocked)
            for number, couples in enumerate(parts)
            if number not in group
            and not any(
                self._near(zip(rules.nets, couple.ends), drawn) for couple in couples
            )
        }
        unreached.update(
            (part, self.SINGLE)
            for part, pads in single.items()
            if not any(self._near([pad], drawn) for pad in pads)
        )
        return legs, unreached

    def _reason(self, number: int, part: str, blocked: list) -> str:
        """Why no leg reaches a part: the first reason that is not about another part.

        Inputs:
            blocked: the numbers of two parts and the error, for each leg not found.
        """
        own = (error for ends, error in blocked if number in ends)
        first = min(own, key=lambda error: error.part not in (None, part), default=None)
        return str(
            first
            or f"{self.LATE}; a new run on the command line with more --seconds tries "
            "it again"
        )

    @classmethod
    def _near(cls, pads, drawn: list[Obstacle]) -> bool:
        """Whether drawn copper of its own net is near each pad.

        Inputs:
            pads: net and position of each pad.
        """
        return all(
            any(
                obstacle.net == net
                and GridRouter._intersects_box(at, at, obstacle, cls.NEAR)
                for obstacle in drawn
            )
            for net, at in pads
        )

    @staticmethod
    def _order(parts: list[list[Couple]], ends: tuple[int, int]) -> tuple[bool, float]:
        """Whether a leg only branches off, and the distance in nm that it bridges."""
        both = [parts[number] for number in ends]
        return any(couples[0].two_parts for couples in both), min(
            math.dist((a.middle.x, a.middle.y), (b.middle.x, b.middle.y))
            for a, b in product(*both)
        )

    @classmethod
    def window(
        cls, couples: list[Couple], layers: int
    ) -> tuple[tuple[Point, Point], int]:
        """The search area around some pads and the step of its grid in nm.

        Inputs:
            layers: number of copper layers of the grid.
        """
        columns, rows = zip(*((end.x, end.y) for one in couples for end in one.ends))
        margin = cls.MARGIN + round(max(one.distance for one in couples) / 2)
        step = cls.STEP
        while True:
            lower = Point(*((min(v) - margin) // step for v in (columns, rows)))
            upper = Point(*((max(v) + margin) // step + 1 for v in (columns, rows)))
            cells = (upper.x - lower.x + 1) * (upper.y - lower.y + 1) * layers
            if cells <= LegRoom.CELLS:
                corners = lower, upper
                return tuple(Point(p.x * step, p.y * step) for p in corners), step
            step += cls.STEP

    @staticmethod
    def _obstacles(rules: PairRules, copper: PairCopper, layers) -> list[Obstacle]:
        """The copper of a leg as obstacles to the next."""

        def capsule(start: Point, end: Point, width: int, on, net: str, **gaps):
            """The copper within half a width in nm of a line."""
            half = (width + 1) // 2
            low, high = (
                Point(pick(start.x, end.x) + grown, pick(start.y, end.y) + grown)
                for pick, grown in ((min, -half), (max, half))
            )
            line = {"centerline": (start, end), "copper_radius": half}
            return Obstacle(low, high, on, net, **line, **gaps)

        vias = rules.vias
        beside = {"min_via_clearance": vias.to_mate - vias.size // 2}
        gaps = {
            "min_track_clearance": vias.to_mate - vias.size // 2,
            "min_via_clearance": vias.pitch - vias.size,
        }
        return [
            obstacle
            for net, track, places in zip(rules.nets, copper.tracks, copper.vias)
            for obstacle in (
                *(
                    capsule(
                        part.start, part.end, rules.width, (part.layer,), net, **beside
                    )
                    for part in track
                ),
                *(capsule(at, at, vias.size, layers, net, **gaps) for at in places),
            )
        ]


pair_parts, pair_tree = PairParts(), PairTree()


class PairSearch:
    """Draws a pair on a saved board and proposes its copper for native validation."""

    OUTER: ClassVar = ("F.Cu", "B.Cu")

    def __call__(self, source: Path, pair: dict, request: dict) -> dict:
        """Search the legs of a pair.

        Inputs:
            source: board file beside its project file.
            pair: record of ``CoupledPairs``.
            request: net-planner request that holds both nets, for the copper layers and
                the time limit. Only the outer layers count, for which the pair's net
                class gives the width and the gap.
        Outputs:
            A result like that of the net planner, with the ``legs`` as the state of a
            run keeps them: the parts that each joins, its number of vias per net and
            the length of both tracks in mm. ``unreached`` has the reason for each part
            that the legs miss by far. Raises PairBlocked when there is no leg.
        """
        import pcbnew

        _, nets, limits = configurations(request)
        if any("electrical" in net for net in nets.values()):
            raise PairBlocked(
                "the routing policy sets electrical limits for it, which are not "
                "checked on a pair; route it by hand in KiCad"
            )
        layers = tuple(
            layer
            for layer in self.OUTER
            if all(layer in net.get("layers", self.OUTER) for net in nets.values())
        )
        budget = Budget(limits)
        board = pcbnew.LoadBoard(str(source))
        saved = RoutingRules.from_board(
            board, Path(board.GetFileName()).with_suffix(".kicad_dru")
        )
        profiles = {
            net: saved.profile(
                net,
                pair["width_nm"],
                pair["clearance_nm"],
                mate=(other, pair["mate_nm"]),
            )
            for net, other in zip(pair["nets"], reversed(pair["nets"]))
        }
        # Each obstacle has the clearance that it needs, which can be less than that of
        # the net class.
        least = min(profile.minimum_clearance for profile in profiles.values())
        rules = PairRules(
            tuple(pair["nets"]),
            *(pair[f"{name}_nm"] for name in ("width", "gap", "between")),
            least,
            PairVias(**{**pair["vias_nm"], "clearance": least}),
            saved.widest_gap(pair["nets"]),
        )
        native = read_native_obstacles(source, rules.nets[0], assume_refill=True)
        legs, unreached = pair_tree(
            rules,
            *pair_parts(board, rules.nets, layers),
            self._with_clearances(native.obstacles, rules, profiles, layers),
            layers,
            budget.check,
        )
        return {
            "status": "geometric_candidate_only",
            "scope": "partial_net_checkpoint",
            "source_sha256": native.source_sha256,
            "planner_sha256": Snapshot.tools(),
            "request_fingerprint": search_key(request),
            "order": list(rules.nets),
            "route_contracts": [
                {
                    "net": net,
                    "start": [track[0].start.x, track[0].start.y],
                    "start_layer": track[0].layer,
                    "end": [track[-1].end.x, track[-1].end.y],
                    "end_layer": track[-1].layer,
                }
                for leg in legs
                for net, track in zip(rules.nets, leg.copper.tracks)
            ],
            "unvalidated_campaign_changes": [
                change
                for leg in legs
                for net, track, places in zip(
                    rules.nets, leg.copper.tracks, leg.copper.vias
                )
                for change in campaign_changes(
                    Route(
                        track,
                        tuple(Via(at, *self.OUTER) for at in places),
                        (),
                        0,
                        0,
                        0,
                        0,
                    ),
                    net,
                    rules.width,
                    rules.vias.size,
                    rules.vias.drill,
                )
            ],
            "legs": [
                {
                    "from": leg.first,
                    "to": leg.last,
                    "vias": len(leg.copper.vias[0]),
                    "lengths_mm": [round(nm / 1e6, 3) for nm in leg.copper.lengths],
                }
                for leg in legs
            ],
            "unreached": unreached,
        }

    @staticmethod
    def _with_clearances(obstacles, rules, profiles, layers) -> list[Obstacle]:
        """Obstacles that also ask for the clearances of KiCad's net classes and custom
        rules to the pair.

        Inputs:
            obstacles: copper and keepouts of the board.
            rules: dimensions of the pair.
            profiles: the ``RoutingProfile`` of each net of the pair.
            layers: copper layers of its tracks.
        """
        vias = rules.vias
        result = []
        for item in obstacles:
            # Copper of one of the two nets only has to keep away from the other.
            others = [profiles[net] for net in rules.nets if net != item.net]
            result.append(
                replace(
                    item,
                    min_track_clearance=max(
                        item.min_track_clearance,
                        *(
                            p.clearance_beside(item, layers, rules.width)
                            for p in others
                        ),
                    ),
                    min_via_clearance=max(
                        item.min_via_clearance,
                        *(p.via_clearance(item, vias.size, vias.drill) for p in others),
                    ),
                )
            )
        return result


pair_search = PairSearch()
