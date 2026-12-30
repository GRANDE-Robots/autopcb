"""run_restore.py: take up a saved run again after checking it.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import json
from core.paths import stored_result
from pcb.net_routing.branch_checks import _reference_repairs_native
from pcb.net_routing.branch_checks import insert_reference_repairs
from pcb.net_routing.controller import conflict_policy
from pcb.net_routing.controller import decode_checkpoint
from pcb.net_routing.controller import encode_checkpoint
from pcb.net_routing.coupled_pairs import drawn_pairs
from pcb.net_routing.coupled_pairs import remeasured_pair
from pcb.net_routing.isolation import run_native
from pcb.net_routing.native import sha
from pcb.net_routing.native_preview import _replan
from pcb.net_routing.protection import ProtectedState
from pcb.net_routing.recovery import RecoveryPolicy
from pcb.net_routing.recovery import renew_queue
from pcb.net_routing.recovery import search_key
from pcb.net_routing.resume_check import verify_resume_board
from pcb.net_routing.round_queue import RoundQueue
from pcb.net_routing.run_store import RunState
from pcb.net_routing.run_store import _run_id
from pcb.net_routing.run_store import _save
from pcb.net_routing.take_back import TakeBackTurns
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pcb.net_routing.runner import RunSession


class StalledResume:
    """Reactivates a stalled run."""

    def __call__(self, state: dict, plan: dict) -> bool:
        """Make a stalled run active again with a new plan.

        Inputs:
            state: Run state, changed in place.
            plan: New work plan.
        Outputs:
            False when the plan has no rounds. Otherwise True, after the state is set to
            running with the new queue, blocked nets and island counts, no failed sweeps
            or rounds that took copper back, and one more resume.
        """
        if not plan["rounds"]:
            return False
        state.update(
            status="running",
            queue=plan["rounds"],
            blocked_nets=plan["blocked_nets"],
            island_counts=plan["island_counts"],
            failed_sweeps=0,
            sweep_start_opens=state["best_preview_opens"],
            resume_count=state.get("resume_count", 0) + 1,
        )
        TakeBackTurns(state).renew()
        return True


resume_stalled = StalledResume()


class RunRestore:
    """Takes up a saved run in a session, after checking it.

    The session keeps the run's state, policy and private board; this fills them in.
    """

    def __init__(self, run: RunSession):
        """Name the session that takes up the run.

        Inputs:
            run: The session, with its private snapshot.
        """
        self.run = run

    def __call__(self) -> None:
        """Load a saved run, recheck its candidate and rebuild its queue when needed.

        A run with open nets and an empty queue gets a new plan. When that has no work
        either, the queue stays empty and the run ends as stalled.
        """
        run = self.run
        run.stage(
            "Rechecking the saved preview, protected items and source compatibility"
        )
        previous_id = self._load()
        state = run.state
        mode_changed = self._keep_modes()
        candidate = self._candidate(previous_id)
        if run.protected.differences(candidate, run.schematic):
            raise RuntimeError("Routing candidate changed a protected design item")
        run.snapshot.board_path.write_bytes(candidate)
        state["resource_limits"] = run.resource_limits
        if run.renew or mode_changed:
            verified = self._rebuild_queue(previous_id, mode_changed, candidate)
        else:
            verified = self._recheck()
        run.check_sources()
        state.pop("failure", None)
        state["reference"] = verified["reference_copper"]
        state["open_items"] = verified["drc"]["open_items"]
        state["rules_left_to_kicad"] = verified["rules_left_to_kicad"]
        run.measured = verified
        if run.renew or mode_changed:
            _save(run.state_path, state)
            run.stage(
                "Search batches rebuilt in the current run; saved placement is fixed"
                if mode_changed
                else "Preview renewed; pending recovery stages retained and requests rebuilt with current code"
            )
        self._replan_stalled()

    def _load(self) -> str:
        """Read the saved state into the session and apply its search limits.

        Outputs:
            The saved run's ID. Raises ValueError for an invalid state and
            RuntimeError while a job of an older layout is active for the board.
        """
        run = self.run
        previous_id = _run_id(run.resume or run.renew)
        previous_path = stored_result(run.project, "autoroute", f"{previous_id}.json")
        state = json.loads(previous_path.read_text(encoding="utf-8"))
        run.state = state
        if state.get("schema") != 1 or state.get("run_id") != previous_id:
            raise ValueError("Invalid AutoPCB run state")
        run.limit_search(state.get("search_limits", {}))
        if (
            previous_path.parent != run.output
            and (previous_path.parent / "active.lock").exists()
        ):
            raise RuntimeError("A legacy routing job is active for this board")
        return previous_id

    def _keep_modes(self) -> bool:
        """Keep the single-net search and fixed placement of the run or of this call.

        Outputs:
            True when this call newly asked for one of them.
        """
        run = self.run
        state = run.state
        mode_changed = (
            run.single_net_search and not state.get("single_net_search", False)
        ) or (run.keep_placement and not state.get("keep_placement", False))
        state["single_net_search"] = run.single_net_search or state.get(
            "single_net_search", False
        )
        run.keep_placement = run.keep_placement or state.get("keep_placement", False)
        state["keep_placement"] = run.keep_placement
        if run.keep_placement:
            run.policy = {
                **run.policy,
                "recovery": {
                    **run.policy.get("recovery", {}),
                    "placement_candidates": 0,
                },
            }
            run.recovery = RecoveryPolicy.from_config(run.policy["recovery"])
            run.protected = ProtectedState.capture(run.snapshot.original, run.schematic)
        return mode_changed

    def _candidate(self, previous_id: str) -> bytes:
        """The board of the saved checkpoint, rebased for other layer metadata when a
        previous board is given."""
        run = self.run
        state = run.state
        snapshot = run.snapshot
        if run.previous_board is not None:
            from pcb.net_routing.layer_rebase import rebase_checkpoint

            if sha(run.policy_path) != run.policy_hash:
                raise RuntimeError("Routing policy changed during layer rebase")
            candidate = rebase_checkpoint(
                state["checkpoint"],
                run.inputs,
                snapshot.tool_hashes,
                run.previous_board.read_bytes(),
                snapshot.original,
                run.previous_policy.read_bytes(),
                run.policy_path.read_bytes(),
            )
            state["layer_metadata_rebased_from"] = previous_id
            return candidate
        return decode_checkpoint(
            state["checkpoint"],
            run.inputs,
            snapshot.tool_hashes,
            run.policy_hash,
            allow_tool_changes=bool(run.renew),
        )

    def _recheck(self) -> dict:
        """Verify the retained candidate of a run that goes on with its own queue.

        Pairs that ran out of time are tried again when this call gives more.

        Outputs:
            The native verification of the candidate. A failure is recorded on the run.
        """
        run = self.run
        state = run.state
        for pair in state.get("coupled_pairs", ()):
            limit = pair["retry_above_s"]
            if limit is not None and run.search_seconds > limit:
                pair.update(pending=True, reason=None, retry_above_s=None)
        with RunState.record_failures(run.state_path, state):
            verified = verify_resume_board(
                run.snapshot,
                run.project,
                state["best_preview_opens"],
                progress=run.progress,
            )
        run.policy = conflict_policy(
            run.policy, verified["drc"], state.get("coupled_pairs", ())
        )
        return verified

    def _rebuild_queue(
        self, previous_id: str, mode_changed: bool, candidate: bytes
    ) -> dict:
        """Verify the retained candidate and replace the queue with current requests.

        Inputs:
            previous_id: Run ID of the saved run.
            mode_changed: True when single-net search or fixed placement was newly
                requested, which discards the old queue.
            candidate: The retained candidate board.
        Outputs:
            The native verification of the candidate. The saved run stays intact
            when verification or replanning fails.
        """
        # Keep the old run intact even if verification or replanning
        # fails. No old campaign/request is executed by renewal.
        run = self.run
        state = run.state
        snapshot = run.snapshot
        verified = verify_resume_board(
            snapshot,
            run.project,
            state["best_preview_opens"],
            progress=run.progress,
        )
        pairs = self._renewed_pairs(verified)
        run.policy = conflict_policy(run.policy, verified["drc"], pairs)
        plan = _replan(
            snapshot,
            run.policy,
            verified["reference_copper"],
            workers=run.workers,
            single=state.get("single_net_search", False),
        )
        repairs = run_native(
            _reference_repairs_native,
            snapshot.directory,
            verified["reference_copper"],
            run.policy,
            run.workers,
        )
        insert_reference_repairs(plan, repairs)
        plan["rounds"] = self._renewed_rounds(plan["rounds"], mode_changed)
        state.update(
            run_id=run.run_id,
            renewed_from=previous_id,
            status="running",
            queue=plan["opening"] + plan["rounds"],
            blocked_nets=plan["blocked_nets"],
            coupled_pairs=pairs,
            island_counts=plan["island_counts"],
            failed_sweeps=0,
            sweep_start_opens=state["best_preview_opens"],
            reference=verified["reference_copper"],
            reference_repair_blockers=repairs["blockers"],
            take_back=TakeBackTurns.begin(
                state.get("single_net_search", False), run.recovery
            ),
        )
        if run.run_id == previous_id:
            state.pop("renewed_from", None)
        state.pop("attempted_searches", None)
        # Code changes make exact search failures worth retrying, but
        # they do not change how often each target has been served
        # on this same preview. The board comparison below resets
        # fairness if the candidate actually changed.
        state["checkpoint"] = encode_checkpoint(
            candidate, run.inputs, snapshot.tool_hashes, run.policy_hash
        )
        return verified

    def _renewed_pairs(self, verified: dict) -> list[dict]:
        """The pairs of a renewed run.

        A drawn pair stays as it is, and the board lists it only while a pad is open.

        Inputs:
            verified: Native verification of the candidate.
        """
        state = self.run.state
        drawn = drawn_pairs(state)
        listed = {frozenset(pair["nets"]): pair for pair in verified["coupled_pairs"]}
        return [
            *(
                {
                    **remeasured_pair(pair, listed.get(frozenset(pair["nets"]), {})),
                    "pending": frozenset(pair["nets"]) in listed,
                    "retry_above_s": None,
                }
                for pair in state.get("coupled_pairs", ())
                if pair["legs"]
            ),
            *(p for p in verified["coupled_pairs"] if drawn.isdisjoint(p["nets"])),
        ]

    def _renewed_rounds(self, fresh: list, mode_changed: bool) -> list:
        """The rounds of a renewed queue: rebuilt retries first, then what was pending.

        Inputs:
            fresh: Rounds of the new work plan.
            mode_changed: True when the old queue is discarded.
        Outputs:
            The rounds. The targets of retried rounds lose their attempt counts.
        """
        run = self.run
        state = run.state
        retries = (
            []
            if mode_changed
            else RoundQueue.rejected_retries(
                fresh, state.get("last_result"), run.recovery
            )
        )
        pending = (
            fresh
            if mode_changed
            else renew_queue(fresh, state.get("queue", []), run.recovery)
        )
        pending_keys = {search_key(request) for group in pending for request in group}
        retries = [
            group for group in retries if search_key(group[0]) not in pending_keys
        ]
        for group in retries:
            for name in RoundQueue.targets(group):
                state.get("target_attempts", {}).pop(name, None)
        return retries + pending

    def _replan_stalled(self) -> None:
        """Give a run with open nets and an empty queue a new plan."""
        run = self.run
        state = run.state
        if not state["queue"] and state["best_preview_opens"]:
            plan = _replan(
                run.snapshot,
                run.policy,
                state["reference"],
                workers=run.workers,
                single=True,
                offset=state.get("resume_count", 0) + 1,
            )
            if resume_stalled(state, plan):
                _save(run.state_path, state)
