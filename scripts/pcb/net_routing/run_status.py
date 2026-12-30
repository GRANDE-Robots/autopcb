"""run_status.py: read the saved status of a run and how it may continue.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import json
from pathlib import Path
from core.paths import asset_root
from core.paths import config_path
from core.paths import stored_result
from core.project import native_path
from pcb.net_routing.native import Snapshot
from pcb.net_routing.native import sha
from pcb.net_routing.pair_round import PairRound
from pcb.net_routing.run_sources import _source_hashes
from pcb.net_routing.run_store import _exclusive
from pcb.net_routing.run_store import _run_id
from pcb.net_routing.take_back import TakeBackTurns


class PreviewStatus:
    """Describes a run that has stopped searching."""

    @staticmethod
    def stopped(state: dict) -> str:
        """Return the status of a run that is no longer searching.

        Inputs:
            state: Run state with the queue and best_preview_opens.
        Outputs:
            paused when work remains queued, a pair waits for its turn or copper can be
            taken back, preview_zero_opens when the best preview has no open
            connections, otherwise stalled.
        """
        if state["queue"] or PairRound.due(state) or TakeBackTurns(state).due():
            return "paused"
        opens = state.get("best_preview_opens")
        return "preview_zero_opens" if type(opens) is int and opens == 0 else "stalled"


class RunStatus:
    """Reads the saved status of a run."""

    @staticmethod
    def resume_action(checkpoint: dict, inputs: dict, policy: str, tools: dict) -> str:
        """Choose a safe continuation without presenting internal fingerprints."""
        if not isinstance(checkpoint, dict) or not all(
            key in checkpoint for key in ("inputs", "policy", "tools")
        ):
            return "unknown"
        if checkpoint["inputs"] != inputs or checkpoint["policy"] != policy:
            return "restart"
        return "renew" if checkpoint["tools"] != tools else "resume"

    @staticmethod
    def project_resume_action(project: Path, state: dict) -> str:
        """Choose how a saved run may continue given the project's current sources.

        Inputs:
            project: Project folder.
            state: Saved run state.
        Outputs:
            resume, renew, restart or unknown; unknown also when the current sources
            cannot be fingerprinted.
        """
        checkpoint = state.get("checkpoint")
        if not isinstance(checkpoint, dict) or not all(
            key in checkpoint for key in ("inputs", "policy", "tools")
        ):
            return "unknown"
        project = project.resolve()
        assets = asset_root(project)
        try:
            snapshot = Snapshot(native_path(project, ".kicad_pcb"))
            snapshot.fingerprints = {path: sha(path) for path in snapshot.files()}
            return RunStatus.resume_action(
                checkpoint,
                _source_hashes(snapshot, project, assets),
                sha(config_path(project, "autopcb.json")),
                Snapshot.tools(),
            )
        except (OSError, RuntimeError, ValueError):
            return "unknown"

    def __call__(self, project: Path, run_id: str) -> dict:
        """Return a saved run's status without its checkpoint and queue.

        Inputs:
            project: Project folder.
            run_id: Run ID; ValueError when it or the saved state is invalid.
        Outputs:
            The saved state without checkpoint, queue, reference and island counts, plus
            resume_action and a reference summary. A run that says running while no
            process holds its lock is reported as interrupted.
        """
        path = stored_result(project, "autoroute", f"{_run_id(run_id)}.json")
        state = json.loads(path.read_text(encoding="utf-8"))
        if state.get("schema") != 1 or state.get("run_id") != run_id:
            raise ValueError("Invalid AutoPCB run state")
        if state.get("status") == "running":
            lock = path.parent / "active.lock"
            if lock.is_file():
                try:
                    with _exclusive(lock):
                        # The previous writer may have finished since our read.
                        state = json.loads(path.read_text(encoding="utf-8"))
                        if state.get("schema") != 1 or state.get("run_id") != run_id:
                            raise ValueError("Invalid AutoPCB run state")
                        if state.get("status") == "running":
                            state["status"] = "interrupted"
                            state["failure"] = (
                                "No active routing lock; the last saved checkpoint was retained."
                            )
                except RuntimeError as error:
                    if str(error) != "Another AutoPCB run is active":
                        raise
            else:
                state["status"] = "interrupted"
                state["failure"] = (
                    "No active routing lock; the last saved checkpoint was retained."
                )
        if (
            state.get("status") == "stalled"
            and state.get("queue") == []
            and not state.get("failure")
        ):
            # Older runs used "stalled" for every empty queue. Interpret the saved
            # measurement for display without rewriting the historical checkpoint.
            state["status"] = PreviewStatus.stopped(state)
        result = {
            key: value
            for key, value in state.items()
            if key
            not in {"checkpoint", "queue", "reference", "island_counts", "take_back"}
        }
        result["resume_action"] = RunStatus.project_resume_action(project, state)
        reference = state.get("reference", {})
        result["reference"] = {
            "status": reference.get("status"),
            "high_speed_net_count": len(reference.get("high_speed_nets", [])),
            "reservation_count": reference.get("reservation_count", 0),
            "conservative_conflict_count": len(
                reference.get("conservative_conflicts", [])
            ),
            "tracks_with_missing_samples": sum(
                item.get("missing_samples", 0) > 0
                for item in reference.get("sampled_tracks", [])
            ),
            "electrically_verified": reference.get("electrically_verified", False),
        }
        return result


read_status = RunStatus()
