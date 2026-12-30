"""covered.py: find copper that retained copper already covers.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import re
from collections import defaultdict

from core.pcb_io import typed_copper


class CoveredCopper:
    """Finds copper that is already covered by retained copper."""

    @staticmethod
    def contains_track(outer, inner) -> bool:
        """Prove that a straight track's exact round-ended copper covers another.

        Inputs:
            outer, inner: Straight tracks.
        Outputs:
            True when the outer track is at least as wide and both ends of the inner
            track lie within the outer track's round-ended copper.
        """
        width_difference = outer.GetWidth() - inner.GetWidth()
        if width_difference < 0:
            return False
        start, end = outer.GetStart(), outer.GetEnd()
        dx, dy = end.x - start.x, end.y - start.y
        length_squared = dx * dx + dy * dy
        for point in (inner.GetStart(), inner.GetEnd()):
            x, y = point.x - start.x, point.y - start.y
            projection = x * dx + y * dy
            if projection <= 0:
                covered = 4 * (x * x + y * y) <= width_difference**2
            elif projection >= length_squared:
                x, y = point.x - end.x, point.y - end.y
                covered = 4 * (x * x + y * y) <= width_difference**2
            else:
                covered = (
                    4 * (x * dy - y * dx) ** 2 <= width_difference**2 * length_squared
                )
            if not covered:
                return False
        return True

    @staticmethod
    def plated_lands(board):
        """Yield plated objects, whose unchanged drills remove copper on either board.

        Inputs:
            board: The loaded board.
        Outputs:
            A generator of every via, then every plated through-hole pad.
        """
        import pcbnew

        yield from (
            item for item in board.GetTracks() if isinstance(item, pcbnew.PCB_VIA)
        )
        yield from (
            pad
            for pad in board.GetPads()
            if pad.GetAttribute() == pcbnew.PAD_ATTRIB_PTH
        )

    @staticmethod
    def plated_flashes(board) -> frozenset[tuple[str, int]]:
        """Record actual flashed copper so conditional lands cannot become witnesses by accident.

        Inputs:
            board: The loaded board.
        Outputs:
            A frozenset of (uuid, layer) for each plated land flashed on a copper layer.
        """
        layers = tuple(board.GetEnabledLayers().CuStack())
        return frozenset(
            (item.m_Uuid.AsString(), layer)
            for item in CoveredCopper.plated_lands(board)
            for layer in layers
            if item.IsOnLayer(layer) and item.FlashLayer(layer)
        )

    @staticmethod
    def shape(item, layer, rounding):
        """Polygon of an item's copper on one layer.

        Inputs:
            item: A track, pad or via.
            layer: KiCad layer id.
            rounding: Whether the approximation errs outside or inside the true copper.
        Outputs:
            A KiCad polygon set.
        """
        import pcbnew

        polygon = pcbnew.SHAPE_POLY_SET()
        item.TransformShapeToPolygon(polygon, layer, 0, 2000, rounding)
        return polygon

    @staticmethod
    def tracks(board, requested: set[str]) -> frozenset[str]:
        """Find segments fully covered by retained copper on the same net and layer.

        Use an outer polygon for each candidate and inner polygons for curved witnesses.
        A flagged track can support a later deletion only after this pass has committed
        to retaining it. Callers using filled zones must supply a freshly refilled board
        and verify both the zone fills and plated lands on the final native round trip.

        Inputs:
            board: The loaded board.
            requested: Uuids of the tracks to test.
        Outputs:
            A frozenset of the requested uuids whose copper lies entirely in retained
            tracks, pads, plated lands or filled zones of the same net and layer.
            Locked, grouped and masked tracks are never selected.
        """
        candidates, retained = CoveredCopper._split(board, requested)
        witnesses = CoverWitnesses(board, retained)
        selected = set()
        for track in sorted(
            candidates,
            key=lambda item: (
                -item.GetWidth(),
                -item.GetLength(),
                item.m_Uuid.AsString(),
            ),
        ):
            net, layer = track.GetNetCode(), track.GetLayer()
            key, uid = (net, layer), track.m_Uuid.AsString()
            if any(
                CoveredCopper.contains_track(other, track) for other in retained[key]
            ):
                selected.add(uid)
                continue
            if witnesses.covers(track, key):
                selected.add(uid)
            else:
                retained[key].append(track)
                witnesses.add(track, key)
        return frozenset(selected)

    @staticmethod
    def _split(board, requested: set[str]) -> tuple[list, dict]:
        """Split the board's netted straight tracks into those that may be removed
        and those retained.

        Outputs:
            (the requested tracks that are not locked, grouped or masked, the other
            tracks by (net code, layer)).
        """
        import pcbnew

        grouped = {
            item.m_Uuid.AsString()
            for group in board.Groups()
            for item in group.GetItems()
        }
        tracks = [
            item
            for item in board.GetTracks()
            if item.Type() == pcbnew.PCB_TRACE_T and item.GetNetCode() > 0
        ]
        candidates = [
            track
            for track in tracks
            if track.m_Uuid.AsString() in requested
            and track.m_Uuid.AsString() not in grouped
            and not track.IsLocked()
            and not track.HasSolderMask()
        ]
        candidate_ids = {track.m_Uuid.AsString() for track in candidates}
        retained = defaultdict(list)
        for track in tracks:
            if track.m_Uuid.AsString() not in candidate_ids:
                retained[track.GetNetCode(), track.GetLayer()].append(track)
        return candidates, retained

    @staticmethod
    def terminal_ends(board, requested: set[str], bound_rules: str) -> frozenset[str]:
        """Find short duplicate landings at already proven low-current pads.

        Inputs:
            board: The loaded board.
            requested: Uuids of the flagged tracks.
            bound_rules: The compiled branch-width rule block with its proven taps.
        Outputs:
            A frozenset of the uuids of tracks up to 0.05 mm long that join one SMD pad
            and one retained, proven parent that itself enters the same pad, on a net
            without zones.
        """
        import pcbnew
        from pcb.branch_widths import CopperContacts

        proven = set(
            re.findall(
                r'^\(rule "AutoPCB \S+ tap ([0-9a-f-]+)"', bound_rules, re.MULTILINE
            )
        )
        zoned = {
            zone.GetNetCode() for zone in board.Zones() if not zone.GetIsRuleArea()
        }
        connectivity = board.GetConnectivity()
        connectivity.Build(board)
        found = set()
        for stub in board.GetTracks():
            uid = stub.m_Uuid.AsString()
            if (
                uid not in requested
                or uid in proven
                or stub.Type() != pcbnew.PCB_TRACE_T
                or stub.IsLocked()
                or stub.GetParentGroup() is not None
                or stub.HasSolderMask()
                or not 0 < stub.GetLength() <= 50000
                or stub.GetNetCode() in zoned
            ):
                continue
            pads = tuple(connectivity.GetConnectedPads(stub))
            neighbors = tuple(
                typed_copper(item)
                for item in connectivity.GetConnectedTracks(stub)
                if item.m_Uuid != stub.m_Uuid
            )
            if len(pads) != 1 or len(neighbors) != 1:
                continue
            pad, parent = pads[0], neighbors[0]
            layer, net = stub.GetLayer(), stub.GetNetCode()
            if (
                pad.GetAttribute() != pcbnew.PAD_ATTRIB_SMD
                or not pad.IsOnLayer(layer)
                or pad.ConditionallyFlashed(layer)
                or not pad.FlashLayer(layer)
                or pad.GetNetCode() != net
                or parent.GetNetCode() != net
                or parent.Type() != pcbnew.PCB_TRACE_T
                or parent.GetLayer() != layer
                or parent.m_Uuid.AsString() not in proven
                or parent.m_Uuid.AsString() in requested
            ):
                continue
            # The retained trace independently enters this exact pad. The nib
            # joins no other conductor, so it is not a series bottleneck.
            if (
                CopperContacts.contact_port(stub, parent) is not None
                and CopperContacts.contact_port(parent, pad) is not None
                and any(
                    item.m_Uuid == pad.m_Uuid
                    for item in connectivity.GetConnectedPads(parent)
                )
            ):
                found.add(uid)
        return frozenset(found)


class CoverWitnesses:
    """The retained copper of a board that can cover a track, as polygons inside it."""

    def __init__(self, board, retained: dict):
        """Note the pads and plated lands of the board.

        Inputs:
            board: The loaded board.
            retained: Retained tracks by (net code, layer), which may grow.
        """
        import pcbnew

        self.board, self.retained = board, retained
        self.pads = [
            pad
            for pad in board.GetPads()
            if pad.GetAttribute() == pcbnew.PAD_ATTRIB_SMD
            and not (pad.GetDrillSize().x or pad.GetDrillSize().y)
        ]
        self.plated = list(CoveredCopper.plated_lands(board))
        self.flashed = CoveredCopper.plated_flashes(board)
        self.convex = {
            pcbnew.PAD_SHAPE_CIRCLE,
            pcbnew.PAD_SHAPE_RECT,
            pcbnew.PAD_SHAPE_OVAL,
            pcbnew.PAD_SHAPE_ROUNDRECT,
        }
        self.polygons: dict[tuple, list] = {}

    def _of(self, key: tuple) -> list:
        """The (bounding box, polygon) witnesses of one net and layer."""
        import pcbnew

        if key not in self.polygons:
            net, layer = key
            items = list(self.retained[key])
            items.extend(
                pad
                for pad in self.pads
                if pad.GetNetCode() == net
                and pad.IsOnLayer(layer)
                and pad.GetShape(layer) in self.convex
            )
            items.extend(
                item
                for item in self.plated
                if item.GetNetCode() == net
                and (item.m_Uuid.AsString(), layer) in self.flashed
                and not item.ConditionallyFlashed(layer)
                and (
                    not isinstance(item, pcbnew.PAD)
                    or item.GetShape(layer) in self.convex
                )
            )
            copper = [
                CoveredCopper.shape(other, layer, pcbnew.ERROR_INSIDE)
                for other in items
            ]
            copper.extend(
                zone.GetFilledPolysList(layer)
                for zone in self.board.Zones()
                if zone.GetNetCode() == net
                and zone.IsOnLayer(layer)
                and not zone.GetIsRuleArea()
            )
            self.polygons[key] = [
                (polygon.BBox(), polygon)
                for polygon in copper
                if polygon is not None and polygon.OutlineCount() > 0
            ]
        return self.polygons[key]

    def covers(self, track, key: tuple) -> bool:
        """Whether the witnesses of its net and layer cover a track's outer polygon."""
        import pcbnew

        witnesses = self._of(key)
        remaining = CoveredCopper.shape(track, key[1], pcbnew.ERROR_OUTSIDE)
        if remaining.OutlineCount() > 0:
            bounds = remaining.BBox()
            for box, polygon in witnesses:
                if bounds.Intersects(box):
                    remaining.BooleanSubtract(polygon)
                    if remaining.OutlineCount() == 0:
                        return True
        return False

    def add(self, track, key: tuple) -> None:
        """Let a retained track's inner polygon witness later tracks."""
        import pcbnew

        polygon = CoveredCopper.shape(track, key[1], pcbnew.ERROR_INSIDE)
        if polygon.OutlineCount() > 0:
            self._of(key).append((polygon.BBox(), polygon))
