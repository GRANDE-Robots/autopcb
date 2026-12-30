"""take_back_round.py: take drafted copper back around open connections and plan it
again.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import concurrent.futures
import math
import threading
from collections.abc import Callable
from typing import TYPE_CHECKING
from pcb.net_routing.branch_checks import _branch_measurements
from pcb.net_routing.branch_checks import _validated_board
from pcb.net_routing.branch_checks import _verify_cumulative_reference_native
from pcb.net_routing.branch_checks import insert_reference_repairs
from pcb.net_routing.controller import make_work_plan
from pcb.net_routing.coupled_pairs import drawn_pairs
from pcb.net_routing.isolation import run_native
from pcb.net_routing.native import Snapshot
from pcb.net_routing.native import sha
from pcb.net_routing.native_preview import NativePreview
from pcb.net_routing.native_preview import _replan
from pcb.net_routing.prepare import prepare_project
from pcb.net_routing.preview_judge import PreviewJudge
from pcb.net_routing.resources import MIN_NATIVE_BYTES
from pcb.net_routing.resume_check import verify_resume_board
from pcb.net_routing.round_queue import RoundQueue
from pcb.net_routing.search_budget import apply_search_budget
from pcb.net_routing.search_round import SearchRound
from pcb.net_routing.steps import StepNews
from pcb.net_routing.take_back import TakeBackTurns
from pcb.net_routing.take_back import TrimmedDraft
from pcb.net_routing.take_back import take_back

if TYPE_CHECKING:
    from pcb.net_routing.runner import RunSession


class TakeBackTry:
    """Plans the nets around one open connection again without the drafted copper there.

    The plan is made on a branch of the saved board, which passes the checks of a
    resumed run against that board when it ends with fewer open connections than the
    retained preview.
    """

    TRIMS = 5
    PLANS = 2

    def __init__(
        self,
        run: RunSession,
        trimmed: TrimmedDraft,
        take: Callable[[int], tuple[TrimmedDraft, ...]],
    ):
        """Name the copper that goes.

        Inputs:
            run: the session with the retained preview, which stays as it is.
            trimmed: the preview without that copper.
            take: makes some more such trims.
        """
        self.run, self.trimmed, self.take = run, trimmed, take
        self.attempts = []
        # Told where this is the only try: the steps of several would mix.
        self.progress = None

    def announce(self) -> None:
        """Report the nets that lose copper."""
        self.run.stage(
            "Taking new copper back around an open connection to plan it again: "
            + ", ".join(self.trimmed.nets)
        )

    def __call__(self) -> dict:
        """Plan the branch and check it.

        Outputs:
            A preview result, with the branch's ``board`` when that is better. One that
            a plan or a check refuses is given up.
        """
        try:
            with Snapshot(self.run.snapshot.source) as branch:
                opens = self._planned(branch, self._prepared(branch))
                return self._checked(branch, opens)
        except MemoryError:
            raise
        except (RuntimeError, ValueError) as error:
            self.attempts.append({"status": "take_back_failed", "reason": str(error)})
            return {"status": "take_back_failed"}

    def _prepared(self, branch: Snapshot) -> dict:
        """Put the trimmed draft on a branch and check it.

        Its rounds would take an error that the trim adds for one of the saved board,
        and the last check would refuse them all. Such a trim gives way to the next.

        Outputs:
            The native preparation of the branch. Raises RuntimeError when none of
            ``TRIMS`` trims will do.
        """
        # The preview may lack errors of the saved board, and the rules may have changed
        # since that was measured.
        samples = self.run.state["progress_samples"]
        errors = max(samples[at]["other_errors"] for at in (0, -1))
        for trim in range(self.TRIMS):
            if trim:
                taken = self.take(1)
                if not taken:
                    break
                (self.trimmed,) = taken
                if self.progress:
                    self.announce()
            branch.board_path.write_bytes(self.trimmed.board)
            prepared = run_native(prepare_project, branch.directory)
            if prepared["drc"]["errors"] <= errors:
                return prepared
        raise RuntimeError("No copper can be taken back here without an error")

    def _planned(self, branch: Snapshot, prepared: dict) -> int:
        """Route the nets around the open connection with rounds that plan them
        together.

        Inputs:
            branch: the trimmed draft.
            prepared: its native preparation.
        Outputs:
            Its open connections, or infinity when no round helped. The branch holds
            the board of the last round that did.
        """
        run = self.run
        opens, planned = prepared["drc"]["open_connections"], math.inf
        # The others have a turn of their own. Here they would take most of the time.
        rounds = make_work_plan(
            prepared,
            run.policy,
            workers=run.workers,
            together={*self.trimmed.nets, *self.trimmed.beside},
        )["opening"]
        for plan in range(self.PLANS):
            if plan:
                left = _replan(
                    branch,
                    run.policy,
                    run.state["reference"],
                    workers=run.workers,
                    single=False,
                )
                RoundQueue.drop_connected(rounds, left["island_counts"])
            if not rounds:
                break
            requests = rounds.pop(0)
            apply_search_budget(requests, run.search_limits, run.seconds_per_batch)
            result = run_native(
                NativePreview.preview_round,
                branch.directory,
                requests,
                run.workers,
                run.critical_nets(),
                progress=self.progress,
            )
            self.attempts.extend(result.get("attempts", []))
            if result["status"] != "validated_preview" or result["new_style_issues"]:
                continue
            validation = result["validation"]
            if PreviewJudge.is_improvement(
                opens,
                validation["candidate_unconnected"],
                validation.get("reference_comparison", {}),
            ):
                branch.board_path.write_bytes(_validated_board(branch, result))
                opens = planned = validation["candidate_unconnected"]
                rounds.insert(0, requests)
        return planned

    def _checked(self, branch: Snapshot, opens: int) -> dict:
        """Check a branch with fewer open connections as a resumed run is checked.

        Outputs:
            A preview result with the branch's ``board``. Raises RuntimeError when the
            branch adds a finding to those of the saved board or breaks a connection.
        """
        run = self.run
        if opens >= run.state["best_preview_opens"]:
            return {"status": "no improvement in connectivity"}
        comparison = run_native(
            _verify_cumulative_reference_native,
            run.snapshot.board_path,
            branch.board_path,
            run.critical_nets(),
        )
        verified = verify_resume_board(
            branch, run.project, opens, progress=self.progress
        )
        return {
            **_branch_measurements(verified, comparison),
            "status": "validated_preview",
            "board": branch.board_path.read_bytes(),
        }


class SideBySide:
    """Makes some steps at the same time, each with native workers of its own."""

    def __call__(self, steps: list[Callable[[], dict]]) -> list[dict]:
        """The results of the steps, in their order.

        An error of one step, or an interruption, ends the workers of all.
        """
        wait = concurrent.futures.wait
        with concurrent.futures.ThreadPoolExecutor(len(steps)) as pool:
            futures = [pool.submit(step) for step in steps]
            try:
                # The memory watch cannot interrupt a wait without a limit.
                while (state := wait(futures, timeout=0.5)).not_done:
                    for future in state.done:
                        future.result()
                return [future.result() for future in futures]
            except BaseException:
                while wait(futures, timeout=0.5).not_done:
                    run_native.stop_all()
                raise


side_by_side = SideBySide()


class TakeBackRound(SearchRound):
    """A round that takes back drafted copper around open connections and plans it
    again.

    Each worker tries another connection, as far as the memory budget holds the native
    work of each. The retained preview stays unless a try ends with fewer open
    connections.
    """

    TAKES_BACK = True

    def select(self) -> bool:
        """Choose open connections and take back the drafted copper around them.

        Outputs:
            False when there is none that can be taken back; True otherwise.
        """
        run = self.run
        self._taking = threading.Lock()
        self.requests = []
        count = run.workers
        if run.resource_limits:
            budget = run.resource_limits["job_commit_limit_bytes"]
            count = max(1, min(count, budget // MIN_NATIVE_BYTES))
        self.tries = [
            TakeBackTry(run, trimmed, self._take) for trimmed in self._take(count)
        ]
        return bool(self.tries)

    def _take(self, count: int) -> tuple[TrimmedDraft, ...]:
        """Take copper back that no round took back from the retained preview before.

        Inputs:
            count: number of trims of the preview.
        Outputs:
            Fewer trims when no more copper can be taken back.
        """
        run = self.run
        turns = TakeBackTurns(run.state)
        with self._taking:
            taken = run_native(
                take_back,
                run.snapshot.source,
                run.snapshot.board_path,
                run.state["open_items"],
                turns.tries,
                turns.seen,
                tuple(run.state["blocked_nets"]),
                drawn_pairs(run.state),
                count,
            )
            for trimmed in taken:
                turns.tried(trimmed.connection, trimmed.tries, trimmed.digest)
            if not taken:
                turns.exhausted()
        return taken

    def recover(self) -> None:
        """Do nothing: this round has no queued request to compile."""

    def announce(self) -> None:
        """Report the nets of each try."""
        for one in self.tries:
            one.announce()

    def preview(self) -> None:
        """Make the tries and choose the best result."""
        progress, count = self.run.progress, len(self.tries)
        if count == 1:
            self.tries[0].progress = progress
        elif progress:
            progress(StepNews.record("search", total=count))
        results = side_by_side(self.tries)
        ranks = [self._rank(result) for result in results]
        best = ranks.index(min(ranks))
        for index, (worse, _opens) in enumerate(ranks):
            # Another try that helped comes first after the one that is kept.
            if index != best and not worse:
                connection = self.tries[index].trimmed.connection
                TakeBackTurns(self.run.state).tries[connection] -= 1
        nets = [one.trimmed.nets for one in self.tries]
        self.names = sorted(set().union(*nets))
        self.result = {
            **results[best],
            "nets": list(nets[best]),
            "attempts": [attempt for one in self.tries for attempt in one.attempts],
        }

    def _rank(self, result: dict) -> tuple[bool, float]:
        """Orders the results of tries, the best first."""
        validation = result.get("validation", {})
        opens = validation.get("candidate_unconnected", math.inf)
        better = PreviewJudge.is_improvement(
            self.run.state["best_preview_opens"],
            opens,
            validation.get("reference_comparison", {}),
        )
        return not better, opens

    def validated(self) -> None:
        """Accept the branch unless it lost reference copper of the retained preview."""
        run = self.run
        board = self.result.pop("board")
        validation = self.result["validation"]
        opens = validation["candidate_unconnected"]
        if run.protected.differences(board, run.schematic):
            raise RuntimeError("Preview changed a protected design item")
        if PreviewJudge.is_improvement(
            run.state["best_preview_opens"], opens, validation["reference_comparison"]
        ):
            self.accept(board, opens)
        else:
            self.reason = "reference copper degraded"

    def retry_failed(self) -> None:
        """End the turn. This round took no request from the queue."""
        TakeBackTurns(self.run.state).failed(True)

    def requeue_accepted(self) -> None:
        """Start a sweep of the nets that are open now, some of them open again."""
        run = self.run
        state = run.state
        plan = _replan(
            run.snapshot,
            run.policy,
            state["reference"],
            workers=run.workers,
            single=False,
        )
        insert_reference_repairs(plan, self._renewed_repairs())
        run.attempted.clear()
        run.target_attempts.clear()
        state.update(
            queue=plan["rounds"],
            blocked_nets=plan["blocked_nets"],
            island_counts=plan["island_counts"],
            attempted_board_sha256=sha(run.snapshot.board_path),
            sweep_start_opens=state["best_preview_opens"],
            failed_sweeps=0,
        )
