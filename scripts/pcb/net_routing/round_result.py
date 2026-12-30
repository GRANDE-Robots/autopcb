"""round_result.py: keep or requeue what a search round's preview brought.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import time
from core.compat import strict_zip
from pcb.net_routing.attempt_summary import summarize_attempts
from pcb.net_routing.branch_checks import _reference_repairs_native
from pcb.net_routing.branch_checks import _validated_board
from pcb.net_routing.branch_checks import insert_reference_repairs
from pcb.net_routing.controller import encode_checkpoint
from pcb.net_routing.isolation import run_native
from pcb.net_routing.lookahead import _neutral_lookahead
from pcb.net_routing.native import sha
from pcb.net_routing.native_preview import _replan
from pcb.net_routing.preview_judge import PreviewJudge
from pcb.net_routing.round_queue import RoundQueue
from pcb.net_routing.run_progress import _progress_elapsed
from pcb.net_routing.run_progress import _progress_sample
from pcb.net_routing.run_store import _save
from pcb.net_routing.take_back import TakeBackTurns


class RoundResult:
    """What a search round does with its preview: judge it, accept an
    improvement or requeue the work, and save the run.
    """

    def judge(self) -> None:
        """Decide whether the round's preview improves the retained board.

        Sets accepted, the reason it was not accepted and the batches a combined
        preview left unfinished.
        """
        self.accepted = False
        self.unfinished_combined = []
        self.reason = self.result["status"]
        if self.result["status"] == "validated_preview":
            self.validated()

    def validated(self) -> None:
        """Check a validated preview against the board and accept an improvement.

        An equal-open preview may be tried further by a temporary lookahead.
        Raises RuntimeError when the preview no longer matches the board or changes a
        protected design item.
        """
        run = self.run
        state = run.state
        requests = self.requests
        if (
            self.combined_ordinary
            or not (self.parallel_repair or self.parallel_ordinary)
        ) and len(requests) > 1:
            self.unfinished_combined = RoundQueue.unfinished_combined(
                requests, self.result
            )
        candidate_bytes = _validated_board(run.snapshot, self.result)
        style = self.result["new_style_issues"]
        opens = self.result["validation"]["candidate_unconnected"]
        if run.protected.differences(candidate_bytes, run.schematic):
            raise RuntimeError("Preview changed a protected design item")
        if style:
            self.reason = "new routing style issues: " + ", ".join(style)
        elif not PreviewJudge.is_improvement(
            state["best_preview_opens"],
            opens,
            self.result["validation"].get("reference_comparison", {}),
        ):
            self.reason = "no improvement in connectivity or sampled reference coverage"
            if self.LOOKS_AHEAD and PreviewJudge.neutral_eligible(
                self.result, state["best_preview_opens"]
            ):
                followup = _neutral_lookahead(
                    run.snapshot,
                    candidate_bytes,
                    self.result,
                    run.policy,
                    best_opens=state["best_preview_opens"],
                    preferred_nets=self.targets,
                    workers=run.workers,
                    seconds_per_batch=run.seconds_per_batch,
                    progress=run.progress,
                )
                run.check_sources()
                if followup is not None:
                    candidate_bytes = followup.pop("board")
                    if run.protected.differences(candidate_bytes, run.schematic):
                        raise RuntimeError("Lookahead changed a protected design item")
                    self.result = {**self.result, **followup}
                    opens = self.result["validation"]["candidate_unconnected"]
        if not style and PreviewJudge.is_improvement(
            state["best_preview_opens"],
            opens,
            self.result["validation"].get("reference_comparison", {}),
        ):
            self.accept(candidate_bytes, opens)

    def accept(self, candidate_bytes: bytes, opens: int) -> None:
        """Make an improved candidate the retained board and record its progress sample.

        Inputs:
            candidate_bytes: The improved board.
            opens: Open connections of that board.
        """
        run = self.run
        state = run.state
        run.snapshot.board_path.write_bytes(candidate_bytes)
        state["best_preview_opens"] = opens
        state["accepted_preview_batches"] += 1
        state["reference"] = self.result["candidate_reference"]
        validation = self.result["validation"]
        state["open_items"] = validation["candidate_open_items"]
        _progress_sample(
            state,
            sha(run.snapshot.board_path),
            {
                "open_connections": opens,
                "errors": validation["candidate_errors"],
                "warnings": validation["candidate_warnings"],
                "parity_findings": validation["candidate_schematic_parity"],
            },
            self.result["candidate_geometry"],
            state["elapsed_seconds"] + time.monotonic() - run.start,
        )
        self.accepted = True
        TakeBackTurns(state).helped(self.TAKES_BACK)

    def retry_failed(self) -> None:
        """Split the failed requests back into the queue and count the attempt.

        A plan of the whole board does not end the turn of the ordinary rounds.
        """
        run = self.run
        state = run.state
        if self.parallel_ordinary and not self.combined_ordinary:
            for request, alternative in strict_zip(self.requests, self.alternatives):
                RoundQueue.split_failed(
                    state["queue"],
                    [request],
                    state.get("island_counts", {}),
                    alternative,
                    run.recovery,
                )
        else:
            RoundQueue.split_failed(
                state["queue"],
                self.requests,
                state.get("island_counts", {}),
                self.result,
                run.recovery,
            )
        run.attempted.update(self.request_keys)
        for name in self.targets:
            run.target_attempts[name] = run.target_attempts.get(name, 0) + 1
        if not any(request.get("joint") for request in self.requests):
            TakeBackTurns(state).failed(False)

    def _renewed_repairs(self) -> dict:
        """Take the reference-copper repairs out of the queue and compile them again.

        They name copper of the board before the accepted round.

        Outputs:
            Their ``rounds`` and ``island_counts``, both empty when none was queued.
        """
        run = self.run
        queue = run.state["queue"]
        others = [
            batch
            for batch in queue
            if not any(
                request.get("rip_up") and request.get("recovery_stage") != 4
                for request in batch
            )
        ]
        if len(others) == len(queue):
            return {"rounds": [], "island_counts": {}}
        queue[:] = others
        return run_native(
            _reference_repairs_native,
            run.snapshot.directory,
            run.state["reference"],
            run.policy,
            run.workers,
        )

    def requeue_accepted(self) -> None:
        """After an accepted preview, requeue unused work and drop work for connected
        nets.

        A plan for the whole board that helped is made again with the nets still open:
        beside the copper that is there now, more of them may fit.
        """
        run = self.run
        state = run.state
        # Previous failures refer to different copper now; they
        # may be worth retrying after a validated improvement.
        # Preserve the fairness counters: they control order,
        # not whether those searches may be tried again.
        run.attempted.clear()
        if any(request.get("joint") for request in self.requests):
            state["queue"].insert(0, self.requests)
        if self.parallel_ordinary and not self.combined_ordinary:
            for index, request in enumerate(self.requests):
                if index != self.selected_index:
                    target = request["nets"][0]["name"]
                    state["queue"].insert(
                        RoundQueue.deferred_position(
                            state["queue"],
                            target,
                            run.recovery.defer_rounds,
                        ),
                        [request],
                    )
        for request in self.unfinished_combined:
            target = request["nets"][0]["name"]
            state["queue"].insert(
                RoundQueue.deferred_position(
                    state["queue"], target, run.recovery.defer_rounds
                ),
                [request],
            )
        repairs = self._renewed_repairs()
        RoundQueue.invalidate_compiled(state["queue"])
        plan = _replan(
            run.snapshot,
            run.policy,
            state["reference"],
            workers=run.workers,
            single=state.get("single_net_search", False),
        )
        RoundQueue.drop_connected(state["queue"], plan["island_counts"])
        plan["rounds"] = state["queue"]
        insert_reference_repairs(plan, repairs)
        state["blocked_nets"] = plan["blocked_nets"]
        state["island_counts"] = plan["island_counts"]
        state["attempted_board_sha256"] = sha(run.snapshot.board_path)

    def next_sweep(self) -> None:
        """Plan the open nets again once the queue is empty.

        A sweep that connected nothing is followed by at most two others, which search
        one net at a time and start with the next choice of each net's copper islands.
        """
        run = self.run
        state = run.state
        if state["queue"]:
            return
        if state["best_preview_opens"] < state["sweep_start_opens"]:
            state["failed_sweeps"] = 0
        else:
            state["failed_sweeps"] += 1
        if state["failed_sweeps"] < 3:
            plan = _replan(
                run.snapshot,
                run.policy,
                state["reference"],
                workers=run.workers,
                single=state.get("single_net_search", False)
                or state["failed_sweeps"] > 0,
                offset=state["failed_sweeps"],
            )
            state["queue"] = plan["rounds"]
            state["blocked_nets"] = plan["blocked_nets"]
            state["island_counts"] = plan["island_counts"]
            state["sweep_start_opens"] = state["best_preview_opens"]
            run.target_attempts.clear()
            TakeBackTurns(state).renew()

    def record(self) -> None:
        """Save the round: counters, last result, sweep replanning, checkpoint and
        progress."""
        run = self.run
        state = run.state
        state["attempted_searches"] = sorted(run.attempted)
        state["attempted_rounds"] += self.COUNTS
        run.rounds += self.COUNTS
        state["last_result"] = {
            "nets": self.result.get("nets", self.names)
            if self.accepted
            else self.names,
            "outcome": "accepted_preview" if self.accepted else self.reason,
            "attempts": summarize_attempts(self.result),
        }
        self.next_sweep()
        state["checkpoint"] = encode_checkpoint(
            run.snapshot.board_path.read_bytes(),
            run.inputs,
            run.snapshot.tool_hashes,
            run.policy_hash,
        )
        state["elapsed_seconds"] += round(time.monotonic() - run.start, 3)
        run.start = time.monotonic()
        state["status"] = "running"
        _save(run.state_path, state)
        if self.accepted or time.monotonic() - run.last_progress_update >= 60:
            _progress_elapsed(state, sha(run.snapshot.board_path))
            run.last_progress_update = time.monotonic()
        if run.progress:
            run.progress(
                {
                    "event": "round",
                    "run_id": run.run_id,
                    "result": state["last_result"],
                    "remaining_rounds": len(state["queue"]),
                    "round_seconds": time.monotonic() - self.started,
                    "preview_opens": state["best_preview_opens"],
                    "saved_opens": state["saved_board_opens"],
                }
            )
