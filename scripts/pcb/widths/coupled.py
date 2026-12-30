"""coupled.py: widen a trace together with the obstructing neighbours that must
move.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from core.project import PROFILE_NAME
from core.project import native_path
from pcb.widths.edit import WidthEdit
from pcb.widths.reroute import WidthReroute


class CoupledWidening:
    """Widens a trace together with the obstructing neighbours that must move."""

    @staticmethod
    def neighbors(
        report: dict, targets: set[str], movable: set[str], *, limit: int = 3
    ) -> dict[str, tuple[str, ...]]:
        """Attribute each trial widening's clearance failures to editable traces.

        Inputs:
            report: Native DRC report of the board with the trial widenings.
            targets: Uuids of the widened tracks.
            movable: Uuids of the tracks that may be rerouted.
            limit: Most neighbours per target.
        Outputs:
            Mapping from each target to its sorted neighbour uuids. A target is left out
            when a failure involves anything but it and one movable neighbour, or when
            it has more than ``limit`` neighbours.
        """
        dependencies = {uid: set() for uid in targets}
        blocked = set()
        for finding in report["violations"]:
            if finding["type"] not in {
                "clearance",
                "shorting_items",
                "hole_clearance",
                "edge_clearance",
                "items_not_allowed",
            }:
                continue
            items = {item["uuid"] for item in finding["items"] if item.get("uuid")}
            for uid in items & targets:
                others = items - {uid}
                if len(others) != 1 or not others <= movable:
                    blocked.add(uid)
                else:
                    dependencies[uid].update(others)
        return {
            uid: tuple(sorted(values))
            for uid, values in dependencies.items()
            if uid not in blocked and len(values) <= limit
        }

    @staticmethod
    def plan(
        project: Path, uid: str, minimum: int, neighbors: dict[str, int], seconds: float
    ) -> bytes | None:
        """Widen a fixed trace and negotiate the obstructing copper together.

        Inputs:
            project: Folder of the KiCad project.
            uid: Uuid of the track to widen.
            minimum: New width, in nm.
            neighbors: Mapping from neighbour uuid to the width it must keep, in nm.
            seconds: Search budget per neighbour, in seconds.
        Outputs:
            The board bytes with the track widened and each neighbour rerouted, trying
            the given order and its reverse; the widened board alone when there are no
            neighbours; None when no order succeeds. Raises RuntimeError when the board
            changed during planning.
        """
        import pcbnew
        from pcb.route_validation import _copy_inputs

        before = native_path(project, ".kicad_pcb")
        original = before.read_bytes()
        widened = WidthEdit.candidate(project, {uid: minimum})
        if not neighbors:
            return widened
        with tempfile.TemporaryDirectory(prefix="autopcb-width-coordinated-") as folder:
            private = Path(folder)
            candidate = private / before.name
            support = [
                before.with_suffix(".kicad_pro"),
                before.with_suffix(".kicad_dru"),
            ]
            if (profile := before.parent / PROFILE_NAME).is_file():
                support.append(profile)
            _copy_inputs(support, before, private)
            sequence = tuple(neighbors)
            orders = (sequence,) if len(sequence) == 1 else (sequence, sequence[::-1])
            for order in orders:
                candidate.write_bytes(widened)
                for neighbor in order:
                    board = pcbnew.LoadBoard(str(candidate))
                    tracked = next(
                        (
                            item
                            for item in board.GetTracks()
                            if item.m_Uuid.AsString() == neighbor
                        ),
                        None,
                    )
                    if tracked is None:
                        # A preceding repair may have replaced the same series run.
                        continue
                    proposal = WidthReroute.plan(
                        private, neighbor, neighbors[neighbor], seconds, relocate=True
                    )
                    if proposal is None:
                        break
                    candidate.write_bytes(proposal)
                else:
                    if before.read_bytes() != original:
                        raise RuntimeError(
                            "Board changed while planning a coordinated width repair"
                        )
                    return candidate.read_bytes()
        return None
