"""series.py: find the runs of series tracks between two fixed end points.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections import deque
from core.pcb_io import copper_boundary
from core.pcb_io import typed_copper


class SeriesRuns:
    """Finds runs of series tracks between two fixed end points of a native board."""

    @staticmethod
    def chain(board, track, *, maximum: int = 32):
        """Extend a uniform-width series run, stopping at pads, vias and branches.

        Inputs:
            board: The loaded board.
            track: Track to start from.
            maximum: Most segments in the run.
        Outputs:
            (tracks, start, end): the run's tracks in order and its two end points in
            nm. A run that closes on itself returns the seed track alone with its own
            ends.
        """
        import pcbnew
        from core.pcb_io import copper_width
        from pcb.branch_widths import CopperContacts

        connectivity = board.GetConnectivity()
        connectivity.Build(board)
        net, layer, width = track.GetNetCode(), track.GetLayer(), track.GetWidth()
        grouped = {
            x.m_Uuid.AsString() for group in board.Groups() for x in group.GetItems()
        }
        path = deque([(track, track.GetStart(), track.GetEnd())])
        selected = {track.m_Uuid.AsString()}
        for left in (True, False):
            while len(path) < maximum:
                item, start, end = path[0 if left else -1]
                point = start if left else end
                if any(
                    p.GetNetCode() == net and p.IsOnLayer(layer) and p.HitTest(point)
                    for p in connectivity.GetConnectedPads(item)
                ):
                    break
                neighbors = []
                ambiguous = False
                for neighbor in map(
                    typed_copper, connectivity.GetConnectedTracks(item)
                ):
                    if neighbor.m_Uuid == item.m_Uuid or not neighbor.IsOnLayer(layer):
                        continue
                    if isinstance(neighbor, pcbnew.PCB_VIA):
                        pos = neighbor.GetPosition()
                        if (pos.x - point.x) ** 2 + (pos.y - point.y) ** 2 <= (
                            copper_width(neighbor, layer=layer) / 2
                        ) ** 2:
                            ambiguous = True
                        continue
                    port = CopperContacts.contact_port(item, neighbor)
                    if port is None:
                        ambiguous = True
                    elif port == (point.x, point.y):
                        neighbors.append(neighbor)
                if ambiguous or len(neighbors) != 1:
                    break
                neighbor = neighbors[0]
                uid = neighbor.m_Uuid.AsString()
                if (
                    uid in selected
                    or isinstance(neighbor, pcbnew.PCB_ARC)
                    or neighbor.GetNetCode() != net
                    or neighbor.GetWidth() != width
                    or neighbor.IsLocked()
                    or uid in grouped
                ):
                    break
                other = (
                    neighbor.GetEnd()
                    if neighbor.GetStart() == point
                    else neighbor.GetStart()
                )
                if other == point:
                    break
                selected.add(uid)
                if left:
                    path.appendleft((neighbor, other, point))
                else:
                    path.append((neighbor, point, other))
        if path[0][1] == path[-1][2]:
            return (track,), track.GetStart(), track.GetEnd()
        return tuple(item for item, _, _ in path), path[0][1], path[-1][2]

    @staticmethod
    def layers(
        board, chain, a, b, copper: dict[str, int], *, connection=None
    ) -> tuple[str, ...]:
        """Allow only series-end transitions that shorten both existing via paths.

        Inputs:
            board: The loaded board.
            chain: The tracks of the run.
            a, b: The end points of the run, each a through via, in nm.
            copper: Copper thickness by layer name.
            connection: Built connectivity; built here when None.
        Outputs:
            A tuple that starts with the run's own layer name, followed by each layer
            within the span of both vias that is neither the run's layer nor a layer
            where their tails land, has at least the run's copper thickness and gives
            both vias a pad no smaller than on the run's layer. Only the own layer when
            its copper thickness is unknown, the net has a zone, either end is not one
            through via whose other side is one track or SMD pad on one other layer, or
            the run touches anything else.
        """
        from core.pcb_io import copper_width

        source = chain[0].GetLayer()
        name = str(board.GetStandardLayerName(source))
        original = (name,)
        net = chain[0].GetNetCode()
        if copper.get(name, 0) <= 0 or any(
            z.GetNetCode() == net and not z.GetIsRuleArea() for z in board.Zones()
        ):
            return original
        stack = tuple(board.GetEnabledLayers().CuStack())
        order = {layer: index for index, layer in enumerate(stack)}
        if connection is None:
            connection = board.GetConnectivity()
            connection.Build(board)
        removed = {t.m_Uuid.AsString() for t in chain}
        vias, outside, limits = [], set(), set(stack)
        exterior = set()
        for point in (a, b):
            end = SeriesRuns._end_via(board, chain[0], point, removed, connection)
            if end is None:
                return original
            via, layer, tails = end
            exterior.add(layer)
            lo, hi = sorted((order[source], order[layer]))
            limits &= set(stack[lo : hi + 1])
            outside.update(tails)
            vias.append(via)
        if vias[0].m_Uuid == vias[1].m_Uuid:
            return original
        allowed = outside | {v.m_Uuid.AsString() for v in vias}
        for item in chain:
            if connection.GetConnectedPads(item):
                return original
            if any(
                t.m_Uuid.AsString() not in removed | allowed
                for t in connection.GetConnectedTracks(item)
            ):
                return original
        choices = [
            str(board.GetStandardLayerName(layer))
            for layer in stack
            if layer in limits - exterior - {source}
            and copper.get(str(board.GetStandardLayerName(layer)), 0) >= copper[name]
            and all(
                v.IsOnLayer(layer)
                and copper_width(v, layer=layer) >= copper_width(v, layer=source)
                for v in vias
            )
        ]
        return original + tuple(choices)

    @staticmethod
    def _end_via(board, first, point, removed: set[str], connection):
        """The through via at one end of a run and the layer it goes on to.

        Inputs:
            board: The loaded board.
            first: A track of the run, which gives its net and layer.
            point: The end point, in nm.
            removed: Uuids of the run's tracks.
            connection: Built connectivity.
        Outputs:
            (via, the one other layer of its tracks and SMD pads, uuids of those
            tracks), or None when the end is not one through via whose other side is
            one layer.
        """
        import pcbnew

        source, net = first.GetLayer(), first.GetNetCode()
        stack = tuple(board.GetEnabledLayers().CuStack())
        candidates = [
            v
            for v in board.GetTracks()
            if isinstance(v, pcbnew.PCB_VIA)
            and v.GetNetCode() == net
            and v.IsOnLayer(source)
            and v.GetPosition() == point
        ]
        if len(candidates) != 1:
            return None
        via = candidates[0]
        if via.GetViaType() != pcbnew.VIATYPE_THROUGH or via.GetDrill() <= 0:
            return None
        tails = [
            t
            for t in map(typed_copper, connection.GetConnectedTracks(via))
            if t.m_Uuid != via.m_Uuid and t.m_Uuid.AsString() not in removed
        ]
        if any(
            isinstance(t, (pcbnew.PCB_VIA, pcbnew.PCB_ARC)) or t.GetNetCode() != net
            for t in tails
        ):
            return None
        layers = {t.GetLayer() for t in tails}
        for pad in connection.GetConnectedPads(via):
            pad_layers = [layer for layer in stack if pad.IsOnLayer(layer)]
            if (
                pad.GetNetCode() != net
                or pad.GetAttribute() != pcbnew.PAD_ATTRIB_SMD
                or pad.GetDrillSize().x
                or pad.GetDrillSize().y
                or len(pad_layers) != 1
            ):
                return None
            layers.add(pad_layers[0])
        if len(layers) != 1 or source in layers:
            return None
        return via, next(iter(layers)), {t.m_Uuid.AsString() for t in tails}

    @staticmethod
    def endpoint_aliases(board, tracks, open_ports, connection):
        """Match unique, overlapping trace ends between two fixed through vias.

        Inputs:
            board: The loaded board.
            tracks: Mapping from uuid to the run's tracks.
            open_ports: Mapping from each free end point, in nm, to the uuid of its
                track.
            connection: Built connectivity.
        Outputs:
            A mapping from each loose end point to the lower of its matched pair. None
            when the run does not end on exactly two through vias, or a loose end has no
            unique mate within 0.1 mm or a quarter of the narrower width, whichever is
            smaller.
        """
        import pcbnew

        anchors = tuple(copper_boundary(board, tracks.values()).values())
        if len(anchors) != 2 or any(
            not isinstance(item, pcbnew.PCB_VIA)
            or item.GetViaType() != pcbnew.VIATYPE_THROUGH
            for item in anchors
        ):
            return None
        anchor_points = {
            (item.GetPosition().x, item.GetPosition().y) for item in anchors
        }
        if len(anchor_points) != 2 or not anchor_points <= open_ports.keys():
            return None
        loose_ports = {
            point: uid
            for point, uid in open_ports.items()
            if point not in anchor_points
        }
        matches = {}
        for point, uid in loose_ports.items():
            track = tracks[uid]
            adjacent = {
                item.m_Uuid.AsString() for item in connection.GetConnectedTracks(track)
            }
            mates = [
                other
                for other, other_uid in loose_ports.items()
                if other_uid != uid
                and other_uid in adjacent
                and math.dist(point, other)
                <= min(100000, track.GetWidth() // 4, tracks[other_uid].GetWidth() // 4)
            ]
            if len(mates) != 1:
                return None
            matches[point] = mates[0]
        if any(matches.get(other) != point for point, other in matches.items()):
            return None
        return {point: min(point, other) for point, other in matches.items()}

    @staticmethod
    def anchored(
        board, track, *, connection=None, maximum: int = 64, allow_pads: bool = False
    ):
        """Find a complete same-layer path using both copper contact and centerlines.

        A wide chamfer can touch the segment two steps away. Require a single centerline
        path, then let ``layers`` prove both external via contacts.

        Inputs:
            board: The loaded board.
            track: Track to start from.
            connection: Built connectivity; built here when None.
            maximum: Most tracks in the run.
            allow_pads: Accept runs that touch pads; the two contacts must then be SMD
                or through-hole pads or vias on the net and layer.
        Outputs:
            (tracks, start, end) with the end points as KiCad points in nm, or None when
            the run is locked, grouped, masked, branched, too long, or does not form one
            open path.
        """
        import pcbnew

        if connection is None:
            connection = board.GetConnectivity()
            connection.Build(board)
        found = SeriesRuns._same_layer_tracks(connection, track, maximum, allow_pads)
        if found is None:
            return None
        ends = SeriesRuns._path_ends(board, found, connection, allow_pads)
        if ends is None:
            return None
        chain = tuple(found.values())
        if allow_pads and not SeriesRuns._ends_on_contacts(board, chain, ends):
            return None
        return chain, *(pcbnew.VECTOR2I(*point) for point in ends)

    @staticmethod
    def _same_layer_tracks(connection, track, maximum: int, allow_pads: bool):
        """The tracks of one net and layer that touch from a track.

        Outputs:
            A mapping from uuid to track, or None when one is locked, grouped, masked,
            not a straight track, or touches a pad that is not allowed, or there are
            more than ``maximum``.
        """
        import pcbnew

        layer, net = track.GetLayer(), track.GetNetCode()
        found, pending = {}, [track]
        while pending:
            item = pending.pop()
            uid = item.m_Uuid.AsString()
            if uid in found:
                continue
            if (
                len(found) >= maximum
                or item.Type() != pcbnew.PCB_TRACE_T
                or item.IsLocked()
                or item.GetParentGroup() is not None
                or item.HasSolderMask()
                or (not allow_pads and connection.GetConnectedPads(item))
            ):
                return None
            found[uid] = item
            pending.extend(
                other
                for other in map(typed_copper, connection.GetConnectedTracks(item))
                if other.GetNetCode() == net
                and other.GetLayer() == layer
                and not isinstance(other, pcbnew.PCB_VIA)
                and other.m_Uuid.AsString() not in found
            )
        return found

    @staticmethod
    def _path_ends(board, found: dict, connection, allow_pads: bool):
        """The two end points of the one centerline path that the tracks form.

        Without pads allowed, loose ends that overlap between two vias count as one.

        Outputs:
            The sorted end points in nm, or None when the centerlines branch or do not
            form one open path.
        """
        neighbors = defaultdict(list)
        port_owners = {}
        edges = []
        for uid, item in found.items():
            a, b = item.GetStart(), item.GetEnd()
            first, last = (a.x, a.y), (b.x, b.y)
            if first == last:
                return None
            neighbors[first].append(last)
            neighbors[last].append(first)
            port_owners[first] = port_owners[last] = uid
            edges.append((first, last))
        ends = sorted(point for point, links in neighbors.items() if len(links) == 1)
        if any(len(links) > 2 for links in neighbors.values()):
            return None
        if len(ends) > 2 and not allow_pads:
            aliases = SeriesRuns.endpoint_aliases(
                board, found, {point: port_owners[point] for point in ends}, connection
            )
            if aliases is None:
                return None
            neighbors.clear()
            for first, last in edges:
                first, last = aliases.get(first, first), aliases.get(last, last)
                if first == last or last in neighbors[first]:
                    return None
                neighbors[first].append(last)
                neighbors[last].append(first)
            ends = sorted(
                point for point, links in neighbors.items() if len(links) == 1
            )
        if len(ends) != 2:
            return None
        visited, pending = set(), [ends[0]]
        while pending:
            point = pending.pop()
            if point not in visited:
                visited.add(point)
                pending.extend(neighbors[point])
        if len(visited) != len(neighbors):
            return None
        return ends

    @staticmethod
    def _ends_on_contacts(board, chain: tuple, ends: list) -> bool:
        """Whether a run's two boundary contacts are SMD or through-hole pads or vias of
        its net and layer, at its end points."""
        import pcbnew

        layer, net = chain[0].GetLayer(), chain[0].GetNetCode()
        contacts = tuple(copper_boundary(board, chain).values())
        if len(contacts) != 2 or any(
            not item.IsOnLayer(layer) or item.GetNetCode() != net for item in contacts
        ):
            return False
        for item in contacts:
            if isinstance(item, pcbnew.PAD):
                if item.GetAttribute() not in (
                    pcbnew.PAD_ATTRIB_SMD,
                    pcbnew.PAD_ATTRIB_PTH,
                ):
                    return False
            elif not isinstance(item, pcbnew.PCB_VIA):
                return False
        positions = [(item.GetPosition().x, item.GetPosition().y) for item in contacts]
        return sorted(positions) == ends

    @staticmethod
    def trials(
        board,
        minima: dict[str, int],
        copper: dict[str, int],
        *,
        same_layer: bool = False,
    ):
        """Schedule a whole run once per allowed layer, with fixed boundary contacts.

        Inputs:
            board: The loaded board.
            minima: Mapping from uuid to its required width, in nm.
            copper: Copper thickness by layer name.
            same_layer: Rebuild each run on its own layer between pads or vias.
        Outputs:
            A list of (uuid, required width in nm, layer name). Runs with more findings
            come first, then shorter runs when rebuilt on the same layer or longer runs
            otherwise; each run's layers are listed from the last allowed to the first.
        """
        import pcbnew

        connection = board.GetConnectivity()
        connection.Build(board)
        tracks = {track.m_Uuid.AsString(): track for track in board.GetTracks()}
        seen, trials = set(), []
        for uid in sorted(minima):
            track = tracks[uid]
            if (
                uid in seen
                or track.Type() != pcbnew.PCB_TRACE_T
                or track.IsLocked()
                or track.GetParentGroup()
            ):
                continue
            series = SeriesRuns.anchored(
                board, track, connection=connection, allow_pads=same_layer
            )
            if series is None:
                continue
            chain, start, end = series
            members = {item.m_Uuid.AsString() for item in chain}
            seen.update(members)
            layers = (
                (str(board.GetStandardLayerName(track.GetLayer())),)
                if same_layer
                else SeriesRuns.layers(
                    board, chain, start, end, copper, connection=connection
                )[1:]
            )
            if layers:
                findings = members & minima.keys()
                required = max(minima[item] for item in findings)
                length = sum(item.GetLength() for item in chain)
                trials.append(
                    (
                        -len(findings),
                        length if same_layer else -length,
                        uid,
                        required,
                        layers,
                    )
                )
        return [
            (uid, minimum, layer)
            for _, _, uid, minimum, layers in sorted(trials)
            for layer in reversed(layers)
        ]
