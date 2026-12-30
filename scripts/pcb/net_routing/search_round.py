"""search_round.py: pick the next queued requests of a run and preview them.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING
from pcb.net_routing.isolation import run_native
from pcb.net_routing.native_preview import NativePreview
from pcb.net_routing.preview_judge import PreviewJudge
from pcb.net_routing.recovery import prioritize_recovery_requests
from pcb.net_routing.recovery import search_key
from pcb.net_routing.round_queue import RoundQueue
from pcb.net_routing.round_result import RoundResult
from pcb.net_routing.search_budget import apply_search_budget
from pcb.net_routing.take_back import TakeBackTurns

if TYPE_CHECKING:
    from pcb.net_routing.runner import RunSession


class SearchRound(RoundResult):
    """One pass of the search loop: pick requests, preview them, then accept or
    requeue.

    The round holds the requests and results of this pass; run-wide state such
    as the queue, attempt counts and best open count stays on the session.
    """

    TAKES_BACK = False

    LOOKS_AHEAD = True

    COUNTS = True

    def __init__(self, run: RunSession):
        """Start a round on a session.

        Inputs:
            run: The session that owns the queue and the private snapshot.
        """
        self.run = run

    def execute(self) -> None:
        """Run one round and update the session's state, board and saved run.

        A round whose requests were all tried before ends without counting. The next
        sweep still follows when it was the last one queued.
        """
        run = self.run
        self.started = time.monotonic()
        run.check_sources()
        if not self.select():
            self.next_sweep()
            return
        self.recover()
        self.announce()
        self.preview()
        run.check_sources()
        self.judge()
        if self.accepted:
            self.requeue_accepted()
        else:
            self.retry_failed()
        self.record()

    def select(self) -> bool:
        """Pop the next fair round, drop requests already tried and pair ordinary
        retries.

        Outputs:
            False when every request was tried before; True otherwise.
        """
        run = self.run
        state = run.state
        priorities = run.policy.get("priorities", {})
        requests = RoundQueue.pop_fair(state["queue"], run.target_attempts, priorities)
        apply_search_budget(requests, run.search_limits, run.seconds_per_batch)
        fresh = [
            request for request in requests if search_key(request) not in run.attempted
        ]
        state["skipped_duplicate_batches"] = (
            state.get("skipped_duplicate_batches", 0) + len(requests) - len(fresh)
        )
        requests = fresh
        if not requests:
            TakeBackTurns(state).failed(False)
            return False
        paired = RoundQueue.pair_ordinary(
            state["queue"],
            requests,
            run.target_attempts,
            run.policy.get("priorities", {}),
            run.workers,
        )
        if len(paired) > len(requests):
            other = paired[-1]
            apply_search_budget([other], run.search_limits, run.seconds_per_batch)
            if search_key(other) in run.attempted:
                state["skipped_duplicate_batches"] += 1
            else:
                requests = paired
        self.parallel_ordinary = len(requests) > len(fresh)
        self.targets = RoundQueue.targets(requests)
        self.request_keys = {search_key(request) for request in requests}
        self.requests = requests
        return True

    def recover(self) -> None:
        """Compile a copper-recovery request into repair alternatives.

        A queued stage-four marker is replaced by the repair requests that fit the
        current board; when none fit, the round's result is a blocked recovery.
        """
        run = self.run
        state = run.state
        requests = self.requests
        self.blocked_recovery = None
        self.parallel_repair = False
        self.combined_ordinary = False
        self.alternatives = []
        self.selected_index = None
        if (
            len(requests) == 1
            and requests[0].get("recovery_stage") == 4
            and not requests[0].get("rip_up")
            and not requests[0].get("movable")
        ):
            preference = requests[0].pop("recovery_preference", None)
            requests[0].pop("early_rework", None)
            compiled = run_native(
                NativePreview.reroutes,
                run.snapshot.directory,
                requests[0],
                run.policy,
                run.critical_nets(),
            )
            state["reroute_candidates"] = compiled["candidates"]
            state["reroute_blockers"] = compiled["blockers"]
            if compiled["requests"]:
                candidates = prioritize_recovery_requests(
                    compiled["requests"], preference
                )
                requests, pending = PreviewJudge.repair_alternatives(
                    candidates, run.workers
                )
                self.parallel_repair = len(requests) > 1
                RoundQueue.defer_alternatives(
                    state["queue"],
                    pending,
                    defer_rounds=run.recovery.defer_rounds,
                )
                self.request_keys.update(search_key(request) for request in requests)
            else:
                self.blocked_recovery = {
                    "status": "no_candidate_found",
                    "attempts": [
                        {
                            "status": "copper_recovery_blocked",
                            "reason": "; ".join(compiled["blockers"][:3])
                            or "No eligible copper in the sampled corridor",
                        }
                    ],
                }
        self.requests = requests
        self.names = list(
            dict.fromkeys(
                net["name"] for request in requests for net in request["nets"]
            )
        )

    def announce(self) -> None:
        """Report the nets about to be searched through the progress callback."""
        run = self.run
        state = run.state
        if run.progress:
            run.progress(
                {
                    "event": "search",
                    "run_id": run.run_id,
                    "nets": self.names,
                    "recovery_stage": max(
                        request.get("recovery_stage", 0) for request in self.requests
                    ),
                    "round": state["attempted_rounds"] + 1,
                    "last_round": run.max_rounds
                    and state["attempted_rounds"] - run.rounds + run.max_rounds,
                    "alternative_count": len(self.requests)
                    if self.parallel_repair or self.parallel_ordinary
                    else 0,
                    "preview_opens": state["best_preview_opens"],
                    "saved_opens": state["saved_board_opens"],
                }
            )

    def preview(self) -> None:
        """Search and validate the requests in native worker processes.

        Sets the round's result, and its alternatives when several proposals
        competed.
        """
        run = self.run
        state = run.state
        requests = self.requests
        if self.blocked_recovery:
            self.result = self.blocked_recovery
        elif self.parallel_ordinary:
            decision = run_native(
                NativePreview.preview_ordinary,
                run.snapshot.directory,
                requests,
                run.workers,
                run.critical_nets(),
                state["best_preview_opens"],
                progress=run.progress,
            )
            self.result = decision["result"]
            self.combined_ordinary = decision["combined"]
            self.alternatives = decision["alternatives"]
            self.selected_index = decision["selected_index"]
        elif self.parallel_repair:
            self.alternatives = run_native(
                NativePreview.preview_alternatives,
                run.snapshot.directory,
                requests,
                run.workers,
                run.critical_nets(),
                progress=run.progress,
            )
            selected = PreviewJudge.select_alternative(
                self.alternatives, state["best_preview_opens"]
            )
            self.selected_index = next(
                i for i, item in enumerate(self.alternatives) if item is selected
            )
            self.result = {
                **selected,
                "attempts": [
                    attempt
                    for item in self.alternatives
                    for attempt in item.get("attempts", [])
                ],
            }
        else:
            self.result = run_native(
                NativePreview.preview_round,
                run.snapshot.directory,
                requests,
                run.workers,
                run.critical_nets(),
                progress=run.progress,
            )
