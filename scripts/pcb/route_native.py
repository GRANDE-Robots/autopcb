"""route_native.py: read conservative copper envelopes from a saved-board snapshot.

Nothing here writes to or opens an editor for the original PCB. Envelopes can
overestimate obstacles, while board outlines, custom rules and actual zone
refill still require native KiCad validation of any proposed route.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import hashlib
import math
import tempfile
import uuid
from dataclasses import dataclass, replace
from itertools import chain
from pathlib import Path
from typing import ClassVar

from core.kicad_sexpr import parse, select_direct_children
from core.pcb_io import copper_width
from core.project import PROFILE_NAME
from pcb.convex_pieces import convex_pieces
from pcb.route_constraints import ExistingVia
from pcb.route_optimizer import COPPER_LAYERS, Obstacle, Point, convex_hull, mm
from core.compat import strict_zip


@dataclass(frozen=True)
class NativeSnapshot:
    """The obstacle model read from one saved board for one target net.

    Inputs:
        source_sha256: SHA-256 digest of the saved board bytes.
        obstacles: Pad, track, via, zone and keepout envelopes in nanometres.
        ignored_zones: Copper zones left out because they are assumed refilled.
        vias: Existing vias of the target net.
        copper_thicknesses: Nominal (layer, thickness in nanometres) pairs from the stackup.
        reference_status: How far reference-plane corridors are modeled:
            project_rules_missing, local_reservations_only or
            unmodeled_inner_high_speed.
        reference_corridor_count: Reference corridor obstacles added to obstacles.
        reference_unmodeled_ids: Items whose reference plane could not be modeled.
        enabled_layers: Copper layer names enabled on the saved board.
    """

    source_sha256: str
    obstacles: tuple[Obstacle, ...]
    ignored_zones: int
    vias: tuple[ExistingVia, ...] = ()
    copper_thicknesses: tuple[tuple[str, int], ...] = ()
    reference_status: str = "project_rules_missing"
    reference_corridor_count: int = 0
    reference_unmodeled_ids: tuple[str, ...] = ()
    enabled_layers: tuple[str, ...] = ()


class NativeObstacleCache:
    """Reuse one immutable obstacle model only while its exact inputs match."""

    def __init__(self) -> None:
        """Start with no cached model."""
        self._entry: tuple[tuple, NativeSnapshot] | None = None

    @staticmethod
    def _fingerprint(source: Path) -> tuple[str | None, ...]:
        """Digest the saved board, its project rules and the AutoPCB profile.

        Outputs:
            The SHA-256 hex digests of the board file and of the .kicad_pro file and
            the profile beside it (None for one that is missing). Raises ValueError
            unless source is an existing .kicad_pcb file.
        """
        if source.suffix.lower() != ".kicad_pcb" or not source.is_file():
            raise ValueError("Expected an existing saved KiCad PCB snapshot")
        files = source, source.with_suffix(".kicad_pro"), source.parent / PROFILE_NAME
        return tuple(
            hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
            for path in files
        )

    def load(
        self,
        path: Path,
        net: str,
        *,
        assume_refill: bool = False,
        removals: list[dict[str, str]] | None = None,
    ) -> NativeSnapshot:
        """Read the obstacle model of a saved board, reusing the last one while its inputs match.

        Inputs:
            path: Saved .kicad_pcb file.
            net: Target net name.
            assume_refill: Leave out copper zones, as if they were refilled.
            removals: Existing copper (kind and UUID) to leave out. These reads are
                never cached.
        Outputs:
            The snapshot. Raises ValueError for an empty net, a non-boolean option or a
            missing board file, and RuntimeError when the board or its rules change
            during the read.
        """
        if not isinstance(net, str) or not net or not isinstance(assume_refill, bool):
            raise ValueError("A target net and boolean refill option are required")
        source = Path(path).resolve()
        # Removals are infrequent and require native UUID validation each time.
        if removals:
            return read_native_obstacles(
                source, net, assume_refill=assume_refill, removals=removals
            )
        fingerprint = self._fingerprint(source)
        key = (source, net, assume_refill, fingerprint)
        if self._entry is not None and self._entry[0] == key:
            result = self._entry[1]
        else:
            result = read_native_obstacles(source, net, assume_refill=assume_refill)
        if (
            self._fingerprint(source) != fingerprint
            or result.source_sha256 != fingerprint[0]
        ):
            self._entry = None
            raise RuntimeError(
                "PCB or project rules changed during obstacle inspection"
            )
        self._entry = (key, result)
        return result


class ConfiguredCopperThicknesses:
    """Reads the nominal copper thickness of each layer from a board's stackup."""

    def __call__(self, original: bytes) -> tuple[tuple[str, int], ...]:
        """Read nominal stackup from the captured bytes, not a live editor."""
        setups = tuple(
            parse(form)
            for form in select_direct_children(original.decode("utf-8-sig"), "setup")
        )
        if len(setups) != 1:
            raise ValueError("PCB must have exactly one setup section")
        stackups = setups[0].children("stackup")
        if not stackups:
            return ()
        if len(stackups) != 1:
            raise ValueError("PCB contains ambiguous stackup sections")
        values = {}
        for layer in stackups[0].children("layer"):
            atoms = layer.atoms()
            if len(atoms) < 2 or atoms[1].value not in COPPER_LAYERS:
                continue
            name = atoms[1].value
            thickness = layer.children("thickness")
            if name in values or len(thickness) != 1 or len(thickness[0].atoms()) != 2:
                raise ValueError(f"PCB has ambiguous copper thickness for {name}")
            value = mm(thickness[0].atoms()[1].value)
            if value <= 0:
                raise ValueError(f"PCB copper thickness for {name} must be positive")
            values[name] = value
        return tuple(values.items())


_configured_copper_thicknesses = ConfiguredCopperThicknesses()


class BoxObstacle:
    """Builds an obstacle from the bounding box of a native board item."""

    def __call__(self, item, layers: tuple[str, ...], net: str, kind: str) -> Obstacle:
        """Make an obstacle that covers an item's bounding box.

        Inputs:
            item: Native KiCad board item.
            layers: Copper layers the obstacle occupies.
            net: Net name of the item.
            kind: Obstacle kind; a keepout uses its boundary only.
        Outputs:
            The obstacle in nanometres.
        """
        bounds = item.GetBoundingBox()
        return Obstacle(
            Point(int(bounds.GetX()), int(bounds.GetY())),
            Point(int(bounds.GetRight()), int(bounds.GetBottom())),
            layers,
            net,
            kind,
            boundary_only=kind == "keepout",
        )


_box = BoxObstacle()


class RuleAreaObstacles:
    """Builds the obstacle of a rule area, when the area restricts routing."""

    def __call__(self, area, layers: tuple[str, ...]) -> tuple[Obstacle, ...]:
        """Make keepouts from a rule area that forbids tracks or vias.

        Inputs:
            area: Native KiCad rule area.
            layers: Copper layers the area is on.
        Outputs:
            Convex pieces that cover the area, or nothing for an area that only places
            parts or limits copper fills.
        """
        import pcbnew

        tracks, vias = area.GetDoNotAllowTracks(), area.GetDoNotAllowVias()
        if not (tracks or vias):
            return ()
        shape = pcbnew.SHAPE_POLY_SET(area.Outline())
        shape.Simplify()
        shape.Fracture()
        keepout = replace(
            _box(area, layers, "", "keepout"),
            open_to="" if tracks and vias else "track" if vias else "via",
        )
        outlines = (shape.Outline(index) for index in range(shape.OutlineCount()))
        return tuple(
            _outlined(keepout, tuple(Point(*corner) for corner in piece), 0)
            for outline in outlines
            for piece in convex_pieces(
                [
                    (int(corner.x), int(corner.y))
                    for corner in map(outline.CPoint, range(outline.PointCount()))
                ]
            )
        )


rule_area_obstacles = RuleAreaObstacles()


class ViaObstacle:
    """Builds the obstacle around an existing via."""

    def __call__(self, board, via, layers: tuple[str, ...]) -> Obstacle:
        """Conservatively account for drill rules around an existing via."""
        bounds = via.GetBoundingBox()
        position = via.GetPosition()
        widths = [copper_width(via, layer=board.GetLayerID(layer)) for layer in layers]
        drill = max(0, int(via.GetDrillValue()))
        # KiCad's inclusive BOX2I upper edge is commonly one nanometre beyond
        # the physical radius. Centering on that box would hide an existing via
        # from exact-grid reuse; keep a symmetric conservative envelope instead.
        radius = max(
            (max([drill, *widths]) + 1) // 2,
            int(position.x - bounds.GetX()),
            int(bounds.GetRight() - position.x),
            int(position.y - bounds.GetY()),
            int(bounds.GetBottom() - position.y),
        )
        annular = max(0, (min(widths) - drill) // 2) if widths else 0
        settings = board.GetDesignSettings()
        return Obstacle(
            Point(int(position.x) - radius, int(position.y) - radius),
            Point(int(position.x) + radius, int(position.y) + radius),
            layers,
            via.GetNetname(),
            "via",
            min_track_clearance=max(0, int(settings.m_HoleClearance) - annular),
            min_via_clearance=max(0, int(settings.m_HoleToHoleMin) - annular),
        )


_via_obstacle = ViaObstacle()


class PolygonHull:
    """Finds the convex hull of native polygons."""

    def __call__(self, polygons) -> tuple[tuple[Point, ...], int]:
        """Return the corners in nm, in order, and 2 nm of radius for KiCad's rounding."""
        outlines = [polygons.Outline(i) for i in range(polygons.OutlineCount())]
        points = [o.CPoint(i) for o in outlines for i in range(o.PointCount())]
        corners = convex_hull((int(p.x), int(p.y)) for p in points)
        return tuple(Point(*corner) for corner in corners), 2


_polygon_hull = PolygonHull()


class OutlinedObstacle:
    """Gives an obstacle the shape of a convex hull with rounded corners."""

    def __call__(
        self, obstacle: Obstacle, corners: tuple[Point, ...], radius: int
    ) -> Obstacle:
        """Return the obstacle with the hull's shape and bounds.

        Inputs:
            obstacle: the layers, net, kind and clearances to keep.
            corners: corners of the hull in nm, in order; one or two for a hull without
                area.
            radius: distance in nm from the hull to the copper edge.
        """
        shape = (
            {"outline": corners}
            if len(corners) > 2
            else {"centerline": (corners[0], corners[-1])}
        )
        return replace(
            obstacle,
            lower=Point(
                min(p.x for p in corners) - radius, min(p.y for p in corners) - radius
            ),
            upper=Point(
                max(p.x for p in corners) + radius, max(p.y for p in corners) + radius
            ),
            copper_radius=radius,
            **shape,
        )


_outlined = OutlinedObstacle()


class PadObstacle:
    """Builds the obstacle around a pad, as tight as its copper layers and drill allow."""

    # The names that custom rules use, in the order of KiCad's pad types.
    TYPES: ClassVar = ("Through-hole", "SMD", "Edge connector", "NPTH, mechanical")

    def __call__(self, board, pad, layers: tuple[str, ...]) -> Obstacle:
        """Use a tighter envelope only when every copper layer and drill fit it."""
        import pcbnew

        bounds = pad.GetBoundingBox()
        at = pad.GetPosition()
        drill = pad.GetDrillSize()
        drill_radius = (max(int(drill.x), int(drill.y)) + 1) // 2
        settings = board.GetDesignSettings()
        track_clearance = 0
        via_clearance = 0
        if drill.x or drill.y:
            track_clearance = max(0, int(settings.m_HoleClearance))
            if pad.GetAttribute() == pcbnew.PAD_ATTRIB_NPTH:
                track_clearance = max(
                    track_clearance, int(settings.m_CopperEdgeClearance)
                )
            via_clearance = max(track_clearance, int(settings.m_HoleToHoleMin))
        active = [
            board.GetLayerID(layer)
            for layer in layers
            if pad.IsOnLayer(board.GetLayerID(layer))
        ]
        if (
            active
            and pad.GetAttribute() == pcbnew.PAD_ATTRIB_PTH
            and drill.x > 0
            and drill.x == drill.y
        ):
            inscribed = []
            for layer in active:
                size, offset = pad.GetSize(layer), pad.GetOffset(layer)
                shape = pad.GetShape(layer)
                if (
                    shape
                    not in {
                        pcbnew.PAD_SHAPE_CIRCLE,
                        pcbnew.PAD_SHAPE_RECT,
                        pcbnew.PAD_SHAPE_OVAL,
                        pcbnew.PAD_SHAPE_ROUNDRECT,
                    }
                    or min(size.x, size.y) <= 0
                    or offset.x
                    or offset.y
                    or (
                        shape == pcbnew.PAD_SHAPE_ROUNDRECT
                        and not 0
                        <= pad.GetRoundRectCornerRadius(layer)
                        <= min(size.x, size.y) / 2
                    )
                ):
                    break
                inscribed.append(min(int(size.x), int(size.y)) // 2)
            else:
                # Each supported centered shape contains this circle. The
                # obstacle already encloses that copper, so subtract its guaranteed
                # annulus when converting drill-edge clearance to copper-edge
                # clearance. This is conservative even for a bounding-box envelope.
                # Offset, chamfered/custom and slotted pads retain the old envelope;
                # NPTH/locator holes and all native rules are unchanged.
                annular = max(0, min(inscribed) - (int(drill.x) + 1) // 2)
                track_clearance = max(0, int(settings.m_HoleClearance) - annular)
                via_clearance = max(0, int(settings.m_HoleToHoleMin) - annular)
        own = pad.GetClearanceOverrides(None)
        clearance = {
            "min_track_clearance": max(track_clearance, own or 0),
            "min_via_clearance": via_clearance,
            "pad_type": self.TYPES[pad.GetAttribute()],
        }
        fallback = Obstacle(
            Point(
                min(int(bounds.GetX()), int(at.x) - drill_radius),
                min(int(bounds.GetY()), int(at.y) - drill_radius),
            ),
            Point(
                max(int(bounds.GetRight()), int(at.x) + drill_radius),
                max(int(bounds.GetBottom()), int(at.y) + drill_radius),
            ),
            layers,
            pad.GetNetname(),
            "pad",
            **clearance,
        )
        if not active or drill.x != drill.y:
            return fallback
        if {pad.GetShape(layer) for layer in active} != {pcbnew.PAD_SHAPE_CIRCLE} and (
            pad.GetOrientationDegrees() % 90
            or not all(self._is_plain(pad, layer) for layer in active)
        ):
            return self._outlined(pad, active, drill_radius, fallback)
        # Axis-aligned ovals and rounded rectangles are Minkowski sums of an
        # inset rectangle and a circle. The smallest layer radius and the union
        # bounding box conservatively cover all active copper layers.
        shapes = [pad.GetShape(layer) for layer in active]
        if all(
            shape in {pcbnew.PAD_SHAPE_OVAL, pcbnew.PAD_SHAPE_ROUNDRECT}
            for shape in shapes
        ):
            radii = []
            for layer, shape in strict_zip(active, shapes):
                size, offset = pad.GetSize(layer), pad.GetOffset(layer)
                if (
                    size.x <= 0
                    or size.y <= 0
                    or offset.x
                    or offset.y
                    or max(int(drill.x), int(drill.y)) > min(int(size.x), int(size.y))
                ):
                    return fallback
                radius = (
                    min(int(size.x), int(size.y)) // 2
                    if shape == pcbnew.PAD_SHAPE_OVAL
                    else int(pad.GetRoundRectCornerRadius(layer))
                )
                radii.append(radius)
            # Shrinking the corner radius slightly makes the representation a
            # superset despite KiCad's integer-coordinate rounding.
            corner = max(0, min(radii) - 2)
            if corner * 2 <= min(
                fallback.upper.x - fallback.lower.x, fallback.upper.y - fallback.lower.y
            ):
                return Obstacle(
                    fallback.lower,
                    fallback.upper,
                    layers,
                    pad.GetNetname(),
                    "pad",
                    corner_radius=corner,
                    **clearance,
                )
            return fallback
        diameters = []
        for layer in active:
            size, offset = pad.GetSize(layer), pad.GetOffset(layer)
            if (
                pad.GetShape(layer) != pcbnew.PAD_SHAPE_CIRCLE
                or size.x != size.y
                or size.x <= 0
                or offset.x
                or offset.y
            ):
                return fallback
            diameters.append(int(size.x))
        radius = (max(*diameters, int(drill.x), int(drill.y)) + 1) // 2 + 2
        center = Point(int(at.x), int(at.y))
        if (
            fallback.lower.x < center.x - radius
            or fallback.lower.y < center.y - radius
            or fallback.upper.x > center.x + radius
            or fallback.upper.y > center.y + radius
        ):
            return fallback
        return Obstacle(
            Point(center.x - radius, center.y - radius),
            Point(center.x + radius, center.y + radius),
            layers,
            pad.GetNetname(),
            "pad",
            centerline=(center, center),
            copper_radius=radius,
            **clearance,
        )

    @staticmethod
    def _is_plain(pad, layer: int) -> bool:
        """Whether a pad is a rectangle, a rounded rectangle or an oval on a layer."""
        import pcbnew

        return pad.GetShape(layer) in {
            pcbnew.PAD_SHAPE_RECT,
            pcbnew.PAD_SHAPE_OVAL,
            pcbnew.PAD_SHAPE_ROUNDRECT,
        }

    def _outlined(
        self, pad, active: list[int], drill_radius: int, fallback: Obstacle
    ) -> Obstacle:
        """Follow the copper of a pad at an angle or of a special shape.

        Inputs:
            pad: native pad.
            active: native identifiers of its copper layers.
            drill_radius: radius of its hole in nm; 0 for none.
            fallback: the obstacle that fills its bounds.
        Outputs:
            The convex hull of the copper. The fallback when the copper differs between
            layers or may leave part of the hole out.
        """
        hulls = {self._hull(pad, layer) for layer in active}
        if len(hulls) != 1 or any(
            drill_radius
            and (
                not self._is_plain(pad, layer)
                or pad.ShapePos(layer) != pad.GetPosition()
                or min(pad.GetSize(layer)) < 2 * drill_radius
            )
            for layer in active
        ):
            return fallback
        return _outlined(fallback, *hulls.pop())

    def _hull(self, pad, layer: int) -> tuple[tuple[Point, ...], int]:
        """The convex hull of a pad's copper on one layer.

        Outputs:
            Corners in nm, in order, and the radius that rounds them, with 2 nm for
            KiCad's rounding.
        """
        import pcbnew

        if not self._is_plain(pad, layer):
            return _polygon_hull(pad.GetEffectivePolygon(layer, pcbnew.ERROR_OUTSIDE))
        size, center = pad.GetSize(layer), pad.ShapePos(layer)
        radius = {
            pcbnew.PAD_SHAPE_RECT: 0,
            pcbnew.PAD_SHAPE_OVAL: min(int(size.x), int(size.y)) // 2,
        }.get(pad.GetShape(layer), int(pad.GetRoundRectCornerRadius(layer)))
        across, along = size.x / 2 - radius, size.y / 2 - radius
        angle = math.radians(pad.GetOrientationDegrees())
        sine, cosine = math.sin(angle), math.cos(angle)
        corners = convex_hull(
            (
                round(center.x + x * cosine + y * sine),
                round(center.y + y * cosine - x * sine),
            )
            for x in (-across, across)
            for y in (-along, along)
        )
        return tuple(Point(*corner) for corner in corners), radius + 2


_pad_obstacle = PadObstacle()


class TrackObstacles:
    """Builds the obstacles that cover a straight native track."""

    def __call__(self, item, layers: tuple[str, ...], net: str) -> list[Obstacle]:
        """Cover a native straight trace with bounded, inflated capsules."""
        return self.between(
            item.GetStart(), item.GetEnd(), copper_width(item), layers, net
        )

    @staticmethod
    def between(
        start, end, width: int, layers: tuple[str, ...], net: str, kind: str = "copper"
    ) -> list[Obstacle]:
        """Cover a straight stroke between two native positions.

        Inputs:
            start, end: ends of its centre line.
            width: stroke width in nanometres.
            layers: copper layers it is on.
            net: its net name.
            kind: as for ``Obstacle``.
        """
        dx, dy = int(end.x - start.x), int(end.y - start.y)
        # Exact scanline rasterization makes 2 mm capsules economical while
        # keeping the spatial index local around long diagonal copper.
        pieces = max(1, math.ceil(max(abs(dx), abs(dy)) / 2_000_000))
        # Integer interpolation can shift each piece endpoint by up to sqrt(2) nm.
        radius = math.ceil(width / 2) + 2
        result = []
        for index in range(pieces):
            x1 = int(start.x) + dx * index // pieces
            y1 = int(start.y) + dy * index // pieces
            x2 = int(start.x) + dx * (index + 1) // pieces
            y2 = int(start.y) + dy * (index + 1) // pieces
            result.append(
                Obstacle(
                    Point(min(x1, x2) - radius, min(y1, y2) - radius),
                    Point(max(x1, x2) + radius, max(y1, y2) + radius),
                    layers,
                    net,
                    kind,
                    centerline=(Point(x1, y1), Point(x2, y2)),
                    copper_radius=radius,
                    run=(Point(start.x, start.y), Point(end.x, end.y)),
                )
            )
        return result


_track_boxes = TrackObstacles()


class DrawingObstacles:
    """Builds the obstacles of a text or drawing on copper layers."""

    ARC_STEP = math.radians(10)

    def __call__(self, item, layers: tuple[str, ...]) -> list[Obstacle]:
        """Cover the copper of a text or drawing.

        Inputs:
            item: Native KiCad text or drawing.
            layers: Copper layers it is on.
        Outputs:
            A box around a text and the convex hull of a filled drawing. A drawing that
            is not filled is covered along its stroke, so that what it encloses stays
            free.
        """
        import pcbnew

        if not isinstance(item, pcbnew.PCB_SHAPE):
            return [_box(item, layers, "", "shape")]
        if item.IsAnyFill():
            copper = pcbnew.SHAPE_POLY_SET()
            item.TransformShapeToPolygon(
                copper, item.GetLayer(), 0, pcbnew.FromMM(0.005), pcbnew.ERROR_OUTSIDE
            )
            box = _box(item, layers, item.GetNetname(), "shape")
            hull = _polygon_hull(copper)
            return [_outlined(box, *hull) if hull[0] else box]
        width = item.GetWidth()
        return self.stroke(item, width, layers)

    def stroke(self, shape, width: int, layers: tuple[str, ...]) -> list[Obstacle]:
        """Cover the line of a drawing.

        Inputs:
            shape: Native KiCad drawing.
            width: width to cover in nanometres, half on each side of the line.
            layers: Copper layers to cover.
        """
        import pcbnew

        if shape.GetShape() in (pcbnew.SHAPE_T_ARC, pcbnew.SHAPE_T_CIRCLE):
            # The arc bulges out between two of its points.
            bulge = shape.GetRadius() * (1 - math.cos(self.ARC_STEP / 2))
            width += 2 * math.ceil(bulge)
        points = self._points(shape)
        return [
            obstacle
            for start, end in zip(points, points[1:])
            for obstacle in _track_boxes.between(
                start, end, width, layers, shape.GetNetname(), "shape"
            )
        ]

    def _points(self, shape) -> list:
        """The native positions that the stroke of a drawing joins in turn."""
        import pcbnew

        kind = shape.GetShape()
        if kind == pcbnew.SHAPE_T_RECT:
            corners = list(shape.GetRectCorners())
            return [*corners, corners[0]]
        if kind == pcbnew.SHAPE_T_POLY:
            corners = list(shape.GetPolyPoints())
            return [*corners, corners[0]]
        if kind == pcbnew.SHAPE_T_BEZIER:
            return list(shape.GetBezierPoints())
        if kind == pcbnew.SHAPE_T_SEGMENT:
            return [shape.GetStart(), shape.GetEnd()]
        centre, radius = shape.GetCenter(), shape.GetRadius()
        first = (
            shape.GetStart() if kind == pcbnew.SHAPE_T_ARC else shape.GetEnd()
        ) - centre
        begin = math.atan2(first.y, first.x)
        turn = shape.GetArcAngle().AsRadians()
        steps = math.ceil(abs(turn) / self.ARC_STEP)
        return [
            pcbnew.VECTOR2I(
                round(centre.x + radius * math.cos(begin + turn * step / steps)),
                round(centre.y + radius * math.sin(begin + turn * step / steps)),
            )
            for step in range(steps + 1)
        ]


drawing_obstacles = DrawingObstacles()


class EdgeObstacles:
    """Builds the obstacles that keep copper off the board's outline and cut-outs."""

    def __call__(self, board, layers: tuple[str, ...]) -> list[Obstacle]:
        """Cover the edge clearance on both sides of every edge.

        KiCad measures it from the middle of the drawn line, whatever the line's width.

        Inputs:
            board: Loaded KiCad board.
            layers: Copper layers of the board.
        """
        import pcbnew

        clearance = max(0, int(board.GetDesignSettings().m_CopperEdgeClearance))
        return [
            replace(obstacle, kind="keepout", boundary_only=True)
            for item in chain(
                board.GetDrawings(),
                *(part.GraphicalItems() for part in board.GetFootprints()),
            )
            if isinstance(item, pcbnew.PCB_SHAPE)
            and item.GetLayer() == pcbnew.Edge_Cuts
            for obstacle in drawing_obstacles.stroke(item, 2 * clearance, layers)
        ]


edge_obstacles = EdgeObstacles()


class CopperDrawings:
    """Lists the visible text and drawings of a board and its parts."""

    def __call__(self, board):
        """Leave out net ties: their drawings join their pads and KiCad allows them."""
        yield from board.GetDrawings()
        for part in board.GetFootprints():
            if part.IsNetTie():
                continue
            yield from part.GraphicalItems()
            yield from (field for field in part.GetFields() if field.IsVisible())


copper_drawings = CopperDrawings()


class MaskOpenings:
    """Builds the obstacles that keep tracks out of openings drawn in the solder mask.

    KiCad allows an opening to lay bare the copper of one net. Other copper has to stay
    outside it, by the board's clearance between mask and copper, which is often 0.
    """

    def __call__(self, board, layers: tuple[str, ...]) -> list[Obstacle]:
        """Cover every opening on the outer copper layers.

        Inputs:
            board: Loaded KiCad board.
            layers: Copper layers of the board.
        Outputs:
            Obstacles that only the net of the pads in them may enter, and no net when
            they hold none. Nothing for an opening whose obstacles hold pads of several
            nets, because it leaves their tracks no other way, or for one of a part that
            allows such bridges.
        """
        import pcbnew

        clearance = max(0, board.GetDesignSettings().m_SolderMaskToCopperClearance)
        result = []
        for copper, mask in (
            (pcbnew.F_Cu, pcbnew.F_Mask),
            (pcbnew.B_Cu, pcbnew.B_Mask),
        ):
            name = board.GetStandardLayerName(copper)
            for item in copper_drawings(board) if name in layers else ():
                part = item.GetParentFootprint()
                if not item.IsOnLayer(mask) or part and part.AllowSolderMaskBridges():
                    continue
                cover = [
                    self._grown(obstacle, clearance)
                    for obstacle in drawing_obstacles(item, (name,))
                ]
                box = item.GetBoundingBox()
                box.Inflate(clearance)
                nets = {
                    pad.GetNetname()
                    for pad in board.GetPads()
                    if pad.IsOnLayer(copper)
                    and box.Intersects(pad.GetBoundingBox())
                    and self._holds(
                        cover, pad.GetEffectivePolygon(copper, pcbnew.ERROR_INSIDE)
                    )
                } - {""}
                if len(nets) > 1:
                    continue
                use = {"kind": "copper", "net": nets.pop()} if nets else {}
                result.extend(replace(obstacle, **use) for obstacle in cover)
        return result

    @staticmethod
    def _grown(obstacle: Obstacle, distance: int) -> Obstacle:
        """A keepout that reaches a distance in nm beyond an obstacle."""
        lower, upper = obstacle.lower, obstacle.upper
        return replace(
            obstacle,
            lower=Point(lower.x - distance, lower.y - distance),
            upper=Point(upper.x + distance, upper.y + distance),
            copper_radius=obstacle.copper_radius + distance if obstacle.lines else 0,
            net="",
            kind="keepout",
            boundary_only=True,
        )

    @staticmethod
    def _holds(cover: list[Obstacle], copper) -> bool:
        """Whether a native polygon lies in one of the obstacles, at least in part."""
        import pcbnew

        for obstacle in cover:
            lower, upper = obstacle.lower, obstacle.upper
            area = pcbnew.SHAPE_POLY_SET()
            area.NewOutline()
            for corner in obstacle.outline or (
                lower,
                Point(upper.x, lower.y),
                upper,
                Point(lower.x, upper.y),
            ):
                area.Append(corner.x, corner.y)
            if obstacle.centerline:
                first, last = obstacle.centerline
                area = pcbnew.SEG(
                    pcbnew.VECTOR2I(first.x, first.y), pcbnew.VECTOR2I(last.x, last.y)
                )
            if copper.Collide(area, obstacle.copper_radius):
                return True
        return False


mask_openings = MaskOpenings()


class RemovalValidation:
    """Checks that requested copper removals name only removable items of one net."""

    def __call__(self, board, removals: list[dict[str, str]], net: str) -> set[str]:
        """Select only exact, ungrouped and unlocked native copper for one net."""
        import pcbnew

        tracks = {item.m_Uuid.AsString(): item for item in board.GetTracks()}
        selected: set[str] = set()
        for removal in removals:
            if not isinstance(removal, dict) or set(removal) != {"kind", "uuid"}:
                raise ValueError("Each removal requires only kind and UUID")
            kind, identifier = removal["kind"], removal["uuid"]
            if kind not in {"segment", "via", "arc"} or not isinstance(identifier, str):
                raise ValueError(
                    "Removal kind must be segment, via, or arc with a UUID"
                )
            try:
                if str(uuid.UUID(identifier)) != identifier.lower():
                    raise ValueError("UUID must use standard hyphenated form")
            except ValueError as exc:
                raise ValueError(f"Invalid copper UUID: {identifier}") from exc
            if identifier in selected or identifier not in tracks:
                raise ValueError(f"Copper UUID is missing or repeated: {identifier}")
            item = tracks[identifier]
            actual = (
                "via"
                if isinstance(item, pcbnew.PCB_VIA)
                else "arc"
                if isinstance(item, pcbnew.PCB_ARC)
                else "segment"
            )
            if actual != kind or item.GetNetname() != net:
                raise ValueError(
                    f"Copper removal kind or net does not match: {identifier}"
                )
            if item.IsLocked() or item.GetParentGroup() is not None:
                raise ValueError(
                    f"Refusing to remove locked or grouped copper: {identifier}"
                )
            selected.add(identifier)
        return selected


validate_removals = RemovalValidation()


class NativeObstacleReader:
    """Reads the obstacle model of a saved board into a snapshot."""

    def __call__(
        self,
        path: Path,
        net: str,
        *,
        assume_refill: bool = False,
        removals: list[dict[str, str]] | None = None,
    ) -> NativeSnapshot:
        """Capture saved bytes, inspect a temporary copy, and reject a changing source."""
        import pcbnew

        source = path.resolve()
        if source.suffix.lower() != ".kicad_pcb" or not source.is_file():
            raise ValueError("Expected an existing saved KiCad PCB snapshot")
        if not net:
            raise ValueError("A target net is required")
        original = source.read_bytes()
        digest = hashlib.sha256(original).hexdigest()
        rules_path = source.with_suffix(".kicad_pro")
        rules_bytes = rules_path.read_bytes() if rules_path.is_file() else None
        copper_thicknesses = _configured_copper_thicknesses(original)
        with tempfile.TemporaryDirectory(prefix="autopcb-route-read-") as directory:
            snapshot = Path(directory) / source.name
            snapshot.write_bytes(original)
            if rules_bytes is not None:
                snapshot.with_suffix(rules_path.suffix).write_bytes(rules_bytes)
            board = pcbnew.LoadBoard(str(snapshot))
            if board is None or board.FindNet(net) is None:
                raise ValueError(f"Net is not present on the saved PCB: {net}")
            removed_ids = validate_removals(board, removals or [], net)
            if board.GetCopperLayerCount() > len(COPPER_LAYERS):
                raise ValueError(
                    "The saved board exceeds KiCad's supported copper-layer count"
                )
            enabled_layers = tuple(
                board.GetStandardLayerName(layer)
                for layer in board.GetEnabledLayers().CuStack()
            )
            layer_ids = {layer: board.GetLayerID(layer) for layer in enabled_layers}
            if not enabled_layers:
                raise ValueError(
                    "The saved board has no supported enabled copper layers"
                )
            obstacles = [
                *edge_obstacles(board, enabled_layers),
                *mask_openings(board, enabled_layers),
            ]
            vias: list[ExistingVia] = []
            for pad in board.GetPads():
                layers = tuple(
                    layer
                    for layer, identifier in layer_ids.items()
                    if pad.IsOnLayer(identifier)
                )
                drill = pad.GetDrillSize()
                if drill.x or drill.y:
                    # All plated and non-plated holes constrain through-via placement
                    # and routing clearance even when no copper pad is on that layer.
                    layers = enabled_layers
                if layers:
                    obstacles.append(_pad_obstacle(board, pad, layers))
            for track in board.GetTracks():
                if track.m_Uuid.AsString() in removed_ids:
                    continue
                if isinstance(track, pcbnew.PCB_VIA):
                    layers = tuple(
                        layer
                        for layer, identifier in layer_ids.items()
                        if track.IsOnLayer(identifier)
                    )
                    kind = "via"
                    if track.GetNetname() == net:
                        position = track.GetPosition()
                        vias.append(
                            ExistingVia(
                                Point(int(position.x), int(position.y)),
                                net,
                                tuple(
                                    (layer, copper_width(track, layer=layer_ids[layer]))
                                    for layer in layers
                                ),
                                int(track.GetDrillValue()),
                                track.GetViaType() == pcbnew.VIATYPE_THROUGH,
                            )
                        )
                else:
                    name = board.GetStandardLayerName(track.GetLayer())
                    layers = (name,) if name in layer_ids else ()
                    kind = "copper"
                if layers:
                    if kind == "copper" and not isinstance(track, pcbnew.PCB_ARC):
                        obstacles.extend(
                            _track_boxes(track, layers, track.GetNetname())
                        )
                    elif kind == "via":
                        obstacles.append(_via_obstacle(board, track, layers))
                    else:
                        obstacles.append(_box(track, layers, track.GetNetname(), kind))
            for item in copper_drawings(board):
                layers = tuple(
                    layer
                    for layer, identifier in layer_ids.items()
                    if item.IsOnLayer(identifier)
                )
                if layers:
                    obstacles.extend(drawing_obstacles(item, layers))
            ignored_zones = 0
            for zone in native_zones(board):
                layers = tuple(
                    layer
                    for layer, identifier in layer_ids.items()
                    if zone.IsOnLayer(identifier)
                )
                if not layers:
                    continue
                if zone.GetIsRuleArea():
                    # A refill never removes a rule-area/keepout constraint.
                    obstacles.extend(rule_area_obstacles(zone, layers))
                elif assume_refill:
                    ignored_zones += 1
                else:
                    # The outline box is conservative: this may rule out feasible
                    # paths, but never pretends a foreign zone is empty.
                    obstacles.append(_box(zone, layers, zone.GetNetname(), "shape"))
            reference_status = "project_rules_missing"
            reference_count = 0
            reference_unmodeled = ()
            if rules_bytes is not None:
                from pcb.net_routing.reference import (
                    project_high_speed_nets,
                    reference_corridors,
                )

                board_nets = {
                    item.GetNetname()
                    for item in (*board.GetPads(), *board.GetTracks())
                    if item.GetNetname()
                }
                critical = project_high_speed_nets(rules_path, board_nets)
                corridors = reference_corridors(board, critical, project=rules_path)
                obstacles.extend(corridors.obstacles)
                reference_count = len(corridors.obstacles)
                reference_unmodeled = corridors.unsupported_items
                reference_status = (
                    "unmodeled_inner_high_speed"
                    if reference_unmodeled
                    else "local_reservations_only"
                )
        if (
            not source.is_file()
            or hashlib.sha256(source.read_bytes()).hexdigest() != digest
        ):
            raise RuntimeError(
                "Saved PCB changed during inspection; discard this proposal"
            )
        if (rules_path.read_bytes() if rules_path.is_file() else None) != rules_bytes:
            raise RuntimeError("Project net-class rules changed during inspection")
        return NativeSnapshot(
            digest,
            tuple(obstacles),
            ignored_zones,
            tuple(vias),
            copper_thicknesses,
            reference_status,
            reference_count,
            reference_unmodeled,
            enabled_layers,
        )


read_native_obstacles = NativeObstacleReader()


class NativeZones:
    """Lists the copper zones and rule areas of a board and its footprints."""

    def __call__(self, board):
        """Include rule areas owned by footprints as well as by the board."""
        seen = set()
        for zone in chain(
            board.Zones(), *(part.Zones() for part in board.GetFootprints())
        ):
            uid = zone.m_Uuid.AsString()
            if uid not in seen:
                seen.add(uid)
                yield zone


native_zones = NativeZones()
