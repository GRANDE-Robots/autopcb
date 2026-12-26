"""pour_pieces.py: tell which copper of a net touches which piece of its pours.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from collections.abc import Iterator

from core.pcb_io import copper_width


class PourPieces:
    """The pieces that the filled zones of a net consist of."""

    # Spokes end on the edge of their pad, up to the rounding of curves.
    TOUCHING = 1000

    def __init__(self, board, net: str):
        """Read the pieces.

        Inputs:
            board: native board with its zones filled.
            net: net name.
        """
        import pcbnew

        self.copper = [
            item
            for item in (*board.GetPads(), *board.GetTracks())
            if item.GetNetname() == net
        ]
        self._pieces = [
            (layer, piece, piece.BBox(self.TOUCHING))
            for zone in board.Zones()
            if zone.GetNetname() == net and not zone.GetIsRuleArea()
            for layer in zone.GetLayerSet().CuStack()
            for fill in (zone.GetFilledPolysList(layer),)
            for index in range(fill.OutlineCount())
            for piece in (pcbnew.SHAPE_POLY_SET(fill.Outline(index)),)
        ]

    def at(self, layer: int, place) -> Iterator:
        """The pads, tracks and vias that touch the piece at a place on a layer."""
        for on, piece, box in self._pieces:
            if on == layer and box.Contains(place) and piece.Contains(place):
                yield from self._touching(layer, piece, box)

    def alone(self, pad) -> set[int]:
        """The layers on which a pad touches only pieces that touch nothing else."""
        uuid, own, shared = pad.m_Uuid.AsString(), set(), set()
        for layer, piece, box in self._pieces:
            if layer not in shared and self._touches(pad, layer, piece, box):
                own.add(layer)
                if any(
                    item.m_Uuid.AsString() != uuid
                    for item in self._touching(layer, piece, box)
                ):
                    shared.add(layer)
        return own - shared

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
