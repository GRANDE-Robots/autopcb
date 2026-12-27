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
from pcb.net_routing.workflow import configurations
from pcb.route_cli import campaign_changes
from pcb.route_native import read_native_obstacles
from pcb.route_optimizer import (
    GridRouter,
    Obstacle,
    Point,
    Route,
    SearchBudgetExceeded,
    Via,
    mm,
)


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


class PairParts:
    """Finds the parts that a pair has to join, with the pads where a leg can start."""

    SPREAD = 1.2
    TOGETHER = mm(3)

    def __call__(
        self, board, nets: tuple[str, str], layers: tuple[str, ...]
    ) -> list[list[Couple]]:
        """List the couples of pads of each part, in the order of their references.

        Two parts with one of the nets each count as one when they stand together, such
        as the series resistors or the coupling capacitors of a pair.

        Inputs:
            board: loaded board.
            nets: names of the two nets.
            layers: copper layers that the pair may use.
        """
        parts, single = [], ([], [])
        for footprint in sorted(
            board.GetFootprints(), key=lambda footprint: footprint.GetReference()
        ):
            pads = [self._pads(board, footprint, net, layers) for net in nets]
            if all(pads):
                parts.append(self._couples(footprint.GetReference(), *pads))
                continue
            for own, side in zip(pads, single):
                if own:
                    side.append((footprint.GetReference(), own))
        beside = sorted(
            (
                (self._apart(couples[0]), first, last, couples)
                for (first, (a, pads)), (last, (b, others)) in product(
                    *map(enumerate, single)
                )
                if (couples := self._couples(f"{a} and {b}", pads, others, True))
            ),
            key=lambda choice: choice[:3],
        )
        used = set(), set()
        for apart, first, last, couples in beside:
            if apart <= self.TOGETHER and not (first in used[0] or last in used[1]):
                used[0].add(first)
                used[1].add(last)
                parts.append(couples)
        return [couples for couples in parts if couples]

    @staticmethod
    def _apart(couple: Couple) -> float:
        """The distance between the pads of a couple in nm."""
        first, second = couple.ends
        return math.dist((first.x, first.y), (second.x, second.y))

    @classmethod
    def _couples(
        cls, part: str, firsts: list, seconds: list, apart: bool = False
    ) -> list[Couple]:
        """The couples of pads that are about as close as the closest, nearest first."""
        inner = len(firsts) + len(seconds) > 2
        couples = [
            Couple(part, shared, (first, second), min(room, other), inner, apart)
            for (first, layers, room), (second, others, other) in product(
                firsts, seconds
            )
            if (shared := tuple(layer for layer in layers if layer in others))
        ]
        couples.sort(key=cls._apart)
        return [
            couple
            for couple in couples
            if cls._apart(couple) <= cls.SPREAD * cls._apart(couples[0])
        ]

    @staticmethod
    def _pads(board, footprint, net: str, layers) -> list[tuple]:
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
                rooms.append(min(size.x, size.y) // 2 if centred else 0)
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
    CELLS = 10**7

    def __call__(
        self,
        rules: PairRules,
        parts: list[list[Couple]],
        obstacles: list[Obstacle],
        layers: tuple[str, ...],
        check_budget: Callable[[], None],
    ) -> tuple[list[PairLegCopper], dict[str, str]]:
        """Find the legs.

        Inputs:
            parts: the couples of pads of each part.
            obstacles: the board's copper, with each other net's own clearance in it.
            layers: copper layers that the legs may use.
            check_budget: raises SearchBudgetExceeded when the time is up. The legs that
                are there then stay.
        Outputs:
            At least one leg, and the reason why none reaches a part, by the name of
            each part that is not near the largest group of joined parts. Raises
            PairBlocked with the first reason when there is no leg.
        """
        late = "no way was found within the time limit"
        legs, reasons = [], {}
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
                for number in (first, last):
                    reasons.setdefault(number, str(error))
                continue
            except SearchBudgetExceeded:
                reasons.setdefault(first, late)
                break
            legs.append(PairLegCopper(couples[0][0].part, couples[1][0].part, copper))
            obstacles = [*obstacles, *self._obstacles(rules, copper, layers)]
            joined[first] |= joined[last]
            for number in joined[first]:
                joined[number] = joined[first]
        if not legs:
            raise PairBlocked(
                next(iter(reasons.values()))
                if reasons
                else "no two parts have pads of both nets on one layer"
            )
        group = max(joined, key=len)
        names = {parts[number][0].part for number in group}
        drawn = [
            obstacle
            for leg in legs
            if leg.first in names
            for obstacle in self._obstacles(rules, leg.copper, layers)
        ]
        return legs, {
            couples[0].part: reasons.get(number, late)
            for number, couples in enumerate(parts)
            if number not in group and not self._near(rules.nets, couples, drawn)
        }

    @classmethod
    def _near(cls, nets, couples: list[Couple], drawn: list[Obstacle]) -> bool:
        """Whether drawn copper of both nets is near two pads of a part."""
        return any(
            all(
                any(
                    obstacle.net == net
                    and GridRouter._intersects_box(end, end, obstacle, cls.NEAR)
                    for obstacle in drawn
                )
                for net, end in zip(nets, couple.ends)
            )
            for couple in couples
        )

    @staticmethod
    def _order(parts: list[list[Couple]], ends: tuple[int, int]) -> tuple[bool, float]:
        """Whether a leg only branches off, and the distance in nm that it bridges."""
        both = [parts[number] for number in ends]
        return any(couples[0].apart for couples in both), min(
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
        step = cls.STEP
        while True:
            lower = Point(*((min(v) - cls.MARGIN) // step for v in (columns, rows)))
            upper = Point(*((max(v) + cls.MARGIN) // step + 1 for v in (columns, rows)))
            cells = (upper.x - lower.x + 1) * (upper.y - lower.y + 1) * layers
            if cells <= cls.CELLS:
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
        gaps = {
            "min_track_clearance": vias.apart - vias.size // 2,
            "min_via_clearance": vias.pitch - vias.size,
        }
        return [
            obstacle
            for net, track, places in zip(rules.nets, copper.tracks, copper.vias)
            for obstacle in (
                *(
                    capsule(part.start, part.end, rules.width, (part.layer,), net)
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
            the length of both tracks. ``unreached`` has the reason for each part that
            the legs miss by far. Raises PairBlocked when there is no leg.
        """
        import pcbnew

        _, nets, limits = configurations(request)
        layers = tuple(
            layer
            for layer in self.OUTER
            if all(layer in net.get("layers", self.OUTER) for net in nets.values())
        )
        rules = PairRules(
            tuple(pair["nets"]),
            *(pair[f"{name}_nm"] for name in ("width", "gap", "between", "clearance")),
            PairVias(**pair["vias_nm"]),
        )
        budget = Budget(limits)
        board = pcbnew.LoadBoard(str(source))
        native = read_native_obstacles(source, rules.nets[0], assume_refill=True)
        legs, unreached = pair_tree(
            rules,
            pair_parts(board, rules.nets, layers),
            self._with_class_clearances(board, native.obstacles, rules.nets),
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
                    "lengths_mm": list(map(self._length, leg.copper.tracks)),
                }
                for leg in legs
            ],
            "unreached": unreached,
        }

    @staticmethod
    def _length(track) -> float:
        """The length of a track in mm, to the micrometre."""
        return round(
            sum(math.dist((s.start.x, s.start.y), (s.end.x, s.end.y)) for s in track)
            / 1e6,
            3,
        )

    @staticmethod
    def _with_class_clearances(board, obstacles, nets) -> list[Obstacle]:
        """Obstacles that also ask for the clearance of their own net's class."""
        clearances = {
            str(name): net.GetNetClassSlow().GetClearance()
            for name, net in board.GetNetsByName().items()
            if str(name) not in nets
        }
        return [
            replace(
                item,
                min_track_clearance=max(item.min_track_clearance, clearances[item.net]),
                min_via_clearance=max(item.min_via_clearance, clearances[item.net]),
            )
            if item.net in clearances
            else item
            for item in obstacles
        ]


pair_search = PairSearch()
