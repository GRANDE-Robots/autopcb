"""copper_clearance.py: screen proposed tracks and vias against the copper of a board.

The screens are conservative and do not replace KiCad's DRC.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from pcb.board_copper import Trace, TraceShape, Via
from pcb.grid.copper import COPPER_LAYERS, Segment
from pcb.grid.obstacle import Obstacle
from pcb.grid.points import Point
from pcb.grid.router import GridRouter


class NativeShortcutObstacles:
    """Builds conservative per-layer obstacles from a KiCad board for shortcut
    screening.
    """

    def __call__(self, board) -> tuple[Obstacle, ...]:
        """Build conservative per-layer obstacles for shortcut screening."""
        return tuple(obstacle for obstacle, _ in NativeShortcutObstacles.sources(board))

    @staticmethod
    def sources(board):
        """Keep native shapes available for precision checks on an immutable board."""
        import pcbnew

        from pcb.route_native import (
            _box,
            _pad_obstacle,
            _track_boxes,
            _via_obstacle,
            native_zones,
            rule_area_obstacles,
        )

        physical = tuple(
            board.GetStandardLayerName(layer)
            for layer in board.GetEnabledLayers().CuStack()
        )
        for pad in board.GetPads():
            drill = pad.GetDrillSize()
            layers = (
                physical
                if drill.x or drill.y
                else tuple(
                    layer
                    for layer in physical
                    if pad.IsOnLayer(board.GetLayerID(layer))
                )
            )
            if layers:
                yield _pad_obstacle(board, pad, layers), pad
        for item in board.GetTracks():
            layers = tuple(
                layer for layer in physical if item.IsOnLayer(board.GetLayerID(layer))
            )
            if not layers:
                continue
            if isinstance(item, pcbnew.PCB_VIA):
                yield _via_obstacle(board, item, layers), item
            elif isinstance(item, pcbnew.PCB_ARC):
                yield _box(item, layers, item.GetNetname(), "copper"), item
            else:
                for obstacle in _track_boxes(item, layers, item.GetNetname()):
                    yield obstacle, item
        for zone in native_zones(board):
            if zone.GetIsRuleArea():
                layers = tuple(
                    layer
                    for layer in physical
                    if zone.IsOnLayer(board.GetLayerID(layer))
                )
                if layers:
                    for obstacle in rule_area_obstacles(zone, layers):
                        yield obstacle, zone


native_shortcut_obstacles = NativeShortcutObstacles()


class NativeClearanceChecker:
    """Builds a clearance test of proposed copper against native shapes."""

    def __call__(self, board, *, clearance: int = 0, profile_for=None):
        """Use native copper shapes when padded envelopes reject an exact gap.

        This local proposal screen does not relax a saved rule. KiCad DRC, hole,
        via-pad and connectivity checks remain required on the combined candidate.
        The source board's foreign copper must stay fixed while using the cache.
        Drilled objects and keepouts retain their conservative hole envelopes.
        """
        import pcbnew

        if (
            isinstance(clearance, bool)
            or not isinstance(clearance, int)
            or clearance < 0
        ):
            raise ValueError("Native clearance must be a nonnegative integer distance")
        if profile_for is not None and not callable(profile_for):
            raise ValueError("Native rule lookup must be callable")
        sources = tuple(NativeShortcutObstacles.sources(board))
        layers = tuple(
            board.GetStandardLayerName(layer)
            for layer in board.GetEnabledLayers().CuStack()
        )
        by_layer = {
            layer: [(obs, part) for obs, part in sources if layer in obs.layers]
            for layer in layers
        }
        shapes = {}

        def clear(pieces):
            """Whether every proposed trace or via clears native copper on its layers;
            raises ValueError for any other piece.
            """
            for piece in pieces:
                via = isinstance(piece, Via)
                if not via and not isinstance(piece, Trace):
                    raise ValueError(
                        "A native clearance proposal must contain tracks or vias"
                    )
                active = layers if via else (piece.layer,)
                for layer in active:
                    if layer not in by_layer:
                        return False
                    layer_id = board.GetLayerID(layer)
                    start, end = (
                        (piece.at, piece.at) if via else (piece.start, piece.end)
                    )
                    width = piece.size if via else piece.width
                    segment = Segment(Point(*start), Point(*end), layer)
                    proposed = pcbnew.PCB_TRACK(board)
                    proposed.SetStart(pcbnew.VECTOR2I(*start))
                    proposed.SetEnd(pcbnew.VECTOR2I(*end))
                    proposed.SetWidth(width)
                    proposed.SetLayer(layer_id)
                    profile = profile_for(piece) if profile_for and not via else None
                    shape = None
                    for obstacle, part in by_layer[layer]:
                        minimum = (
                            obstacle.min_via_clearance
                            if via
                            else obstacle.min_track_clearance
                        )
                        if not obstacle.stops(via=via) or (
                            obstacle.net == piece.net
                            and obstacle.kind != "keepout"
                            and (not via or (obstacle.kind != "via" and not minimum))
                        ):
                            continue
                        required = obstacle.gap(
                            max(
                                clearance,
                                profile.clearance_at(segment, obstacle, width=width)
                                if profile
                                else 0,
                            ),
                            via=via,
                        )
                        if not GridRouter._intersects_box(
                            segment.start,
                            segment.end,
                            obstacle,
                            (width + 1) // 2 + required,
                        ):
                            continue
                        if obstacle.kind in {"keepout", "via"}:
                            return False
                        if isinstance(part, pcbnew.PAD):
                            drill = part.GetDrillSize()
                            if drill.x or drill.y:
                                return False
                        key = part.m_Uuid.AsString(), layer
                        if key not in shapes:
                            shapes[key] = part.GetEffectiveShape(layer_id)
                        if shape is None:
                            shape = proposed.GetEffectiveShape(layer_id)
                        if shapes[key].Collide(shape, required):
                            return False
            return True

        return clear


native_clearance_checker = NativeClearanceChecker()


class ShortcutClearanceChecker:
    """Builds a conservative clearance test of traces against obstacle envelopes."""

    def __call__(self, obstacles: tuple[Obstacle, ...], *, profile_for=None):
        """Reject obvious shortcut collisions; native DRC remains authoritative."""
        by_layer = {layer: [] for layer in COPPER_LAYERS}
        for obstacle in obstacles:
            if not isinstance(obstacle, Obstacle):
                raise ValueError(
                    "Shortcut obstacles must be conservative copper envelopes"
                )
            for layer in obstacle.layers:
                by_layer[layer].append(obstacle)
        if profile_for is not None and not callable(profile_for):
            raise ValueError("Shortcut rule lookup must be callable")

        def clear(traces: tuple[Trace, ...]) -> bool:
            """Whether the traces avoid every obstacle on their layer by the required
            gap.
            """
            for item in traces:
                segment = TraceShape.segment(item)
                profile = profile_for(item) if profile_for else None
                maximum = profile.maximum_clearance if profile else 0
                radius = (item.width + 1) // 2
                for obstacle in by_layer[item.layer]:
                    if not obstacle.stops() or (
                        obstacle.net
                        and obstacle.net == item.net
                        and obstacle.kind != "keepout"
                    ):
                        continue
                    reach = radius + max(maximum, obstacle.min_track_clearance)
                    if (
                        max(item.start[0], item.end[0]) < obstacle.lower.x - reach
                        or min(item.start[0], item.end[0]) > obstacle.upper.x + reach
                        or max(item.start[1], item.end[1]) < obstacle.lower.y - reach
                        or min(item.start[1], item.end[1]) > obstacle.upper.y + reach
                    ):
                        continue
                    clearance = (
                        profile.clearance_at(segment, obstacle, width=item.width)
                        if profile
                        else 0
                    )
                    margin = radius + obstacle.gap(clearance)
                    if GridRouter._intersects_box(
                        segment.start, segment.end, obstacle, margin
                    ):
                        return False
            return True

        return clear


shortcut_clearance_checker = ShortcutClearanceChecker()
