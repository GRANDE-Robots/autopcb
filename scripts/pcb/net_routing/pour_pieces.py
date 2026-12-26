"""pour_pieces.py: tell which copper of a net touches which piece of its pours.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator

from core.pcb_io import copper_width


class PourPieces:
    """The pieces that the filled zones of a net consist of."""

    # Spokes end on the edge of their pad, up to the rounding of curves, in nm.
    TOUCHING = 1000

    def __init__(self, board, net: str):
        """Read the pieces.

        Inputs:
            board: native board with its zones filled.
            net: net name.
        """
        import pcbnew

        items = (*board.GetPads(), *board.GetTracks())
        self.copper = [item for item in items if item.GetNetname() == net]
        self._obstacles = [
            item
            for item in items
            if item.GetNetname() != net or isinstance(item, pcbnew.PAD)
        ]
        self._pieces = [
            (layer, piece, piece.BBox(self.TOUCHING), zone)
            for zone in board.Zones()
            if zone.GetNetname() == net and not zone.GetIsRuleArea()
            for layer in zone.GetLayerSet().CuStack()
            for fill in (zone.GetFilledPolysList(layer),)
            for index in range(fill.OutlineCount())
            for piece in (pcbnew.SHAPE_POLY_SET(fill.Outline(index)),)
        ]

    def at(self, layer: int, place) -> Iterator:
        """The pads, tracks and vias that touch the piece at a place on a layer."""
        for on, piece, box, _ in self._pieces:
            if on == layer and box.Contains(place) and piece.Contains(place):
                yield from self._touching(layer, piece, box)

    def piece(self, layer: int, place) -> int | None:
        """The number of the piece at a place on a layer; None beside the pours."""
        return next(
            (
                number
                for number, (on, piece, box, _) in enumerate(self._pieces)
                if on == layer and box.Contains(place) and piece.Contains(place)
            ),
            None,
        )

    def alone(self, pad, room: int = 0) -> set[int]:
        """The layers on which the spokes of a pad lead only to pieces that touch
        nothing else.

        Inputs:
            pad: a native pad of the net.
            room: distance in nm that the middle of a via keeps from other copper. One
                of these pieces has to have a place for it.
        """
        uuid, reached = pad.m_Uuid.AsString(), defaultdict(list)
        for layer, piece, box, zone in self._pieces:
            if self._spoked(pad, zone) and self._touches(pad, layer, piece, box):
                reached[layer].append((piece, box))
        return {
            layer
            for layer, pieces in reached.items()
            if not any(
                item.m_Uuid.AsString() != uuid
                for piece, box in pieces
                for item in self._touching(layer, piece, box)
            )
            and any(self._holds(piece, box, room) for piece, box in pieces)
        }

    @staticmethod
    def _spoked(pad, zone) -> bool:
        """Whether a zone joins a pad by thermal spokes."""
        import pcbnew

        own = pad.GetZoneConnectionOverrides(None)
        inherited = own == pcbnew.ZONE_CONNECTION_INHERITED
        kind = zone.GetPadConnection() if inherited else own
        return kind == pcbnew.ZONE_CONNECTION_THERMAL or (
            kind == pcbnew.ZONE_CONNECTION_THT_THERMAL
            and pad.GetAttribute() == pcbnew.PAD_ATTRIB_PTH
        )

    def _holds(self, piece, box, room: int) -> bool:
        """Whether the middle of a new via has a place on a piece of a pour.

        Inputs:
            piece: the piece.
            box: its bounding box.
            room: distance in nm that it keeps from every pad and from the tracks and
                vias of other nets, on any layer.
        """
        import pcbnew

        places, taken = pcbnew.SHAPE_POLY_SET(piece), pcbnew.SHAPE_POLY_SET()
        near = pcbnew.BOX2I(box.GetPosition(), box.GetSize())
        near.Inflate(room)
        for item in self._obstacles:
            if near.Intersects(item.GetBoundingBox()):
                for layer in item.GetLayerSet().CuStack():
                    item.TransformShapeToPolygon(
                        taken, layer, room, self.TOUCHING, pcbnew.ERROR_INSIDE
                    )
        places.BooleanSubtract(taken)
        return places.OutlineCount() > 0

    def _touching(self, layer: int, piece, box) -> Iterator:
        """The pads, tracks and vias that touch a piece with a bounding box."""
        return (item for item in self.copper if self._touches(item, layer, piece, box))

    def _touches(self, item, layer: int, piece, box) -> bool:
        """Whether a pad, track or via touches a piece with a bounding box."""
        import pcbnew

        if not item.IsOnLayer(layer) or not box.Intersects(item.GetBoundingBox()):
            return False
        if isinstance(item, pcbnew.PAD):
            shape = item.GetEffectivePolygon(layer, pcbnew.ERROR_INSIDE)
            return shape.Collide(piece, self.TOUCHING)
        return piece.Collide(
            pcbnew.SEG(item.GetStart(), item.GetEnd()),
            copper_width(item, layer=layer) // 2,
        )
