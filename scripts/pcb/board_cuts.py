"""board_cuts.py: build the cut count of a KiCad board and report its certificate.

Every approximation errs toward a weaker bound: a cell counts as free for a net
when a track of its rules could centre within a step of it or it lies near one
of the net's own pads, pad boxes are grown by a cell, the track spacing is the
smallest any pair of nets could need, and nets that own a zone are left out
because a zone can join their pads without a track.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import contextlib
import hashlib
import itertools
import json
import os
import tempfile
from pathlib import Path

from core.paths import CACHE_ENV
from core.pcb_io import net_classes
from pcb.cut_certificate import (
    Box,
    CutCertificate,
    CutFamily,
    CutProblem,
    CutWeights,
)
from pcb.route_optimizer import Point, mm
from pcb.routability import GridModel


class BoardCuts:
    """The cut certificate of a board with its parts in place."""

    MAX_MASK_CELLS = 50_000_000
    MAX_PAIR_PARTS = 12
    NO_NET = "\x00cut"
    BUCKET = 32

    def __init__(
        self, board, *, policy=None, critical_nets=(), step=mm(0.05), footprints=None
    ):
        """Read the board into a grid model.

        Inputs:
            board: Loaded KiCad board.
            policy: Routing policy, or None. Its route layers, widths, clearances
                and exclude_nets apply.
            critical_nets: Nets whose reference corridors count as obstacles.
            step: Smallest grid pitch in nanometres. A finer grid rounds the gaps
                less and so gives a tighter bound, at more cost.
            footprints: Footprint UUID to None to leave that part's pads out.
        """
        self.board, self.policy = board, policy or {}
        self.critical_nets, self.footprints = critical_nets, footprints
        self.model = GridModel(
            board,
            policy=policy,
            critical_nets=critical_nets,
            step=step,
            footprints=footprints,
        )
        self.masks, self.net_rules = {}, {}

    def rules(self, net: str) -> tuple[int, int, int, int]:
        """The net's routing rules, read once: leaving parts out does not change them.

        Outputs:
            Track width, clearance, via diameter and via drill in nanometres.
        """
        if net not in self.net_rules:
            self.net_rules[net] = self.model.rules(net)
        return self.net_rules[net]

    def pads(self, without=()) -> dict[str, list]:
        """The pads of each net the count can judge, by net name.

        A net is judged when it has more than one pad and a net class, owns no zone
        and is not in the policy's exclude_nets.

        Inputs:
            without: Footprint UUIDs whose pads are left out.
        """
        zoned = {str(zone.GetNetname()) for zone in self.board.Zones()}
        skipped = zoned | set(self.policy.get("exclude_nets", []))
        found = {}
        for part in self.model.parts():
            if part.m_Uuid.AsString() in without:
                continue
            for pad in part.Pads():
                name = str(pad.GetNetname())
                if name and not name.startswith("unconnected-") and name not in skipped:
                    found.setdefault(name, []).append(pad)
        judged = {}
        for name in sorted(n for n, pads in found.items() if len(pads) > 1):
            try:
                self.rules(name)
            except ValueError:
                continue
            judged[name] = found[name]
        return judged

    def nets(self) -> list[str]:
        """Sorted nets the count can judge."""
        return list(self.pads())

    def box(self, pad, grow: int = 1) -> Box:
        """The pad's bounding box in grid cells, rounded outward and grown.

        Inputs:
            pad: Pad of the board.
            grow: Cells added on every side.
        """
        step, (left, top, right, bottom) = self.model.step, self.model.outline
        bounds = pad.GetBoundingBox()
        return Box(
            max(0, (bounds.GetX() - left) // step - grow),
            max(0, (bounds.GetY() - top) // step - grow),
            min((right - left) // step, -(-(bounds.GetRight() - left) // step) + grow),
            min((bottom - top) // step, -(-(bounds.GetBottom() - top) // step) + grow),
        )

    def reach(self, rule, shape=None) -> int:
        """How far in nanometres an obstacle can block centres of a track of the rule.

        The track's half width plus the larger of the rule's clearance and the
        obstacle's own clearance, such as a hole clearance, plus two grid steps.
        """
        own = shape.min_track_clearance if shape is not None else 0
        return rule[0] // 2 + max(rule[1], own) + 2 * self.model.step

    def cells(self, lower, upper, grow: int) -> Box:
        """The cells of a box in nanometres grown by a distance, rounded outward."""
        step, (left, top, right, bottom) = self.model.step, self.model.outline
        return Box(
            max(0, (lower.x - grow - left) // step),
            max(0, (lower.y - grow - top) // step),
            min((right - left) // step, -(-(upper.x + grow - left) // step)),
            min((bottom - top) // step, -(-(upper.y + grow - top) // step)),
        )

    def shapes(self, without=()) -> dict[str, list]:
        """The pad obstacles of the board by net, leaving out the given parts."""
        found = {}
        for owner, shapes in self.model.obstacles.pads.items():
            if owner in without:
                continue
            for shape in shapes:
                found.setdefault(shape.net, []).append(shape)
        return found

    def mask(self, rule) -> tuple:
        """The blocked cells of a rule set with every pad an obstacle, built once.

        Outputs:
            The grid's low corner in nanometres, its size in cells, and the blocked
            cells of each routed layer. One mask per rule set is kept, not one per
            net: a net's own pads are reopened by their boxes instead.
        """
        if rule not in self.masks:
            router = self.model.grid(self.NO_NET, *rule)
            self.masks[rule] = (
                router.lower.x,
                router.lower.y,
                router.nx,
                router.ny,
                {name: frozenset(router.blocked[name]) for name in self.model.layers},
            )
        return self.masks[rule]

    def opened(self, rule, parts) -> dict[str, set]:
        """The cells of a rule's mask that leaving parts out would unblock.

        Only a window around the parts' pad obstacles, grown by how far each can
        block, is recomputed, once with the parts and once without, on the mask's
        own grid.

        Inputs:
            rule: Rule set of the mask.
            parts: Footprints to leave out.
        Outputs:
            For each routed layer, the unblocked cells in the mask's coordinates.
        """
        x0, y0, columns, rows, _ = self.mask(rule)
        step, found = self.model.step, {name: set() for name in self.model.layers}
        skip = tuple(part.m_Uuid.AsString() for part in parts)
        for owner in skip:
            shapes = self.model.obstacles.pads.get(owner, ())
            if not shapes:
                continue
            reach = max(self.reach(rule, shape) for shape in shapes) + 2 * step
            low = (
                max(0, (min(s.lower.x for s in shapes) - reach - x0) // step),
                max(0, (min(s.lower.y for s in shapes) - reach - y0) // step),
            )
            high = (
                min(columns - 1, (max(s.upper.x for s in shapes) + reach - x0) // step),
                min(rows - 1, (max(s.upper.y for s in shapes) + reach - y0) // step),
            )
            if low[0] >= high[0] or low[1] >= high[1]:
                continue
            window = (
                Point(x0 + low[0] * step, y0 + low[1] * step),
                Point(x0 + high[0] * step, y0 + high[1] * step),
            )
            before = self.model.grid(self.NO_NET, *rule, window=window)
            after = self.model.grid(self.NO_NET, *rule, window=window, skip=skip)
            for name in self.model.layers:
                found[name].update(
                    (x + low[0], y + low[1])
                    for x, y in before.blocked[name] - after.blocked[name]
                )
        return found

    def problem(self, without=()) -> CutProblem:
        """The board as a cut problem on a grid anchored at the outline's corner.

        Inputs:
            without: Footprints left out of the pads and the obstacles.
        """
        model = self.model
        step, (left, top, right, bottom) = model.step, model.outline
        pads = self.pads({part.m_Uuid.AsString() for part in without})
        rules = {net: self.rules(net) for net in pads}
        masks = {rule: self.mask(rule) for rule in set(rules.values())}
        opened = {rule: self.opened(rule, without) for rule in masks}
        # A net's own pads do not block it: reopen every cell their copper could have blocked.
        buckets, shapes = {}, self.shapes({part.m_Uuid.AsString() for part in without})
        for net in pads:
            for shape in shapes.get(net, ()):
                halo = self.cells(
                    shape.lower, shape.upper, self.reach(rules[net], shape)
                )
                for bx in range(halo.x0 // self.BUCKET, halo.x1 // self.BUCKET + 1):
                    for by in range(halo.y0 // self.BUCKET, halo.y1 // self.BUCKET + 1):
                        buckets.setdefault((bx, by), []).append((net, halo))
        prepared = {}

        def clear(rule, layer: int, x: int, y: int) -> bool:
            """Whether a track of the rule may centre within a step of the cell."""
            x0, y0, columns, rows, blocked = masks[rule]
            column, row = (left + x * step - x0) // step, (top + y * step - y0) // step
            name = model.layers[layer]
            taken, freed = blocked[name], opened[rule][name]
            return any(
                0 <= cx < columns
                and 0 <= cy < rows
                and ((cx, cy) not in taken or (cx, cy) in freed)
                for cx in (column, column + 1)
                for cy in (row, row + 1)
            )

        def free_any(nets: tuple[str, ...], layer: int, x: int, y: int) -> bool:
            """Whether the cell is free for at least one of the nets."""
            if nets not in prepared:
                prepared[nets] = ({rules[net] for net in nets}, set(nets))
            kinds, names = prepared[nets]
            return any(clear(rule, layer, x, y) for rule in kinds) or any(
                net in names and halo.x0 <= x <= halo.x1 and halo.y0 <= y <= halo.y1
                for net, halo in buckets.get((x // self.BUCKET, y // self.BUCKET), ())
            )

        def free(net: str, layer: int, x: int, y: int) -> bool:
            """Whether the net may centre a track within a step of the cell."""
            return free_any((net,), layer, x, y)

        return CutProblem(
            (right - left) // step + 1,
            (bottom - top) // step + 1,
            len(model.layers),
            step,
            # Two tracks of nets a and b sit at least wa/2 + wb/2 + max(ca, cb) apart.
            # The spacing is physical: it must not grow with a coarser grid.
            max(
                1,
                min(r[0] for r in rules.values()) + min(r[1] for r in rules.values()),
            )
            if rules
            else 1,
            free,
            {net: tuple(self.box(pad) for pad in items) for net, items in pads.items()},
            free_any,
            self.groups(pads),
            {net: (rule[0], rule[1]) for net, rule in rules.items()},
        )

    def groups(self, pads: dict[str, list]) -> tuple[Box, ...]:
        """The box around each part's judged pads, for parts with more than one.

        Inputs:
            pads: The judged pads by net, as from ``pads``.
        """
        parts = {}
        for items in pads.values():
            for pad in items:
                parts.setdefault(pad.GetParentFootprint().m_Uuid.AsString(), []).append(
                    self.box(pad)
                )
        found = [
            Box(
                min(box.x0 for box in boxes),
                min(box.y0 for box in boxes),
                max(box.x1 for box in boxes),
                max(box.y1 for box in boxes),
            )
            for boxes in parts.values()
            if len(boxes) > 1
        ]
        return tuple(sorted(found, key=lambda box: (box.x0, box.y0, box.x1, box.y1)))

    def mask_cells(self, step: int | None = None) -> int:
        """The cells of the blocked-cell masks: rule sets times layers times grid cells.

        Inputs:
            step: Grid step in nanometres, or None for this search's step.
        """
        step = step or self.model.step
        left, top, right, bottom = self.model.outline
        return (
            len({self.rules(net) for net in self.nets()})
            * len(self.model.layers)
            * ((right - left) // step + 1)
            * ((bottom - top) // step + 1)
        )

    def fitted(self, limit: int) -> "BoardCuts":
        """This search, or the same board on the finest coarser grid that fits.

        The finest step, in 0.01 mm increments, whose masks hold at most ``limit``
        cells is found by bisection on the exact count, or one cell spanning the
        board when none fits. A coarser grid rounds more gaps open, so its bound
        is weaker but still sound.
        """
        if self.mask_cells() <= limit:
            return self
        left, top, right, bottom = self.model.outline
        low = self.model.step // 10_000 + 1
        high = max(right - left, bottom - top) // 10_000 + 1
        while low < high:
            middle = (low + high) // 2
            if self.mask_cells(middle * 10_000) <= limit:
                high = middle
            else:
                low = middle + 1
        return BoardCuts(
            self.board,
            policy=self.policy,
            critical_nets=self.critical_nets,
            step=low * 10_000,
            footprints=self.footprints,
        )

    def report(self) -> dict:
        """Search the board for a cut certificate.

        Outputs:
            The grid step and track spacing in millimetres, the judged nets, the
            best certificate or None, its region in board millimetres, whether the
            recount confirmed it, the family of regions whose bounds add up and its
            recount, the fractionally weighted regions when they prove more than the
            family and their recount, the parts whose absence would lower the single bound, and an
            ``explanation`` of all this in plain sentences.
            No certificate does not show the board is routable. A board whose rule
            sets times grid cells exceed MAX_MASK_CELLS is searched on the finest
            coarser grid that fits, and ``coarsened_from_mm`` names the step asked
            for.
        """
        cuts = self.fitted(self.MAX_MASK_CELLS)
        if cuts is not self:
            report = cuts.report()
            report["coarsened_from_mm"] = self.model.step / 1e6
            report["explanation"] = CutExplanation()(report)
            return report
        problem = self.problem()
        search = CutCertificate(problem)
        positive = search.positive()
        found, family = search.best(positive), CutFamily(search)
        combined = family.best(positive)
        weights = CutWeights(search)
        weighted = weights.best(positive, combined)
        left, top = self.model.outline[:2]
        report = {
            "step_mm": problem.step_nm / 1e6,
            "pitch_mm": problem.pitch_nm / 1e6,
            "nets": sorted(problem.pads),
            "certificate": found,
            "region_mm": found
            and [
                (origin + cell * problem.step_nm) / 1e6
                for origin, cell in zip((left, top, left, top), found["region"])
            ],
            "verified": bool(found) and search.verify(found),
            "family": combined,
            "family_verified": bool(combined) and family.verify(combined),
            "weighted": weighted,
            "weighted_verified": bool(weighted) and weights.verify(weighted),
            "relief": self.relief(found) if found else [],
        }
        report["explanation"] = CutExplanation()(report)
        return report

    def relief(self, certificate: dict) -> list[dict]:
        """The parts whose absence would lower a certificate's bound.

        Only a part with a pad at the region's border can change its capacity, so
        only those are tried, and never a part on a crossing net: leaving that out
        removes the net, not the congestion. Each is left out in turn and the same
        region is recounted. When no single part helps and at most MAX_PAIR_PARTS
        are at the border, every pair is tried. This shows what moving parts clear
        of the region could gain, not what a given move does.

        Inputs:
            certificate: A certificate of this board.
        Outputs:
            For each part or pair that lowers the bound, the references and the
            recounted ``unroutable_at_least``, lowest bound first, then by reference.
        """
        region, crossing = Box(*certificate["region"]), set(certificate["crossing"])
        rules = [self.rules(net) for net in crossing]

        def at_border(footprint) -> bool:
            """Whether a pad obstacle of the part, with its reach, covers a border cell."""
            for shape in self.model.obstacles.pads.get(footprint.m_Uuid.AsString(), ()):
                reach = max(self.reach(rule, shape) for rule in rules)
                box = self.cells(shape.lower, shape.upper, reach)
                interior = (
                    region.x0 < box.x0
                    and box.x1 < region.x1
                    and region.y0 < box.y0
                    and box.y1 < region.y1
                )
                if not box.apart(region) and not interior:
                    return True
            return False

        def bound(parts) -> int:
            """The region's bound with the parts left out as well."""
            return CutCertificate(self.problem(parts)).certificate(region)[
                "unroutable_at_least"
            ]

        candidates = [
            footprint
            for footprint in self.model.parts()
            if not any(str(pad.GetNetname()) in crossing for pad in footprint.Pads())
            and at_border(footprint)
        ]
        limit = certificate["unroutable_at_least"]
        found = [(group, bound(group)) for group in ((part,) for part in candidates)]
        found = [item for item in found if item[1] < limit]
        if not found and len(candidates) <= self.MAX_PAIR_PARTS:
            pairs = itertools.combinations(candidates, 2)
            found = [(pair, bound(pair)) for pair in pairs]
            found = [item for item in found if item[1] < limit]
        return sorted(
            (
                {
                    "parts": sorted(str(part.GetReference()) for part in group),
                    "unroutable_at_least": value,
                }
                for group, value in found
            ),
            key=lambda item: (item["unroutable_at_least"], item["parts"]),
        )


class CutExplanation:
    """Plain-language sentences for a cut report, for people who do not read JSON."""

    def __call__(self, report: dict) -> list[str]:
        """Explain a report from ``BoardCuts.report``.

        Outputs:
            Sentences naming the crowded area in board millimetres, the nets that
            cannot all fit, the family and weighted totals when they prove more, and
            the parts whose
            move would help, or that no tested move did.
        """
        lines = []
        if report.get("coarsened_from_mm"):
            lines.append(
                f"The board was checked on a {report['step_mm']:.2f} mm grid instead "
                f"of {report['coarsened_from_mm']:.2f} mm to fit in memory, which can "
                "only find fewer crowded areas."
            )
        found = report.get("certificate")
        if not found:
            return lines + [
                "No area was found where the nets that must cross its edge outnumber "
                "the room for tracks. That does not prove the board can be routed."
            ]
        left, top, right, bottom = report["region_mm"]
        lines += [
            f"{len(found['crossing'])} nets ({', '.join(found['crossing'])}) must cross "
            f"the edge of the area from ({left:.2f}, {top:.2f}) mm to ({right:.2f}, "
            f"{bottom:.2f}) mm, which has room for {found['capacity']} tracks, so at "
            f"least {found['unroutable_at_least']} of them cannot be routed as placed."
        ]
        family = report.get("family")
        if family and family["unroutable_at_least"] > found["unroutable_at_least"]:
            lines.append(
                f"Counting {len(family['regions'])} crowded areas together, at least "
                f"{family['unroutable_at_least']} nets cannot be routed as placed."
            )
        weighted = report.get("weighted")
        if weighted:
            lines.append(
                f"Weighting {len(weighted['regions'])} crowded areas that share nets, "
                f"at least {weighted['unroutable_at_least']} nets cannot be routed as "
                "placed."
            )
        if report.get("relief"):
            best = report["relief"][0]
            lines.append(
                f"Moving {' and '.join(best['parts'])} clear of the area would lower "
                f"that count to {best['unroutable_at_least']}."
            )
        else:
            lines.append(
                "No tested move of one part, or of a pair of parts at its edge, "
                "lowered that count. Moves of more parts, the parts on the crossing "
                "nets and the outline were not searched."
            )
        return lines


class CutRelief:
    """The parts a cut certificate says to move for a net, remembered per placement."""

    STEP = mm(0.05)
    MAX_MASK_CELLS = 4_000_000
    MAX_FILES = 512
    FOLDER = (
        Path(os.environ.get(CACHE_ENV, tempfile.gettempdir())) / "autopcb-cut-relief"
    )

    def key(self, board, policy) -> str:
        """A digest of everything the certificate depends on.

        The parts' poses, every pad's net, net class, place and size, the net
        classes' track widths and clearances, the outline, the policy, the grid
        step and cell limit that choose the grid, and the kind of search, so
        files from an older search are not read.
        Tracks are left out: they do not change the certificate. The
        router runs each recovery in a fresh process, so the digest names a file
        that later processes can reuse.
        """
        pads = sorted(
            (
                pad.GetParentFootprint().m_Uuid.AsString(),
                str(pad.GetNumber()),
                str(pad.GetNetname()),
                str(pad.GetNetClassName()),
                pad.GetPosition().x,
                pad.GetPosition().y,
                pad.GetSize().x,
                pad.GetSize().y,
                pad.GetDrillSize().x,
                pad.GetOrientationDegrees(),
                pad.GetLayerSet().FmtHex(),
            )
            for pad in board.GetPads()
        )
        box = board.GetBoardEdgesBoundingBox()
        settings = board.GetDesignSettings()
        material = json.dumps(
            {
                "pads": pads,
                "outline": [box.GetX(), box.GetY(), box.GetRight(), box.GetBottom()],
                "edge": settings.m_CopperEdgeClearance,
                "hole": settings.m_HoleClearance,
                "classes": {
                    name: (item.GetTrackWidth(), item.GetClearance())
                    for name, item in net_classes(board).items()
                },
                "policy": policy or {},
                "step": self.STEP,
                "limit": self.MAX_MASK_CELLS,
                "kind": "family, crossing-net pitch, fitted grid",
            },
            sort_keys=True,
            default=str,
        )
        return hashlib.sha256(material.encode()).hexdigest()

    def regions(self, board, policy) -> list[dict]:
        """Search the board's cut family and the relief of each of its regions.

        The search runs at STEP, or on the finest coarser grid whose masks fit
        MAX_MASK_CELLS: a coarse grid rounds narrow pockets between pads open and
        can miss their regions.

        Outputs:
            One entry per family region: its crossing nets and the references of
            the parts whose absence would lower its bound. Empty when the board has
            no certificate.
        """
        cuts = BoardCuts(board, policy=policy, step=self.STEP).fitted(
            self.MAX_MASK_CELLS
        )
        search = CutCertificate(cuts.problem())
        family = CutFamily(search).best(search.positive())
        found = (
            [search.recount(region) for region in family["regions"]] if family else []
        )
        return [
            {
                "crossing": item["crossing"],
                "parts": sorted(
                    {ref for entry in cuts.relief(item) for ref in entry["parts"]}
                ),
            }
            for item in found
        ]

    def __call__(self, board, policy, net: str) -> frozenset[str]:
        """References of the parts whose absence would relieve the net's cuts.

        The certificate depends on the parts and the policy, not on the tracks, so
        its family is searched once per placement and kept in a file under FOLDER. A
        low cell limit keeps it cheap inside the router: a board over the limit at
        the coarsest step gives no parts.

        Inputs:
            board: Loaded KiCad board.
            policy: Routing policy, or None.
            net: Net the router could not complete.
        Outputs:
            The relief parts of every family region that names the net as
            crossing, else an empty set.
        """
        path = self.FOLDER / f"{self.key(board, policy)}.json"
        try:
            known = json.loads(path.read_text(encoding="utf-8"))
            os.utime(path)
        except (OSError, ValueError):
            known = self.regions(board, policy)
            # On a shared computer the folder can belong to another account.
            with contextlib.suppress(OSError):
                self.FOLDER.mkdir(parents=True, exist_ok=True)
                partial = path.with_suffix(f".{os.getpid()}.tmp")
                partial.write_text(json.dumps(known), encoding="utf-8")
                os.replace(partial, path)
                self.prune()
        return frozenset(
            ref for item in known if net in item["crossing"] for ref in item["parts"]
        )

    def prune(self) -> None:
        """Delete the least recently used files beyond MAX_FILES.

        Reading a file refreshes its time, so the placements still being routed
        stay. A file another process removed first is skipped.
        """
        files = []
        for path in self.FOLDER.glob("*.json"):
            try:
                files.append((path.stat().st_mtime, path))
            except OSError:
                pass
        for _, path in sorted(files, reverse=True)[self.MAX_FILES :]:
            path.unlink(missing_ok=True)


cut_relief = CutRelief()
