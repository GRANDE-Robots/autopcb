"""shift.py: widen straight traces by moving them sideways.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from core.kicad_campaign import CampaignPlanner
from core.pcb_io import copper_boundary
from core.project import native_path


class ShiftedWidening:
    """Widens straight traces by moving them sideways while keeping their contacts."""

    @staticmethod
    def _covers_old_trace(old_width: int, new_width: int, dx: int, dy: int) -> bool:
        """A translated capsule contains the old one if its extra radius covers the offset.

        Inputs:
            old_width, new_width: Track widths, in nm.
            dx, dy: The sideways offset, in nm.
        Outputs:
            True when the wider track moved by the offset still covers the old track's
            copper.
        """
        added_width = new_width - old_width
        return added_width > 0 and 4 * (dx * dx + dy * dy) <= added_width * added_width

    @staticmethod
    def sites(
        project: Path, minima: dict[str, int]
    ) -> list[tuple[str, int, tuple[int, int]]]:
        """Screen small perpendicular shifts, preferring those that keep all existing copper.

        Only horizontal, vertical or 45-degree tracks of at least 0.1 mm that are
        unlocked, ungrouped and unmasked, touch a pad or other copper and touch no via
        are screened. A shift is kept when the shifted copper clears the native
        obstacles and either the track touches a pad or the wider track still covers the
        old copper. Shifts go in steps of 0.025 mm up to 0.65 mm on either side, and the
        search for a track stops once twelve are found.

        Inputs:
            project: Folder of the KiCad project.
            minima: Mapping from uuid to its required width, in nm.
        Outputs:
            A list of (uuid, width in nm, (dx, dy) in nm). Every track's first shift
            comes before any second choice, and shifts that keep all existing copper
            come first within a rank.
        """
        import pcbnew
        from pcb.board_copper import Trace
        from pcb.copper_clearance import native_clearance_checker
        from pcb.net_routing.rules import RoutingRules

        path = native_path(project, ".kicad_pcb")
        board = pcbnew.LoadBoard(str(path))
        connectivity = board.GetConnectivity()
        connectivity.Build(board)
        tracks = {item.m_Uuid.AsString(): item for item in board.GetTracks()}
        rules = RoutingRules.from_board(board, path.with_suffix(".kicad_dru"))
        profiles = {}
        clear = native_clearance_checker(
            board, profile_for=lambda item: profiles[item.net]
        )
        trials = []
        for uid, minimum in sorted(
            minima.items(), key=lambda entry: (entry[1], entry[0])
        ):
            track = tracks[uid]
            if (
                track.Type() != pcbnew.PCB_TRACE_T
                or track.IsLocked()
                or track.GetParentGroup() is not None
                or track.HasSolderMask()
                or track.GetLength() < 100000
            ):
                continue
            has_pad = bool(connectivity.GetConnectedPads(track))
            neighbors = tuple(connectivity.GetConnectedTracks(track))
            if (not has_pad and not neighbors) or any(
                item.Type() == pcbnew.PCB_VIA_T for item in neighbors
            ):
                continue
            a, b = track.GetStart(), track.GetEnd()
            dx, dy = b.x - a.x, b.y - a.y
            if (dx and dy and abs(dx) != abs(dy)) or not (dx or dy):
                continue
            nx, ny = (dy < 0) - (dy > 0), (dx > 0) - (dx < 0)
            net, layer = (
                str(track.GetNetname()),
                str(board.GetStandardLayerName(track.GetLayer())),
            )
            profiles[net] = rules.profile(net, minimum, 0, width_floor=minimum)
            count = 0
            for step in range(25000, 650001, 25000):
                for distance in (step, -step):
                    x, y = nx * distance, ny * distance
                    first, last = (a.x + x, a.y + y), (b.x + x, b.y + y)
                    preserves_copper = ShiftedWidening._covers_old_trace(
                        track.GetWidth(), minimum, x, y
                    )
                    if (has_pad or preserves_copper) and clear(
                        (Trace(net, layer, minimum, first, last),)
                    ):
                        trials.append(
                            (count, not preserves_copper, minimum, uid, (x, y))
                        )
                        count += 1
                if count >= 12:
                    break
        return [(uid, minimum, offset) for _, _, minimum, uid, offset in sorted(trials)]

    @staticmethod
    def plan(
        project: Path, uid: str, minimum: int, offset: tuple[int, int]
    ) -> bytes | None:
        """Build one widened translation if all native boundary contacts are retained.

        Inputs:
            project: Folder of the KiCad project.
            uid: Uuid of the track.
            minimum: New width, in nm.
            offset: Sideways (dx, dy), in nm, at most 0.65 mm and perpendicular to the
                track.
        Outputs:
            The candidate board bytes, or None when the track is not eligible, the
            offset is not allowed, a via is a contact, the old copper is not covered, or
            the boundary contacts change. Raises RuntimeError when the board changed
            during planning.
        """
        import pcbnew

        planner = CampaignPlanner(project)
        path = planner.document_path("pcb")
        original = path.read_bytes()
        board = pcbnew.LoadBoard(str(path))
        track = next(
            (item for item in board.GetTracks() if item.m_Uuid.AsString() == uid), None
        )
        if (
            track is None
            or track.Type() != pcbnew.PCB_TRACE_T
            or track.IsLocked()
            or track.GetParentGroup() is not None
            or track.HasSolderMask()
            or track.GetWidth() >= minimum
        ):
            return None
        a, b = track.GetStart(), track.GetEnd()
        x, y = offset
        if (
            not (x or y)
            or max(abs(x), abs(y)) > 650000
            or (b.x - a.x) * x + (b.y - a.y) * y
        ):
            return None
        contacts = copper_boundary(board, (track,))
        if not contacts or any(
            isinstance(item, pcbnew.PCB_VIA) for item in contacts.values()
        ):
            return None
        if not any(
            isinstance(item, pcbnew.PAD) for item in contacts.values()
        ) and not ShiftedWidening._covers_old_trace(track.GetWidth(), minimum, x, y):
            return None
        target = {"kind": "segment", "uuid": uid}
        expressions = {
            "start": f"(start {(a.x + x) / 1e6:.6f} {(a.y + y) / 1e6:.6f})",
            "end": f"(end {(b.x + x) / 1e6:.6f} {(b.y + y) / 1e6:.6f})",
            "width": f"(width {minimum / 1e6:.6f})",
        }
        candidate = planner.plan(
            "pcb",
            [
                {
                    "op": "replace",
                    "target": target,
                    "path": [field],
                    "expression": value,
                }
                for field, value in expressions.items()
            ],
        ).after
        with tempfile.TemporaryDirectory(prefix="autopcb-shift-contacts-") as folder:
            candidate_path = Path(folder) / path.name
            candidate_path.write_bytes(candidate)
            trial = pcbnew.LoadBoard(str(candidate_path))
            shifted = next(
                item for item in trial.GetTracks() if item.m_Uuid.AsString() == uid
            )
            if set(copper_boundary(trial, (shifted,))) != set(contacts):
                return None
        if path.read_bytes() != original:
            raise RuntimeError("Width repair source changed during translation")
        return candidate
