"""necks.py: group the unchanged copper that an edit cannot have affected.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations


class NeckRegions:
    """Groups unchanged copper that an edit cannot have affected."""

    @staticmethod
    def inventory(board, layers: tuple) -> dict:
        """Describe every track and pad of a board.

        Inputs:
            board: The loaded board.
            layers: Enabled copper layers.
        Outputs:
            Mapping from uuid to (item, (net, active layers, geometry), active layers,
            bounding box (left, top, right, bottom) in nm).
        """
        import pcbnew
        from core.pcb_io import copper_width

        result = {}
        for item in (*board.GetTracks(), *board.GetPads()):
            net = str(item.GetNetname())
            active = frozenset(layer for layer in layers if item.IsOnLayer(layer))
            if isinstance(item, pcbnew.PCB_VIA):
                p = item.GetPosition()
                geometry = (
                    "via",
                    p.x,
                    p.y,
                    item.GetDrill(),
                    item.GetViaType(),
                    tuple(
                        (layer, copper_width(item, layer=layer))
                        for layer in sorted(active)
                    ),
                )
            elif isinstance(item, pcbnew.PAD):
                p, size = item.GetPosition(), item.GetSize()
                geometry = (
                    "protected_pad",
                    p.x,
                    p.y,
                    size.x,
                    size.y,
                    item.GetOrientationDegrees(),
                )
            elif isinstance(item, pcbnew.PCB_ARC):
                a, b, mid = item.GetStart(), item.GetEnd(), item.GetMid()
                geometry = (
                    "arc",
                    a.x,
                    a.y,
                    b.x,
                    b.y,
                    mid.x,
                    mid.y,
                    item.GetWidth(),
                )
            else:
                a, b = item.GetStart(), item.GetEnd()
                geometry = ("track", a.x, a.y, b.x, b.y, item.GetWidth())
            box = item.GetBoundingBox()
            result[item.m_Uuid.AsString()] = (
                item,
                (net, active, geometry),
                active,
                (box.GetX(), box.GetY(), box.GetRight(), box.GetBottom()),
            )
        return result

    @staticmethod
    def remote(value: tuple, touched: list) -> bool:
        """Say whether an item is clear of every touched item.

        Inputs:
            value: An inventory entry.
            touched: Inventory entries of the changed items.
        Outputs:
            True when no touched item on a shared layer lies within 1 mm of the item's
            bounding box.
        """
        _, _, active, (x0, y0, x1, y1) = value
        for _, _, other_layers, (a0, b0, a1, b1) in touched:
            if (
                active & other_layers
                and x0 <= a1 + 1000000
                and a0 <= x1 + 1000000
                and y0 <= b1 + 1000000
                and b0 <= y1 + 1000000
            ):
                return False
        return True

    @staticmethod
    def group(stable: dict, after) -> dict[str, str]:
        """Group stable items into connected regions of one net.

        Inputs:
            stable: Mapping from uuid to item.
            after: The loaded board, whose connectivity joins the items.
        Outputs:
            Mapping from uuid to the smallest uuid of its region.
        """
        connectivity = after.GetConnectivity()
        connectivity.Build(after)
        regions, pending = {}, set(stable)
        while pending:
            first = min(pending)
            pending.remove(first)
            queue = [first]
            while queue:
                uid = queue.pop()
                regions[uid] = first
                item = stable[uid]
                for other in (
                    *connectivity.GetConnectedTracks(item),
                    *connectivity.GetConnectedPads(item),
                ):
                    key = other.m_Uuid.AsString()
                    if key in pending and other.GetNetCode() == item.GetNetCode():
                        pending.remove(key)
                        queue.append(key)
        return regions

    @staticmethod
    def unchanged(before, after) -> dict[str, str]:
        """Group unchanged copper remote from edits on nets without zones.

        Callers must first verify protected footprint geometry and layer settings. A
        one-millimetre halo conservatively excludes every item near changed copper; this
        is only for identical native neck measurements, never new measurements.

        Inputs:
            before, after: The loaded boards before and after the edit.
        Outputs:
            Mapping from uuid to its region, for items on nets without zones or arcs.
        """
        import pcbnew

        layers = tuple(after.GetEnabledLayers().CuStack())
        zoned = {
            str(z.GetNetname())
            for board in (before, after)
            for z in board.Zones()
            if not z.GetIsRuleArea()
        }
        unsupported = {
            str(t.GetNetname())
            for board in (before, after)
            for t in board.GetTracks()
            if isinstance(t, pcbnew.PCB_ARC)
        }

        original = NeckRegions.inventory(before, layers)
        candidate = NeckRegions.inventory(after, layers)
        changed = {
            uid
            for uid in original.keys() | candidate.keys()
            if uid not in original
            or uid not in candidate
            or original[uid][1] != candidate[uid][1]
        }
        touched = [
            value
            for inventory_ in (original, candidate)
            for uid, value in inventory_.items()
            if uid in changed
        ]

        stable = {
            uid: value[0]
            for uid, value in candidate.items()
            if uid not in changed
            and value[1][0]
            and value[1][0] not in zoned | unsupported
            and NeckRegions.remote(value, touched)
        }
        return NeckRegions.group(stable, after)
