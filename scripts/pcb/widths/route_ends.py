"""route_ends.py: constrain and offer the end points of a rerouted run.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import math

from core.pcb_io import typed_copper


class RouteEnds:
    """Constrains and offers the end points of a rerouted run."""

    @staticmethod
    def headings(board, track, *, removed_ids=frozenset(), endpoints=None):
        """Constrain new ends against a single fixed neighbor, without constraining branches.

        Inputs:
            board: The loaded board.
            track: The track being replaced.
            removed_ids: Uuids of all tracks being replaced.
            endpoints: The (start, end) points in nm; the track's own ends when None.
        Outputs:
            A tuple of two entries, one per end. Each is a frozenset of the allowed
            direction indices, the neighbor's direction and the two adjacent 45-degree
            steps, or None when the end touches a pad or via, has no single neighbor, or
            the neighbor is not horizontal, vertical or 45 degrees.
        """
        import pcbnew
        from core.pcb_io import copper_width
        from pcb.grid.headings import DIRECTIONS

        net, layer = track.GetNetCode(), track.GetLayer()
        omitted = removed_ids | {track.m_Uuid.AsString()}
        copper = [
            x
            for x in board.GetTracks()
            if x.m_Uuid.AsString() not in omitted
            and x.GetNetCode() == net
            and x.IsOnLayer(layer)
        ]
        result = []
        a, b = endpoints or (track.GetStart(), track.GetEnd())
        for start, point in ((True, a), (False, b)):
            anchored = any(
                p.GetNetCode() == net and p.IsOnLayer(layer) and p.HitTest(point)
                for p in board.GetPads()
            )
            anchored |= any(
                isinstance(x, pcbnew.PCB_VIA)
                and (x.GetPosition().x - point.x) ** 2
                + (x.GetPosition().y - point.y) ** 2
                <= (copper_width(x, layer=layer) / 2) ** 2
                for x in copper
            )
            neighbors = [
                x
                for x in copper
                if not isinstance(x, (pcbnew.PCB_VIA, pcbnew.PCB_ARC))
                and point in (x.GetStart(), x.GetEnd())
            ]
            if anchored or len(neighbors) != 1:
                result.append(None)
                continue
            neighbor = neighbors[0]
            other = (
                neighbor.GetEnd()
                if neighbor.GetStart() == point
                else neighbor.GetStart()
            )
            dx, dy = (
                (point.x - other.x, point.y - other.y)
                if start
                else (other.x - point.x, other.y - point.y)
            )
            if not (dx or dy) or (dx and dy and abs(dx) != abs(dy)):
                result.append(None)
                continue
            direction = DIRECTIONS.index(((dx > 0) - (dx < 0), (dy > 0) - (dy < 0)))
            result.append(
                frozenset((direction, (direction - 1) % 8, (direction + 1) % 8))
            )
        return tuple(result)

    @staticmethod
    def pad_landings(board, chain, terminal, point):
        """Offer nearby landings on the same SMD pad when no branch uses this port.

        Inputs:
            board: The loaded board.
            chain: The tracks of the run.
            terminal: The run's track at this end.
            point: The end point, in nm.
        Outputs:
            A tuple of points in nm that starts with the original end. When no zone is
            on the net, no other track uses the port and the end sits on one SMD pad, it
            adds the pad centre and the points offset along each axis by the smaller of
            0.75 mm and a third of the pad extent, if they are on the pad and within 1.5
            mm of the original end.
        """
        import pcbnew
        from pcb.branch_widths import CopperContacts
        from pcb.grid.points import Point
        from pcb.grid.units import mm

        origin = Point(point.x, point.y)
        layer, net = terminal.GetLayer(), terminal.GetNetCode()
        if any(
            zone.GetNetCode() == net and not zone.GetIsRuleArea()
            for zone in board.Zones()
        ):
            return (origin,)
        connectivity = board.GetConnectivity()
        connectivity.Build(board)
        selected = {item.m_Uuid.AsString() for item in chain}
        for item in map(typed_copper, connectivity.GetConnectedTracks(terminal)):
            if item.m_Uuid.AsString() in selected or not item.IsOnLayer(layer):
                continue
            port = CopperContacts.contact_port(terminal, item)
            if port is None or port == (point.x, point.y):
                return (origin,)
        pads = [
            pad
            for pad in connectivity.GetConnectedPads(terminal)
            if pad.GetNetCode() == net and pad.IsOnLayer(layer) and pad.HitTest(point)
        ]
        if len(pads) != 1 or pads[0].GetAttribute() != pcbnew.PAD_ATTRIB_SMD:
            return (origin,)
        pad = pads[0]
        center, bounds = pad.GetPosition(), pad.GetBoundingBox()
        sites = [Point(center.x, center.y)]
        for axis in (0, 1):
            for sign in (-1, 1):
                x, y = center.x, center.y
                if axis == 0:
                    x += sign * min(mm(0.75), bounds.GetWidth() // 3)
                else:
                    y += sign * min(mm(0.75), bounds.GetHeight() // 3)
                sites.append(Point(x, y))
        return tuple(
            dict.fromkeys(
                (
                    origin,
                    *(
                        site
                        for site in sites
                        if math.hypot(site.x - point.x, site.y - point.y) <= mm(1.5)
                        and pad.HitTest(pcbnew.VECTOR2I(site.x, site.y))
                    ),
                )
            )
        )
