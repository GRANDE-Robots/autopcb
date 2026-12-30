"""staircase_repair.py: propose and independently verify bounded staircase
simplifications.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from decimal import Decimal
from uuid import uuid4

from core.kicad_sexpr import parse, quote
from core.pcb_io import copper_width
from pcb.board_copper import Trace, TraceShape, Via
from pcb.net_routing.controller import new_style_issues
from pcb.net_routing.geometry import RouteGeometryError, intersection, on_segment
from pcb.net_routing.rounding import _forms, _straight_tracks, _track_points
from pcb.net_routing.style import audit_style, normalize_segment_identities
from pcb.route_junctions import _contacts
from pcb.grid.copper import Segment
from pcb.grid.points import Point
from pcb.route_validation import _segment_identities


class StaircaseTracks:
    """Reads native tracks as Trace records and checks chains of them."""

    @staticmethod
    def trace(board, item) -> Trace:
        """Describe a native track as a Trace record.

        Inputs:
            board: native board, for the layer name.
            item: a native track.
        Outputs:
            A Trace of the net name, layer name, width and the start and end points,
            with widths and coordinates in nm.
        """
        start, end = item.GetStart(), item.GetEnd()
        return Trace(
            str(item.GetNetname()),
            board.GetStandardLayerName(item.GetLayer()),
            int(copper_width(item)),
            (int(start.x), int(start.y)),
            (int(end.x), int(end.y)),
        )

    @staticmethod
    def chain_ends(traces: tuple[Trace, ...]) -> frozenset[tuple[int, int]]:
        """Require one simple octilinear chain and return its exact endpoints."""
        if not traces or len(set(traces)) != len(traces):
            raise ValueError("A shortcut must be a nonempty, unique chain")
        adjacency = defaultdict(set)
        for item in traces:
            dx, dy = abs(item.end[0] - item.start[0]), abs(item.end[1] - item.start[1])
            if not (dx or dy) or (dx and dy and dx != dy):
                raise ValueError("A shortcut contains off-angle copper")
            adjacency[item.start].add(item.end)
            adjacency[item.end].add(item.start)
        ends = frozenset(
            point for point, neighbors in adjacency.items() if len(neighbors) == 1
        )
        if len(ends) != 2 or any(
            len(neighbors) > 2 for neighbors in adjacency.values()
        ):
            raise ValueError("A shortcut must not branch or loop")
        visited, pending = set(), [next(iter(ends))]
        while pending:
            point = pending.pop()
            if point in visited:
                continue
            visited.add(point)
            pending.extend(adjacency[point] - visited)
        if visited != set(adjacency):
            raise ValueError("A shortcut must remain connected")
        for index, first in enumerate(traces):
            for second in traces[index + 1 :]:
                a = Segment(Point(*first.start), Point(*first.end), first.layer)
                b = Segment(Point(*second.start), Point(*second.end), second.layer)
                common = {
                    Point(*point)
                    for point in (
                        set((first.start, first.end)) & set((second.start, second.end))
                    )
                }
                if _contacts(a, b) != common:
                    raise ValueError("A shortcut cannot overlap or cross itself")
        return ends

    @staticmethod
    def plain_segments(data: bytes, identifiers: set[str]) -> bool:
        """Check that the identified segments carry only the standard attributes.

        Inputs:
            data: .kicad_pcb file bytes.
            identifiers: UUIDs of the segments to inspect; other segments are ignored.
        Outputs:
            True when every identified segment exists and has exactly the start,
            end, width, layer, net and uuid fields, otherwise False.
        """
        required = {"start", "end", "width", "layer", "net", "uuid"}
        found = set()
        for item in parse(data.decode("utf-8-sig")).children("segment"):
            ids = item.children("uuid")
            if len(ids) != 1 or len(ids[0].atoms()) != 2:
                return False
            uid = ids[0].atoms()[1].value
            if uid not in identifiers:
                continue
            names = [child.name for child in item.children()]
            if (
                len(item.atoms()) != 1
                or set(names) != required
                or len(names) != len(required)
            ):
                return False
            found.add(uid)
        return found == identifiers


class SimplifyTerminalChains:
    """Replaces unbranched new chains with shorter octilinear connections."""

    def __call__(
        self,
        traces: tuple[Trace, ...],
        original: list[Trace | Via],
        is_anchor,
        *,
        shortcut_allowed=None,
    ) -> tuple[Trace, ...]:
        """Replace an unbranched new chain with a shorter octilinear connection."""
        if not callable(is_anchor) or (
            shortcut_allowed is not None and not callable(shortcut_allowed)
        ):
            raise ValueError("Valid anchor and clearance checks are required")
        groups = defaultdict(list)
        for item in traces:
            groups[(item.net, item.layer, item.width)].append(item)
        old = defaultdict(list)
        for item in original:
            if isinstance(item, Trace):
                old[(item.net, item.layer)].append(item)
        output = []
        for (net, layer, width), items in sorted(groups.items()):
            adjacency = defaultdict(list)
            for item in items:
                adjacency[item.start].append(item)
                adjacency[item.end].append(item)
            pending = set(items)
            while pending:
                seed = min(pending)
                component = set()
                stack = [seed]
                while stack:
                    item = stack.pop()
                    if item in component:
                        continue
                    component.add(item)
                    for point in (item.start, item.end):
                        stack.extend(
                            other
                            for other in adjacency[point]
                            if other not in component
                        )
                pending.difference_update(component)
                degree = Counter(
                    point for item in component for point in (item.start, item.end)
                )
                ends = sorted(point for point, count in degree.items() if count == 1)
                if (
                    len(component) < 3
                    or len(ends) != 2
                    or any(count > 2 for count in degree.values())
                ):
                    output.extend(component)
                    continue
                ordered = [ends[0]]
                used = set()
                while ordered[-1] != ends[1]:
                    options = [
                        item
                        for item in adjacency[ordered[-1]]
                        if item in component and item not in used
                    ]
                    if len(options) != 1:
                        break
                    item = options[0]
                    used.add(item)
                    ordered.append(
                        item.end if item.start == ordered[-1] else item.start
                    )
                if len(used) != len(component):
                    output.extend(component)
                    continue
                internal = set(ordered[1:-1])
                if any(
                    is_anchor(net, layer, point)
                    or any(
                        on_segment(Point(*point), TraceShape.segment(existing))
                        for existing in old[(net, layer)]
                    )
                    for point in internal
                ):
                    output.extend(component)
                    continue
                # Existing copper or another proposed width touching the interior
                # is an additional connection, not a movable intermediate bend.
                contacts = [
                    *old[(net, layer)],
                    *(
                        item
                        for item in traces
                        if item.net == net
                        and item.layer == layer
                        and item not in component
                    ),
                ]
                unsafe = False
                for item in component:
                    for other in contacts:
                        first, second = (
                            TraceShape.segment(item),
                            TraceShape.segment(other),
                        )
                        try:
                            crossing = intersection(first, second)
                        except RouteGeometryError:
                            unsafe = True
                            break
                        points = {
                            point
                            for point in (item.start, item.end, other.start, other.end)
                            if on_segment(Point(*point), first)
                            and on_segment(Point(*point), second)
                        }
                        if crossing is not None:
                            points.add((crossing.x, crossing.y))
                        if points - set(ends):
                            unsafe = True
                            break
                    if unsafe:
                        break
                if unsafe:
                    output.extend(component)
                    continue
                start, end = ends
                dx, dy = end[0] - start[0], end[1] - start[1]
                sx, sy = (dx > 0) - (dx < 0), (dy > 0) - (dy < 0)
                distance = min(abs(dx), abs(dy))
                paths = [(start, end)]
                if dx and dy and abs(dx) != abs(dy):
                    paths = [
                        (
                            start,
                            (start[0] + sx * distance, start[1] + sy * distance),
                            end,
                        ),
                        (start, (end[0] - sx * distance, end[1] - sy * distance), end),
                    ]

                def endpoint_ok(point, other):
                    """Whether a replacement end keeps its old-copper contact: anchors
                    and mid-track branches pass, a single old track needs a bend that is
                    neither collinear nor perpendicular to it.
                    """
                    if is_anchor(net, layer, point):
                        return True
                    touching = [
                        item
                        for item in old[(net, layer)]
                        if on_segment(Point(*point), TraceShape.segment(item))
                    ]
                    # A contact in the middle of existing copper is a branch.
                    if len(touching) != 1 or point not in (
                        touching[0].start,
                        touching[0].end,
                    ):
                        return True
                    existing = (
                        touching[0].end
                        if touching[0].start == point
                        else touching[0].start
                    )
                    a = existing[0] - point[0], existing[1] - point[1]
                    b = other[0] - point[0], other[1] - point[1]
                    dot = a[0] * b[0] + a[1] * b[1]
                    cross = a[0] * b[1] - a[1] * b[0]
                    return dot != 0 and cross != 0

                choices = []
                old_length = sum(
                    math.hypot(item.end[0] - item.start[0], item.end[1] - item.start[1])
                    for item in component
                )

                def consider(alternatives):
                    """Add each alternative path that passes every check to the choices
                    as (trace count, length, traces).
                    """
                    for path in alternatives:
                        candidate = tuple(
                            Trace(net, layer, width, a, b)
                            for a, b in zip(path, path[1:])
                        )
                        length = sum(
                            math.hypot(
                                item.end[0] - item.start[0], item.end[1] - item.start[1]
                            )
                            for item in candidate
                        )
                        if (
                            len(candidate) < len(component)
                            and length <= old_length + 1e-6
                            and all(TraceShape.octilinear(item) for item in candidate)
                            and endpoint_ok(path[0], path[1])
                            and endpoint_ok(path[-1], path[-2])
                            and not any(
                                TraceShape.collinear_overlap(item, other)
                                for item in candidate
                                for other in contacts
                            )
                            and (
                                shortcut_allowed is None or shortcut_allowed(candidate)
                            )
                        ):
                            choices.append((len(candidate), length, candidate))

                consider(paths)
                if (
                    not choices
                    and dx
                    and dy
                    and abs(dx) != abs(dy)
                    and len(component) > 3
                ):
                    # Move the diagonal transition between its two shortest-path
                    # extremes, refining between coarse samples when needed.
                    # Length remains unchanged; every sample still has to pass
                    # the supplied clearance check and later native validation.
                    free = max(abs(dx), abs(dy)) - distance
                    seen_offsets = {0, free}
                    for divisions in (16, 32, 64, 128):
                        if choices:
                            break
                        offsets = sorted(
                            {free * index // divisions for index in range(1, divisions)}
                            - seen_offsets
                        )
                        seen_offsets.update(offsets)
                        for offset in offsets:
                            if choices:
                                break
                            first = (
                                (start[0] + sx * offset, start[1])
                                if abs(dx) > abs(dy)
                                else (start[0], start[1] + sy * offset)
                            )
                            second = (
                                first[0] + sx * distance,
                                first[1] + sy * distance,
                            )
                            consider(((start, first, second, end),))
                output.extend(min(choices)[2] if choices else component)
        return tuple(sorted(output))


simplify_terminal_chains = SimplifyTerminalChains()


class NativeAnchorChecker:
    """Builds the test that a point touches a pad or a via and so must not move."""

    @staticmethod
    def pad_checker(board):
        """Identify existing pad contacts without confusing them with via copper."""
        import pcbnew

        pads = defaultdict(list)
        for pad in board.GetPads():
            pads[pad.GetNetname()].append(pad)

        def is_pad(net: str, layer: str, point: tuple[int, int]) -> bool:
            """Whether a pad of the net on the layer contains the point."""
            layer_id = board.GetLayerID(layer)
            location = pcbnew.VECTOR2I(*point)
            return any(
                pad.IsOnLayer(layer_id) and pad.HitTest(location) for pad in pads[net]
            )

        return is_pad

    def __call__(self, board):
        """Preserve contacts with existing pads and vias."""
        import pcbnew

        is_pad = NativeAnchorChecker.pad_checker(board)
        vias = defaultdict(list)
        for item in board.GetTracks():
            if isinstance(item, pcbnew.PCB_VIA):
                vias[item.GetNetname()].append(item)

        def is_anchor(net: str, layer: str, point: tuple[int, int]) -> bool:
            """Whether a point on the layer touches a pad or via copper of the net."""
            layer_id = board.GetLayerID(layer)
            if is_pad(net, layer, point):
                return True
            for item in vias[net]:
                if item.IsOnLayer(layer_id):
                    at = item.GetPosition()
                    radius = copper_width(item, layer=layer_id) / 2
                    if (point[0] - at.x) ** 2 + (point[1] - at.y) ** 2 <= radius**2:
                        return True
            return False

        return is_anchor


native_anchor_checker = NativeAnchorChecker()


class TraceInsertions:
    """Converts traces into campaign changes that insert them."""

    def __call__(self, traces: tuple[Trace, ...]) -> list[dict]:
        """Create ordinary, unlocked PCB track changes for campaign planning."""
        result = []
        for item in traces:
            x1, y1 = map(TraceInsertions._millimetres, item.start)
            x2, y2 = map(TraceInsertions._millimetres, item.end)
            expression = (
                f"(segment (start {x1} {y1}) (end {x2} {y2}) "
                f"(width {TraceInsertions._millimetres(item.width)}) (layer {quote(item.layer)}) "
                f'(net {quote(item.net)}) (uuid "{uuid4()}"))'
            )
            result.append(
                {
                    "document": "pcb",
                    "target": {"kind": "root"},
                    "op": "insert",
                    "path": [],
                    "expression": expression,
                }
            )
        return result

    @staticmethod
    def _millimetres(value: int) -> str:
        """Format a length in nm as a decimal millimetre string."""
        return format(Decimal(value) / Decimal(1_000_000), "f")


trace_insertions = TraceInsertions()


class StaircaseCandidateFinder:
    """Finds local staircase shortcuts on eligible nets."""

    def __call__(
        self,
        board,
        copper: list,
        eligible: set[str],
        shortcut_allowed,
        *,
        limit: int = 12,
    ) -> tuple[dict, ...]:
        """Find local eligible shortcuts; a candidate is never a validated route."""
        from pcb.net_routing.via_prune import copper_removal_changes

        if (
            not isinstance(eligible, set)
            or not callable(shortcut_allowed)
            or isinstance(limit, bool)
            or not isinstance(limit, int)
            or limit < 1
        ):
            raise ValueError(
                "Eligible nets, a clearance checker and a positive limit are required"
            )
        tracks = _straight_tracks(board)
        counts = Counter(copper)
        anchor = native_anchor_checker(board)
        result, seen = [], set()
        for issue in audit_style(board).staircases:
            identifiers = frozenset(issue.item_ids)
            if (
                issue.net not in eligible
                or not identifiers
                or identifiers in seen
                or not identifiers <= tracks.keys()
            ):
                continue
            seen.add(identifiers)
            selected = [tracks[uid] for uid in sorted(identifiers)]
            if any(
                item.IsLocked() or item.GetParentGroup() is not None
                for item in selected
            ):
                continue
            old = tuple(StaircaseTracks.trace(board, item) for item in selected)
            if any(counts[item] != 1 for item in old):
                continue
            remaining = list(copper)
            try:
                for item in old:
                    remaining.remove(item)
                new = simplify_terminal_chains(
                    old, remaining, anchor, shortcut_allowed=shortcut_allowed
                )
            except ValueError:
                continue
            if Counter(old) == Counter(new):
                continue
            proposal = copper_removal_changes(
                board, set(identifiers)
            ) + trace_insertions(new)
            result.append(
                {
                    "net": issue.net,
                    "changes": proposal,
                    "removed_tracks": len(old),
                    "replacement_tracks": len(new),
                }
            )
            if len(result) >= limit:
                break
        return tuple(result)


find_candidates = StaircaseCandidateFinder()


class StaircaseVerifier:
    """Recomputes and checks a staircase repair from native boards."""

    def __call__(
        self, before: bytes, after: bytes, old_board, new_board, eligible: set[str]
    ) -> dict:
        """Recompute an endpoint-preserving style improvement from native boards."""
        if not isinstance(eligible, set):
            raise ValueError("Eligible nets must be provided")
        old_forms, old_other = _forms(before)
        new_forms, new_other = _forms(after)
        if old_other != new_other:
            raise ValueError("Staircase repair changed a non-track board item")
        old_tracks, new_tracks = (
            _straight_tracks(old_board),
            _straight_tracks(new_board),
        )
        if set(old_tracks) != set(old_forms) or set(new_tracks) != set(new_forms):
            raise ValueError("Staircase repair has an inconsistent track inventory")
        shared = old_tracks.keys() & new_tracks.keys()
        if any(
            old_forms[uid] != new_forms[uid]
            or _track_points(old_tracks[uid]) != _track_points(new_tracks[uid])
            for uid in shared
        ):
            raise ValueError("Staircase repair changed a surviving track")
        removed_ids, added_ids = (
            old_tracks.keys() - new_tracks.keys(),
            new_tracks.keys() - old_tracks.keys(),
        )
        if not 2 <= len(removed_ids) <= 64 or not 0 < len(added_ids) < len(removed_ids):
            raise ValueError("Staircase repair must replace a shorter local chain")
        if not StaircaseTracks.plain_segments(
            before, removed_ids
        ) or not StaircaseTracks.plain_segments(after, added_ids):
            raise ValueError("Staircase repair touched nonstandard track attributes")
        removed = [old_tracks[uid] for uid in removed_ids]
        added = [new_tracks[uid] for uid in added_ids]
        if any(
            item.IsLocked() or item.GetParentGroup() is not None
            for item in (*removed, *added)
        ):
            raise ValueError("Staircase repair touched locked or grouped copper")
        old = tuple(StaircaseTracks.trace(old_board, item) for item in removed)
        new = tuple(StaircaseTracks.trace(new_board, item) for item in added)
        old_groups, new_groups = defaultdict(list), defaultdict(list)
        for item in old:
            old_groups[(item.net, item.layer, item.width)].append(item)
        for item in new:
            new_groups[(item.net, item.layer, item.width)].append(item)
        if set(old_groups) != set(new_groups) or any(
            key[0] not in eligible for key in old_groups
        ):
            raise ValueError("Staircase repair changed ineligible nets or dimensions")

        def length(items):
            """Total straight-line length of the traces in nm."""
            return sum(math.dist(item.start, item.end) for item in items)

        for key, old_chain in old_groups.items():
            new_chain = new_groups[key]
            if len(new_chain) >= len(old_chain) or StaircaseTracks.chain_ends(
                tuple(old_chain)
            ) != StaircaseTracks.chain_ends(tuple(new_chain)):
                raise ValueError(
                    "Staircase repair moved a chain endpoint or failed to simplify it"
                )
            if length(new_chain) > length(old_chain) + 1e-6:
                raise ValueError("Staircase repair increased track length")
        old_style, new_style = audit_style(old_board), audit_style(new_board)
        old_norm = normalize_segment_identities(old_style, _segment_identities(before))
        new_norm = normalize_segment_identities(new_style, _segment_identities(after))
        if new_style_issues(old_norm, new_norm):
            raise ValueError("Staircase repair introduced a routing-style issue")
        corrected = len(old_style.staircases) - len(new_style.staircases)
        if corrected <= 0:
            raise ValueError("Staircase repair did not reduce staircases")
        nets = sorted({key[0] for key in old_groups})
        return {
            "corrected": corrected,
            "net": nets[0] if len(nets) == 1 else None,
            "nets": nets,
            "removed_tracks": len(old),
            "replacement_tracks": len(new),
        }


verify_candidate = StaircaseVerifier()
