"""resume_check.py: check a retained candidate against the saved board with the
current native rules before it is used again.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from pathlib import Path
from core.project import native_path
from pcb.net_routing.controller import new_style_issues
from pcb.net_routing.isolation import run_native
from pcb.net_routing.native import Snapshot
from pcb.net_routing.native import sha
from pcb.net_routing.native_preview import NativePreview
from pcb.net_routing.prepare import prepare_project
from pcb.net_routing.report_check import verify_resume_reports
from pcb.net_routing.style import audit_style
from pcb.net_routing.style import normalize_segment_identities
from pcb.route_validation import _broken_existing_connections
from pcb.route_validation import _net_identities
from pcb.route_validation import _segment_identities


class SameSnapshotInputs:
    """Compares a snapshot with the source it was captured from."""

    def __call__(self, snapshot: Snapshot, original: bytes) -> bool:
        """Prove the copied board and all dependencies match the captured source."""
        try:
            if snapshot.board_path.read_bytes() != original:
                return False
            for source, expected in snapshot.copies.items():
                target = (
                    snapshot.board_path
                    if source == snapshot.source
                    else snapshot.directory / snapshot.input_name(source)
                )
                if not target.is_file() or sha(target) != expected:
                    return False
            return True
        except (OSError, ValueError, AttributeError):
            return False


_same_snapshot_inputs = SameSnapshotInputs()


class ResumeBoardCheck:
    """Rechecks a retained candidate against the saved board with current native
    rules."""

    def __call__(
        self, snapshot: Snapshot, project: Path, expected_opens: int, *, progress=None
    ) -> dict:
        """Recheck a private candidate against the saved board, not stored scores."""
        if progress:
            progress(
                {
                    "event": "stage",
                    "message": "Checking the saved board with current native rules",
                }
            )
        baseline = run_native(prepare_project, project)
        if progress:
            progress(
                {
                    "event": "stage",
                    "message": "Checking the retained preview with current native rules",
                }
            )
        candidate = run_native(prepare_project, snapshot.directory)
        identical = _same_snapshot_inputs(snapshot, snapshot.original)
        stable = None
        if not identical:
            from pcb.route_validation import stable_connection_items

            stable = stable_connection_items(
                snapshot.original, snapshot.board_path.read_bytes()
            )
        verify_resume_reports(
            baseline["drc"],
            candidate["drc"],
            expected_opens=expected_opens,
            identical_inputs=identical,
            stable_connection_items=stable,
        )
        run_native(_verify_resume_connectivity, snapshot.directory, snapshot.original)
        snapshot.check()
        return candidate


verify_resume_board = ResumeBoardCheck()


class ResumeConnectivityCheck:
    """Checks, in a worker process, that a resumed candidate kept the original
    connections."""

    def __call__(self, directory: Path, original_bytes: bytes) -> None:
        """Check that a resumed candidate kept the original nets, connections and
        routing style.

        Inputs:
            directory: Snapshot folder that holds the candidate.
            original_bytes: The saved board.
        Outputs:
            None. RuntimeError when a net assignment changed, an existing connection
            broke or a routing-style issue appeared.
        """
        original_path = directory / "resume-original.kicad_pcb"
        original_path.write_bytes(original_bytes)
        original, routed = (
            NativePreview.board(original_path),
            NativePreview.board(native_path(directory, ".kicad_pcb")),
        )
        from pcb.net_routing.via_guard import verify_no_new_via_pad_overlaps

        verify_no_new_via_pad_overlaps(original, routed)
        original.GetConnectivity().Build(original)
        routed.GetConnectivity().Build(routed)
        previous = _net_identities(original)
        current = _net_identities(routed)
        removed = {item.m_Uuid.AsString() for item in original.GetTracks()} - {
            item.m_Uuid.AsString() for item in routed.GetTracks()
        }
        if any(
            current.get(identifier) != net
            for identifier, net in previous.items()
            if identifier not in removed
        ):
            raise RuntimeError("Resumed candidate changed an existing copper net")
        broken = _broken_existing_connections(original, routed, removed)
        if broken:
            nets = ", ".join(sorted({item["net"] for item in broken}))
            raise RuntimeError(
                "Resumed candidate broke an existing copper connection: " + nets
            )
        old_style = normalize_segment_identities(
            audit_style(original), _segment_identities(original_bytes)
        )
        new_style = normalize_segment_identities(
            audit_style(routed),
            _segment_identities((native_path(directory, ".kicad_pcb")).read_bytes()),
        )
        if new_style_issues(old_style, new_style):
            raise RuntimeError("Resumed candidate introduced routing style issues")


_verify_resume_connectivity = ResumeConnectivityCheck()
