"""cut_certificate.py: certify that some nets cannot all be routed, by counting a cut.

A net with one pad inside a rectangle of the board and another outside must cross
the rectangle's boundary. Tracks that cross the same free gap on one layer keep
a centre spacing, so each gap holds a bounded number of them. When more nets must
cross than the gaps hold, the difference is a lower bound on the nets no router
can complete while the parts stay in place. Several regions add up: the nets that
cross any of them, beyond the sum of their capacities, are unroutable too.
Weighting the regions with fractions proves more where bottlenecks share nets.
The bound is a necessary condition: a board with no certificate may still be
unroutable.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from fractions import Fraction
from typing import Callable


@dataclass(frozen=True)
class Box:
    """A rectangle of grid cells, both corners included.

    Inputs:
        x0, y0, x1, y1: Cell indices of the low and high corners.
    """

    x0: int
    y0: int
    x1: int
    y1: int

    def inside(self, other: "Box") -> bool:
        """Whether this box lies wholly within the other."""
        return (
            other.x0 <= self.x0
            and other.y0 <= self.y0
            and self.x1 <= other.x1
            and self.y1 <= other.y1
        )

    def apart(self, other: "Box") -> bool:
        """Whether the two boxes share no cell."""
        return (
            self.x1 < other.x0
            or other.x1 < self.x0
            or self.y1 < other.y0
            or other.y1 < self.y0
        )


@dataclass(frozen=True)
class CutProblem:
    """A routing grid reduced to what a cut count needs.

    Inputs:
        nx, ny: Grid size in cells.
        layers: Number of routed copper layers.
        step_nm: Grid pitch in nanometres.
        pitch_nm: Smallest centre spacing of two tracks of different nets on one
            layer, in nanometres. It must not exceed the true spacing of any pair,
            or the bound is unsound.
        free: ``free(net, layer, x, y)`` says whether a track centre of the net may
            lie on the cell. Calling a blocked cell free only weakens the bound.
        pads: Net name to the cell boxes of its pads.
        free_any: Optional faster ``free_any(nets, layer, x, y)`` that says whether
            the cell is free for at least one of the nets. It must agree with ``free``.
        groups: Cell boxes around pads that belong together, such as the pads of
            one part, tried as regions like single pads. They only add candidates.
        rules_nm: Optional track width and clearance of each net, in nanometres.
            A region's capacity then uses the spacing of its crossing nets alone.
    """

    nx: int
    ny: int
    layers: int
    step_nm: int
    pitch_nm: int
    free: Callable[[str, int, int, int], bool]
    pads: dict[str, tuple[Box, ...]]
    free_any: Callable[[tuple[str, ...], int, int, int], bool] | None = None
    groups: tuple[Box, ...] = ()
    rules_nm: dict[str, tuple[int, int]] | None = None

    def pitch(self, nets) -> int:
        """The smallest centre spacing of two tracks of the nets, in nanometres.

        Tracks of nets a and b sit at least (wa + wb) / 2 + max(ca, cb) apart, which
        is never less than the narrowest width plus the smallest clearance among
        the nets. Without rules for every net it is ``pitch_nm``.
        """
        nets = list(nets)
        if not nets or not self.rules_nm or any(n not in self.rules_nm for n in nets):
            return self.pitch_nm
        return max(
            1,
            min(self.rules_nm[n][0] for n in nets)
            + min(self.rules_nm[n][1] for n in nets),
        )


class CutCount:
    """Count the nets that must cross a rectangle and the tracks its boundary holds."""

    def __init__(self, problem: CutProblem):
        """Remember the problem."""
        self.problem = problem

    def crossing(self, region: Box) -> list[str]:
        """Sorted nets that need a track across the region's boundary.

        A net counts when it has a pad wholly inside the region and a pad wholly
        outside, and no pad that straddles the boundary: a straddling pad's own
        copper can carry the net across without a track.
        """
        return sorted(
            net
            for net, boxes in self.problem.pads.items()
            if any(box.inside(region) for box in boxes)
            and any(box.apart(region) for box in boxes)
            and all(box.inside(region) or box.apart(region) for box in boxes)
        )

    def sides(self, region: Box) -> list[list[tuple[int, int]]]:
        """The region's border cells that touch a cell outside it, one list per side.

        A side on the edge of the grid has nothing beyond it and is left out. Any
        path that leaves the region passes through one of these cells.
        """
        p, columns, rows = (
            self.problem,
            range(region.x0, region.x1 + 1),
            range(region.y0, region.y1 + 1),
        )
        sides = []
        if region.y0 > 0:
            sides.append([(x, region.y0) for x in columns])
        if region.y1 < p.ny - 1:
            sides.append([(x, region.y1) for x in columns])
        if region.x0 > 0:
            sides.append([(region.x0, y) for y in rows])
        if region.x1 < p.nx - 1:
            sides.append([(region.x1, y) for y in rows])
        return sides

    def gaps(self, region: Box) -> list[int]:
        """Lengths in cells of the free runs along the region's sides, on every layer.

        A cell is free when a track centre of at least one crossing net may lie on it.
        """
        lengths, nets = [], tuple(self.crossing(region))
        free, free_any = self.problem.free, self.problem.free_any
        for layer in range(self.problem.layers):
            for side in self.sides(region):
                run = 0
                for x, y in side:
                    if (
                        free_any(nets, layer, x, y)
                        if free_any
                        else any(free(net, layer, x, y) for net in nets)
                    ):
                        run += 1
                    elif run:
                        lengths.append(run)
                        run = 0
                if run:
                    lengths.append(run)
        return lengths

    def capacity(self, region: Box) -> int:
        """The most tracks of different nets that can cross the region's boundary.

        A free run of k cells allows centres over less than (k + 1) steps, so it
        holds at most floor((k + 1) * step / pitch) + 1 tracks. The pitch is that
        of the crossing nets: tracks of other nets only take room. Corner cells
        count on two sides, which only raises the capacity.
        """
        p = self.problem
        pitch = p.pitch(self.crossing(region))
        return sum((k + 1) * p.step_nm // pitch + 1 for k in self.gaps(region))


class CutCertificate:
    """Find and check rectangles whose boundary cannot carry the nets that must cross."""

    MARGINS = (0, 1, 2, 4, 8, 16)

    def __init__(self, problem: CutProblem):
        """Remember the problem."""
        self.problem, self.count = problem, CutCount(problem)

    def certificate(self, region: Box) -> dict:
        """State the count for one region.

        Outputs:
            The region as [x0, y0, x1, y1] in cells, the nets that must cross, the
            boundary capacity in tracks, and ``unroutable_at_least``: the crossing
            nets beyond the capacity, never below zero.
        """
        crossing, capacity = self.count.crossing(region), self.count.capacity(region)
        return {
            "region": [region.x0, region.y0, region.x1, region.y1],
            "crossing": crossing,
            "capacity": capacity,
            "unroutable_at_least": max(0, len(crossing) - capacity),
        }

    def regions(self) -> list[Box]:
        """Candidate rectangles: grown pads and groups and every cut across the board.

        Each pad and each group of pads, such as one part's, is boxed and grown by
        MARGINS cells: a group's box finds the escape bottleneck around a dense part
        that no single pad's box matches. Every column and every row also gives a
        cut that splits the board in two.
        """
        p = self.problem
        cuts = {Box(0, 0, x, p.ny - 1) for x in range(p.nx - 1)} | {
            Box(0, 0, p.nx - 1, y) for y in range(p.ny - 1)
        }
        grown = {
            Box(
                max(0, box.x0 - margin),
                max(0, box.y0 - margin),
                min(p.nx - 1, box.x1 + margin),
                min(p.ny - 1, box.y1 + margin),
            )
            for box in [*(box for boxes in p.pads.values() for box in boxes), *p.groups]
            for margin in self.MARGINS
        }
        return sorted(grown | cuts, key=lambda box: (box.x0, box.y0, box.x1, box.y1))

    def positive(self) -> list[dict]:
        """The certificates of the candidate regions that prove a net unroutable.

        Outputs:
            Certificates with a bound above zero, largest bound first and, for equal
            bounds, in region order.
        """
        found = [self.certificate(region) for region in self.regions()]
        return sorted(
            (item for item in found if item["unroutable_at_least"] > 0),
            key=lambda item: -item["unroutable_at_least"],
        )

    def best(self, positive: list[dict] | None = None) -> dict | None:
        """The certificate with the largest bound among the candidate regions.

        Inputs:
            positive: The output of ``positive``, when already computed.
        Outputs:
            The certificate, or None when no candidate proves any net unroutable.
            None does not show the board is routable.
        """
        found = self.positive() if positive is None else positive
        return found[0] if found else None

    def recount(self, region) -> dict | None:
        """The certificate of a stated region, or None when it is not a grid box.

        Inputs:
            region: A stated region, expected as [x0, y0, x1, y1] in cells.
        """
        p = self.problem
        if (
            not isinstance(region, list)
            or len(region) != 4
            or any(type(value) is not int for value in region)
        ):
            return None
        x0, y0, x1, y1 = region
        if not (0 <= x0 <= x1 < p.nx and 0 <= y0 <= y1 < p.ny):
            return None
        return self.certificate(Box(x0, y0, x1, y1))

    def verify(self, certificate: dict) -> bool:
        """Recount a certificate from its region alone.

        Outputs:
            True when the region lies on the grid and its recounted crossing nets,
            capacity and bound equal the stated ones. The check trusts the problem,
            not the search that produced the certificate.
        """
        found = self.recount(certificate.get("region"))
        return found is not None and found == certificate


class CutFamily:
    """Add up the bounds of several regions whose crossing nets differ.

    Every routed net that must cross at least one region of a family takes a track
    slot on the boundary of one of them, so the routed nets among the union of the
    crossing nets are at most the sum of the capacities. The union minus that sum is
    a lower bound on the unroutable nets. A net that crosses several regions counts
    once in the union and still uses capacity in each, so overlap only weakens the
    bound, never makes it unsound. One region alone gives its own certificate.
    """

    EXACT_REGIONS = 20

    def __init__(self, search: CutCertificate):
        """Remember the search whose regions the family draws from."""
        self.search = search

    @staticmethod
    def family(certificates: list[dict]) -> dict:
        """State the combined count of the given region certificates.

        Outputs:
            The regions as cell boxes, the union of their crossing nets, the sum of
            their capacities and ``unroutable_at_least``: the union beyond the sum,
            never below zero.
        """
        crossing = sorted({net for item in certificates for net in item["crossing"]})
        capacity = sum(item["capacity"] for item in certificates)
        return {
            "regions": [item["region"] for item in certificates],
            "crossing": crossing,
            "capacity": capacity,
            "unroutable_at_least": max(0, len(crossing) - capacity),
        }

    def best(self, positive: list[dict]) -> dict | None:
        """The family with the largest bound, exact for up to EXACT_REGIONS regions.

        Regions with the same crossing nets keep only the smallest capacity. A
        greedy pass first adds the region whose not yet covered crossing nets most
        exceed its capacity, while that gain is positive; gains only fall as nets
        are covered, so a stale gain is recomputed before it is trusted. With at
        most EXACT_REGIONS distinct regions, a branch and bound then searches every
        subset, starting from the greedy bound. Beyond that the greedy family is
        returned and may not be the best.

        Inputs:
            positive: The output of ``CutCertificate.positive``.
        Outputs:
            The family, or None when no region proves a net unroutable. Its bound is
            at least that of the best single region.
        """
        unique = {}
        for item in positive:
            key = frozenset(item["crossing"])
            if key not in unique or item["capacity"] < unique[key]["capacity"]:
                unique[key] = item
        items = sorted(unique.values(), key=lambda item: item["region"])
        gains = [len(item["crossing"]) - item["capacity"] for item in items]
        chosen, covered, pending = [], set(), set(range(len(items)))
        while pending:
            index = max(pending, key=lambda i: (gains[i], -i))
            fresh = (
                len(set(items[index]["crossing"]) - covered) - items[index]["capacity"]
            )
            if fresh <= 0 and gains[index] <= 0:
                break
            if fresh < gains[index]:
                gains[index] = fresh
                continue
            pending.discard(index)
            if fresh > 0:
                chosen.append(items[index])
                covered |= set(items[index]["crossing"])
        if chosen and len(items) <= self.EXACT_REGIONS:
            chosen = self.exact(items, chosen)
        return self.family(chosen) if chosen else None

    def exact(self, items: list[dict], start: list[dict]) -> list[dict]:
        """The subset of the regions with the largest bound, by branch and bound.

        Adding regions to a family gains at most the sum, over those regions, of
        their not yet covered crossing nets beyond their capacity. Only regions
        whose such gain is positive can help, so that sum bounds every branch.

        Inputs:
            items: Regions with distinct crossing sets, in a fixed order.
            start: A family to beat, such as the greedy one.
        Outputs:
            The regions of a best family, in the order of ``items``.
        """
        crossing = [frozenset(item["crossing"]) for item in items]
        best = [self.family(start)["unroutable_at_least"], start]

        def grow(index, chosen, covered, capacity):
            """Try each remaining region in or out of the family."""
            value = len(covered) - capacity
            if value > best[0]:
                best[:] = [value, [items[i] for i in chosen]]
            reach = sum(
                max(0, len(crossing[i] - covered) - items[i]["capacity"])
                for i in range(index, len(items))
            )
            if index == len(items) or value + reach <= best[0]:
                return
            if len(crossing[index] - covered) > items[index]["capacity"]:
                grow(
                    index + 1,
                    chosen + [index],
                    covered | crossing[index],
                    capacity + items[index]["capacity"],
                )
            grow(index + 1, chosen, covered, capacity)

        grow(0, [], frozenset(), 0)
        return best[1]

    def verify(self, family: dict) -> bool:
        """Recount a family from its regions alone.

        Outputs:
            True when every region lies on the grid and the recounted union,
            capacity sum and bound equal the stated ones.
        """
        regions = family.get("regions")
        if not isinstance(regions, list) or not regions:
            return False
        certificates = [self.search.recount(region) for region in regions]
        return None not in certificates and self.family(certificates) == family


class CutWeights:
    """Weight regions with fractions to prove more than any family where they overlap.

    Each region holds at most its capacity of routed crossing nets. For any
    weights w >= 0 on the regions, a routed net n counts min(1, W_n) toward those
    capacities, where W_n is the summed weight of the regions it crosses, so the
    routed nets number at most the sum of w times capacity plus the nets' shortfall
    max(0, 1 - W_n). The unroutable nets are therefore at least the ceiling of the
    sum of min(1, W_n) over the nets less the sum of w times capacity. Weights of 1
    on a family give the family's bound; three regions that pair up three nets
    with one slot each give 1 as a family and 2 with weights of one half. The best
    weights solve a linear program, here by a floating-point simplex; the bound is
    then recomputed in exact fractions, so rounding never makes it unsound.
    """

    REGIONS = 30
    NETS = 120
    DENOMINATORS = (1, 2, 3, 4, 6, 12)
    TOLERANCE = 1e-9

    def __init__(self, search: CutCertificate):
        """Remember the search whose regions are weighted."""
        self.search = search

    @staticmethod
    def weighted(certificates: list[dict], weights: list[Fraction]) -> dict:
        """State the bound of regions under the given weights.

        Inputs:
            certificates: Region certificates.
            weights: One nonnegative fraction per certificate.
        Outputs:
            The regions with a positive weight, their weights as strings such as
            "1/2", the nets crossing them, ``capacity``: the weighted capacity sum,
            ``value``: the exact bound before rounding, and ``unroutable_at_least``:
            its ceiling, never below zero.
        """
        kept = [(item, w) for item, w in zip(certificates, weights) if w > 0]
        loads: dict[str, Fraction] = {}
        for item, w in kept:
            for net in item["crossing"]:
                loads[net] = loads.get(net, Fraction(0)) + w
        capacity = sum((w * item["capacity"] for item, w in kept), Fraction(0))
        value = sum((min(Fraction(1), load) for load in loads.values()), Fraction(0))
        value -= capacity
        return {
            "regions": [item["region"] for item, _ in kept],
            "weights": [str(w) for _, w in kept],
            "crossing": sorted(loads),
            "capacity": str(capacity),
            "value": str(value),
            "unroutable_at_least": max(0, math.ceil(value)),
        }

    def prices(self, crossing: list[frozenset], capacities: list[int]) -> list[float]:
        """The optimal region weights, as the dual prices of the routing count.

        Maximises the routed share of the nets, each between 0 and 1, with each
        region's crossing share at most its capacity, by a tableau simplex with
        Bland's rule, which cannot cycle. The prices of the region rows are the
        weights.
        """
        nets = sorted(set().union(*crossing))
        index = {net: i for i, net in enumerate(nets)}
        rows, count = len(crossing) + len(nets), len(nets)
        width = count + rows + 1
        tableau = []
        for r, members in enumerate(crossing):
            line = [0.0] * width
            for net in members:
                line[index[net]] = 1.0
            line[count + r], line[-1] = 1.0, float(capacities[r])
            tableau.append(line)
        for n in range(count):
            line = [0.0] * width
            line[n] = line[count + len(crossing) + n] = line[-1] = 1.0
            tableau.append(line)
        objective = [-1.0] * count + [0.0] * (rows + 1)
        basis = [count + r for r in range(rows)]
        while True:
            entering = next(
                (j for j in range(width - 1) if objective[j] < -self.TOLERANCE), None
            )
            if entering is None:
                break
            candidates = [
                (tableau[r][-1] / tableau[r][entering], basis[r], r)
                for r in range(rows)
                if tableau[r][entering] > self.TOLERANCE
            ]
            _, _, leaving = min(candidates)
            pivot = tableau[leaving][entering]
            tableau[leaving] = [value / pivot for value in tableau[leaving]]
            for line in (*tableau[:leaving], *tableau[leaving + 1 :], objective):
                factor = line[entering]
                if abs(factor) > self.TOLERANCE:
                    source = tableau[leaving]
                    for j in range(width):
                        line[j] -= factor * source[j]
            basis[leaving] = entering
        return [max(0.0, objective[count + r]) for r in range(len(crossing))]

    def best(self, positive: list[dict], family: dict | None) -> dict | None:
        """Weights that prove more than the family, when any do.

        The REGIONS regions whose crossing nets most exceed their capacity are
        weighted, fewer when their nets would number more than NETS. The linear
        program's prices are rounded to each denominator in DENOMINATORS and the
        best exact bound is kept.

        Inputs:
            positive: The output of ``CutCertificate.positive``.
            family: The best family, or None.
        Outputs:
            The weighted certificate, or None when no weighting beats the family.
        """
        unique = {}
        for item in positive:
            key = frozenset(item["crossing"])
            if key not in unique or item["capacity"] < unique[key]["capacity"]:
                unique[key] = item
        ranked = sorted(
            unique.values(),
            key=lambda item: (item["capacity"] - len(item["crossing"]), item["region"]),
        )
        chosen, nets = [], set()
        for item in ranked[: self.REGIONS]:
            if len(nets | set(item["crossing"])) > self.NETS:
                break
            chosen.append(item)
            nets |= set(item["crossing"])
        if len(chosen) < 2:
            return None
        prices = self.prices(
            [frozenset(item["crossing"]) for item in chosen],
            [item["capacity"] for item in chosen],
        )
        found = max(
            (
                self.weighted(
                    chosen,
                    [Fraction(p).limit_denominator(d) for p in prices],
                )
                for d in self.DENOMINATORS
            ),
            key=lambda item: Fraction(item["value"]),
        )
        floor = family["unroutable_at_least"] if family else 0
        return found if found["unroutable_at_least"] > floor else None

    def verify(self, weighted: dict) -> bool:
        """Recount a weighted certificate from its regions and weights alone.

        Outputs:
            True when every region lies on the grid, every weight is a positive
            fraction, and the recounted nets, capacity, value and bound equal the
            stated ones.
        """
        regions, weights = weighted.get("regions"), weighted.get("weights")
        if (
            not isinstance(regions, list)
            or not isinstance(weights, list)
            or not regions
            or len(regions) != len(weights)
        ):
            return False
        try:
            values = [Fraction(w) for w in weights]
        except (TypeError, ValueError, ZeroDivisionError):
            return False
        certificates = [self.search.recount(region) for region in regions]
        if None in certificates or any(w <= 0 for w in values):
            return False
        return self.weighted(certificates, values) == weighted
