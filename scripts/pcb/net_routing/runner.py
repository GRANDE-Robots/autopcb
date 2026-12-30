"""runner.py: execute resumable board-wide searches on a private native-board snapshot.

The runner keeps its result in a private preview and leaves the saved board unchanged.
`autopcb apply` saves a preview to the board, and `autopcb verify` checks the board.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import time
import uuid
from copy import deepcopy
from pathlib import Path
from core.paths import asset_root
from core.paths import config_path
from core.paths import results_path
from core.project import native_path
from pcb.move_scope import MoveScope
from pcb.move_scope import moved_parts
from pcb.net_routing.branch_checks import _reference_repairs_native
from pcb.net_routing.branch_checks import insert_reference_repairs
from pcb.net_routing.class_dimensions import board_policy
from pcb.net_routing.controller import conflict_policy
from pcb.net_routing.controller import encode_checkpoint
from pcb.net_routing.controller import make_work_plan
from pcb.net_routing.coupled_pairs import drawn_pairs
from pcb.net_routing.isolation import run_native
from pcb.net_routing.model import Limits
from pcb.net_routing.native import Snapshot
from pcb.net_routing.native import sha
from pcb.net_routing.pair_round import PairRound
from pcb.net_routing.prepare import prepare_project
from pcb.net_routing.protection import ProtectedState
from pcb.net_routing.recovery import RecoveryPolicy
from pcb.net_routing.run_progress import _progress_elapsed
from pcb.net_routing.run_progress import _progress_sample
from pcb.net_routing.run_restore import RunRestore
from pcb.net_routing.run_sources import _check_sources
from pcb.net_routing.run_sources import _source_hashes
from pcb.net_routing.run_status import PreviewStatus
from pcb.net_routing.run_status import read_status
from pcb.net_routing.run_store import RunState
from pcb.net_routing.run_store import _exclusive
from pcb.net_routing.run_store import _run_id
from pcb.net_routing.run_store import _save
from pcb.net_routing.search_budget import apply_search_budget
from pcb.net_routing.search_round import SearchRound
from pcb.net_routing.take_back import TakeBackTurns
from pcb.net_routing.take_back_round import TakeBackRound
from pcb.open_editor import OpenEditor
from pcb.pair_tracks import pair_tracks
from pcb.policy_reader import read_config


class RunProject:
    """Starts, resumes or renews one bounded board-wide search run."""

    def __call__(
        self,
        project: Path,
        *,
        resume: str | None = None,
        renew: str | None = None,
        max_rounds: int | None = None,
        workers: int = 2,
        seconds_per_batch: float | None = None,
        progress=None,
        resource_limits: dict | None = None,
        previous_board: Path | None = None,
        previous_policy: Path | None = None,
        single_net_search: bool = False,
        keep_placement: bool = False,
        search_cells: int | None = None,
        search_expansions: int | None = None,
        search_step_mm: float | None = None,
        search_heuristic_weight: float | None = None,
    ) -> dict:
        """Search with bounded sweeps; retain only improved, validated private
        candidates.

        Inputs:
            project: Project folder; its saved PCB is never written.
            resume: Run ID of a saved run to continue, or None.
            renew: Run ID of a saved run to revalidate with current code, or None.
            max_rounds: Most search rounds to run in this call, or None for all.
            workers: One or two parallel searches.
            seconds_per_batch: Search time limit for each batch, in seconds.
            progress: Callback that receives event dicts.
            resource_limits: Memory budget recorded in the run state.
            previous_board, previous_policy: Board and policy of a run made with
                other layer metadata; rebases that run's checkpoint when renewing.
            single_net_search: Search one net per batch.
            keep_placement: Forbid placement changes.
            search_cells, search_expansions, search_step_mm,
                search_heuristic_weight: Runtime search limits, or None.
        Outputs:
            The saved run's status. Raises ValueError for contradictory or
            out-of-range options.
        """
        if resume and renew:
            raise ValueError("Choose either --resume or --renew")
        if not isinstance(single_net_search, bool):
            raise ValueError("single_net_search must be true or false")
        if not isinstance(keep_placement, bool):
            raise ValueError("keep_placement must be true or false")
        if (previous_board is not None or previous_policy is not None) and (
            not renew or previous_board is None or previous_policy is None
        ):
            raise ValueError(
                "Layer rebase requires --renew and both previous board and previous policy"
            )
        if workers not in {1, 2} or (
            max_rounds is not None and (isinstance(max_rounds, bool) or max_rounds < 0)
        ):
            raise ValueError("Use one or two workers and a nonnegative round limit")
        if seconds_per_batch is not None and (
            isinstance(seconds_per_batch, bool) or seconds_per_batch <= 0
        ):
            raise ValueError("Seconds per batch must be positive")
        requested_search = {
            key: value
            for key, value in (
                ("max_cells", search_cells),
                ("max_expansions", search_expansions),
                ("step_mm", search_step_mm),
                ("heuristic_weight", search_heuristic_weight),
            )
            if value is not None
        }
        apply_search_budget([], requested_search)
        return RunSession(
            project,
            resume=resume,
            renew=renew,
            max_rounds=max_rounds,
            workers=workers,
            seconds_per_batch=seconds_per_batch,
            progress=progress,
            resource_limits=resource_limits,
            previous_board=previous_board,
            previous_policy=previous_policy,
            single_net_search=single_net_search,
            keep_placement=keep_placement,
            requested_search=requested_search,
        ).execute()


run_project = RunProject()


class RunSession:
    """One run over a private snapshot: its options, its state and its phases.

    The session holds the results-folder lock while it runs. Its phases are
    restoring a saved run or starting a new one, preparing the search, running
    search rounds and recording the final status.
    """

    INCLUDE_NETS_IGNORED = (
        "include_nets in the routing policy is ignored "
        "(use exclude_nets to leave nets out)"
    )

    def __init__(
        self,
        project: Path,
        *,
        resume: str | None,
        renew: str | None,
        max_rounds: int | None,
        workers: int,
        seconds_per_batch: float | None,
        progress,
        resource_limits: dict | None,
        previous_board: Path | None,
        previous_policy: Path | None,
        single_net_search: bool,
        keep_placement: bool,
        requested_search: dict,
    ):
        """Resolve the project, read its routing policy and name the run.

        Inputs:
            project: Project folder.
            The other arguments are the checked options of run_project, and
            requested_search holds the runtime search limits asked for on this call.
        Outputs:
            None. Creates the autoroute results folder when it is missing.
        """
        self.resume = resume
        self.renew = renew
        self.max_rounds = max_rounds
        self.workers = workers
        self.seconds_per_batch = seconds_per_batch
        self.progress = progress
        self.resource_limits = resource_limits
        self.previous_board = previous_board
        self.previous_policy = previous_policy
        self.single_net_search = single_net_search
        self.keep_placement = keep_placement
        self.requested_search = requested_search
        self.project = project.resolve()
        self.assets = asset_root(self.project)
        self.policy_path = config_path(self.project, "autopcb.json")
        self.policy, self.policy_hash = read_config(self.policy_path)
        if keep_placement:
            self.policy = {
                **self.policy,
                "recovery": {
                    **self.policy.get("recovery", {}),
                    "placement_candidates": 0,
                },
            }
        self.recovery = RecoveryPolicy.from_config(self.policy.get("recovery"))
        self.output = results_path(self.project, "autoroute")
        self.output.mkdir(parents=True, exist_ok=True)
        self.run_id = _run_id(resume) if resume else uuid.uuid4().hex
        self.state_path = self.output / f"{self.run_id}.json"

    def stage(self, message: str) -> None:
        """Report a stage message through the progress callback, if any."""
        if self.progress:
            self.progress({"event": "stage", "message": message})

    def check_sources(self) -> None:
        """Raise RuntimeError when the snapshot, inputs or policy changed."""
        _check_sources(
            self.snapshot,
            self.project,
            self.assets,
            self.inputs,
            self.policy_path,
            self.policy_hash,
        )

    def critical_nets(self) -> tuple[str, ...]:
        """Return the high-speed nets of the retained preview's reference copper."""
        return tuple(self.state["reference"].get("high_speed_nets", []))

    @property
    def search_seconds(self) -> float:
        """The time limit of a search in s."""
        search = self.policy.get("search", {})
        return self.seconds_per_batch or Limits.from_config(search).seconds

    def execute(self) -> dict:
        """Run the search under the results lock and return the saved status."""
        with _exclusive(self.output / "active.lock"):
            self.stage("Preparing a private routing board; saved PCB stays unchanged")
            with Snapshot(native_path(self.project, ".kicad_pcb")) as snapshot:
                self.snapshot = snapshot
                OpenEditor.refuse_unsaved(snapshot.source, snapshot.board_path)
                self.policy = board_policy(self.policy, snapshot.board_path)
                self.inputs = _source_hashes(snapshot, self.project, self.assets)
                self.schematic = (
                    native_path(snapshot.directory, ".kicad_sch")
                ).read_bytes()
                self.protected = ProtectedState.capture(
                    snapshot.original,
                    self.schematic,
                    movable=None
                    if self.keep_placement
                    else MoveScope.from_config(self.policy.get("placement")),
                )
                if self.resume or self.renew:
                    RunRestore(self)()
                else:
                    self.begin()
                self.prepare_search()
                self.search()
                self.finish()
        return read_status(self.project, self.run_id)

    def begin(self) -> None:
        """Prepare the board natively, plan its work and save a new run's state."""
        snapshot = self.snapshot
        self.limit_search({})
        preparation = self._prepare()
        self.stage("Planning checkpoint order and reference-copper repairs")
        self.policy = conflict_policy(
            self.policy, preparation["drc"], preparation["coupled_pairs"]
        )
        plan = make_work_plan(
            preparation,
            self.policy,
            workers=self.workers,
            max_batch_nets=1 if self.single_net_search else 3,
        )
        repairs = run_native(
            _reference_repairs_native,
            snapshot.directory,
            preparation["reference_copper"],
            self.policy,
            self.workers,
        )
        insert_reference_repairs(plan, repairs)
        state = self._new_state(preparation, plan, repairs["blockers"])
        state["checkpoint"] = encode_checkpoint(
            snapshot.original, self.inputs, snapshot.tool_hashes, self.policy_hash
        )
        _save(self.state_path, state)
        self.state = state
        self.measured = preparation

    def _prepare(self) -> dict:
        """Inventory the saved board natively and report what there is to do.

        Outputs:
            The native preparation. Raises RuntimeError when the inputs or the routing
            tools changed meanwhile.
        """
        preparation = run_native(
            prepare_project, self.project, progress=self.progress, forward_progress=True
        )
        if self.progress:
            self.progress(
                {
                    "event": "inventory",
                    "open_connections": preparation["drc"]["open_connections"],
                    "errors": preparation["drc"]["errors"],
                    "warnings": preparation["drc"]["warnings"],
                    "work_nets": len(preparation["work"]["items"]),
                    "copper_layers": preparation["copper_layers"],
                }
            )
        self.check_sources()
        if preparation["tool_sha256"] != self.snapshot.tool_hashes:
            raise RuntimeError("Routing tools changed during preparation")
        return preparation

    def _new_state(self, preparation: dict, plan: dict, blockers: list) -> dict:
        """The state of a new run, before its first checkpoint.

        Inputs:
            preparation: Native preparation of the saved board.
            plan: Work plan with its reference repairs.
            blockers: Why some reference copper has no repair.
        """
        return {
            "schema": 1,
            "run_id": self.run_id,
            "status": "running",
            "single_net_search": self.single_net_search,
            "keep_placement": self.keep_placement,
            "reference_repair_blockers": blockers,
            "saved_board_opens": preparation["drc"]["open_connections"],
            "best_preview_opens": preparation["drc"]["open_connections"],
            "open_items": preparation["drc"]["open_items"],
            "accepted_preview_batches": 0,
            "attempted_rounds": 0,
            "failed_sweeps": 0,
            "sweep_start_opens": preparation["drc"]["open_connections"],
            "reference": preparation["reference_copper"],
            "blocked_nets": plan["blocked_nets"],
            "coupled_pairs": preparation["coupled_pairs"],
            "rules_left_to_kicad": preparation["rules_left_to_kicad"],
            "island_counts": plan["island_counts"],
            "baseline_blockers": preparation["completion_issues"],
            "queue": plan["opening"] + plan["rounds"],
            "take_back": TakeBackTurns.begin(self.single_net_search, self.recovery),
            "last_result": None,
            "elapsed_seconds": 0.0,
        }

    def limit_search(self, saved: dict) -> None:
        """Apply the runtime search limits to the policy that rounds are planned from.

        Inputs:
            saved: limits of the run that goes on. Those asked for now win.
        """
        self.search_limits = {**saved, **self.requested_search}
        route_options = deepcopy(self.policy.get("route", {}))
        net_options = deepcopy(self.policy.get("net_overrides", {}))
        apply_search_budget(
            [{"shared": route_options, "nets": list(net_options.values())}],
            self.search_limits,
        )
        self.policy = {
            **self.policy,
            "route": route_options,
            "net_overrides": net_options,
        }
        if "max_cells" in self.search_limits:
            self.policy["recovery"] = {
                **self.policy.get("recovery", {}),
                "max_cells": self.search_limits["max_cells"],
            }

    def prepare_search(self) -> None:
        """Record the search limits, the policy keys without effect and the first
        progress sample, and reset the round bookkeeping."""
        state = self.state
        state["resource_limits"] = self.resource_limits
        state["search_limits"] = self.search_limits
        state["policy_notes"] = (
            [self.INCLUDE_NETS_IGNORED] if self.policy.get("include_nets") else []
        )
        if self.search_limits and self.progress:
            self.progress(
                {
                    "event": "stage",
                    "message": "Runtime search limits: "
                    + ", ".join(
                        f"{key}={value:,}" for key, value in self.search_limits.items()
                    ),
                }
            )
        _progress_sample(
            state,
            sha(self.snapshot.board_path),
            self.measured["drc"],
            self.measured["geometry"],
            state["elapsed_seconds"],
        )
        self.last_progress_update = time.monotonic()
        current_board = sha(self.snapshot.board_path)
        if state.get("attempted_board_sha256") != current_board:
            state.update(
                attempted_board_sha256=current_board,
                attempted_searches=[],
                target_attempts={},
            )
        self.attempted = set(state.get("attempted_searches", []))
        self.target_attempts = state.setdefault("target_attempts", {})
        self.start = time.monotonic()
        self.rounds = 0

    def search(self) -> None:
        """Run search rounds until no pair waits, no copper can be taken back and the
        queue is empty, or the round limit is reached.

        A failure keeps the last committed state and records the failure on it.
        """
        state, turns = self.state, TakeBackTurns(self.state)
        with RunState.record_failures(self.state_path, state):
            while self.max_rounds is None or self.rounds < self.max_rounds:
                if PairRound.due(state):
                    PairRound(self).execute()
                elif turns.due():
                    TakeBackRound(self).execute()
                elif state["queue"]:
                    SearchRound(self).execute()
                else:
                    break

    def finish(self) -> None:
        """Record the final status and progress, then save the run state."""
        state = self.state
        state["status"] = PreviewStatus.stopped(state)
        boards = self.snapshot.original, self.snapshot.board_path.read_bytes()
        state["moved_parts"] = moved_parts(*boards)
        state["pairs_as_tracks"] = pair_tracks(*boards, drawn_pairs(state))
        state["blockers"] = [
            "Checked manufacturing export requires independent design checks and a source-bound electrical review."
        ]
        self.check_sources()
        _progress_elapsed(state, sha(self.snapshot.board_path))
        _save(self.state_path, state)
