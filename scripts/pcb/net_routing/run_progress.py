"""run_progress.py: record the measurements of a run's retained preview over time.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from dataclasses import asdict
from dataclasses import dataclass
from datetime import datetime
from datetime import timezone


@dataclass(frozen=True)
class ProgressPoint:
    """One native measurement of a run's retained preview.

    Inputs:
        checked_at: ISO 8601 time with an explicit time zone.
        open_connections: Unconnected items reported by DRC.
        other_errors: DRC violations of severity error.
        other_warnings: DRC violations of severity warning.
        schematic_parity: Schematic parity findings.
        pcb_sha256: SHA-256 of the measured board.
        track_length_mm: Total copper track length in mm.
        via_count: Number of vias.
        degree_two_joints: Two-segment joints.
        routing_run_seconds: Recorded routing time in seconds.
    """

    checked_at: str
    open_connections: int
    other_errors: int
    other_warnings: int
    schematic_parity: int
    pcb_sha256: str
    track_length_mm: float
    via_count: int
    degree_two_joints: int
    routing_run_seconds: float


class ProgressSample:
    """Appends measured progress points to a run's state."""

    def __call__(
        self, state: dict, board_hash: str, counts: dict, geometry: dict, elapsed: float
    ) -> None:
        """Record native measurements, not search estimates or presumed improvements."""
        point = ProgressPoint(
            datetime.now(timezone.utc).isoformat(),
            counts["open_connections"],
            counts["errors"],
            counts["warnings"],
            counts.get("parity_findings", 0),
            board_hash,
            geometry["track_length_mm"],
            geometry["via_count"],
            geometry["degree_two_joints"],
            elapsed,
        )
        state.setdefault("progress_samples", []).append(asdict(point))


_progress_sample = ProgressSample()


class ProgressElapsed:
    """Advances the recorded run time of an unchanged validated board."""

    def __call__(self, state: dict, board_hash: str) -> None:
        """Advance runtime for the identical validated board without inventing
        routes."""
        previous = state["progress_samples"][-1]
        if previous["pcb_sha256"] != board_hash:
            raise RuntimeError(
                "Progress measurements do not belong to the retained preview"
            )
        if previous["routing_run_seconds"] == state["elapsed_seconds"]:
            return
        state["progress_samples"].append(
            {
                **previous,
                "checked_at": datetime.now(timezone.utc).isoformat(),
                "routing_run_seconds": state["elapsed_seconds"],
            }
        )


_progress_elapsed = ProgressElapsed()
