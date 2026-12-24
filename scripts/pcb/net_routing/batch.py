"""batch.py: search disjoint batches on one snapshot and validate them together.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from core.project import native_path

from collections.abc import Callable
import concurrent.futures
import multiprocessing
from dataclasses import replace
from pathlib import Path

from core.kicad_campaign import CampaignPlanner
from core.kicad_sexpr import parse
from core.pcb_io import quiet_duplicate_image_handlers
from pcb.net_routing.native import Snapshot, load_board, sha
from pcb.net_routing.checkpoint import CheckpointExhausted
from pcb.move_scope import MoveScope
from pcb.net_routing.protection import ProtectedState
from pcb.net_routing.recovery import search_key
from pcb.net_routing.scheduler import SearchWindow
from pcb.net_routing.workflow import configurations, plan_nets
from pcb.route_validation import CandidateRejected, RouteContract, validate_routes
from pcb.route_optimizer import Point
from core.compat import strict_zip


class PlanSearch:
    """Plans one batch request; runs in the parent or in a worker process."""

    @quiet_duplicate_image_handlers()
    def __call__(self, args: tuple[str, dict]) -> dict:
        """Plan one request without native validation.

        Inputs:
            args: The snapshot folder as text and a net-planner request.
        Outputs:
            The planner result plus request_fingerprint. An exhausted checkpoint becomes
            a
            checkpoint_exhausted result instead of an error.
        """
        project, request = args
        try:
            result = plan_nets(
                request, Path(project), validate=False, include_changes=True
            )
        except CheckpointExhausted as error:
            result = {
                "status": "checkpoint_exhausted",
                "reason": str(error),
                "search": {},
            }
        return {**result, "request_fingerprint": search_key(request)}


_search = PlanSearch()


class PassingNets:
    """Finds nets of a rejected batch that pass the checks together, by halving it."""

    CHECKS = 24

    def __call__(
        self, names: tuple[str, ...], check: Callable[[tuple[str, ...]], dict | None]
    ) -> tuple[tuple[str, ...], dict | None]:
        """Add groups of nets to those that passed; halve each group that fails.

        Inputs:
            names: the nets that failed together, in routing order.
            check: returns the evidence for a group of nets, or None when it fails.
        Outputs:
            The nets that passed together and the evidence for them. CHECKS bounds the
            number of checks; a net whose group was still open then is left out.
        """
        kept: tuple[str, ...] = ()
        evidence = None
        failed = {frozenset(names)}
        pending = self._halves(names)
        checks = 0
        while pending and checks < self.CHECKS:
            group = pending.pop(0)
            trial = (*kept, *group)
            answer = None
            if frozenset(trial) not in failed:
                answer = check(trial)
                checks += 1
            if answer is not None:
                kept, evidence = trial, answer
                continue
            failed.add(frozenset(trial))
            pending[:0] = self._halves(group)
        return kept, evidence

    @staticmethod
    def _halves(group: tuple[str, ...]) -> list[tuple[str, ...]]:
        """The two halves of a group; none for a single net."""
        middle = len(group) // 2
        return [group[:middle], group[middle:]] if middle else []


passing_nets = PassingNets()


class BatchCopper:
    """The copper that a round proposes, checked as a whole or for some of its nets."""

    def __init__(self, snapshot: Snapshot, proposals: list[dict], scope: MoveScope):
        """Collect the changes and contracts of the searches that found a candidate.

        Inputs:
            snapshot: the board the searches ran on.
            proposals: their planner results.
            scope: the part moves that the policy allows.
        Raises ValueError for a mix of whole-net and partial proposals and
        RuntimeError for a net without a contract or a removal without a net.
        """
        self.snapshot, self.move_scope = snapshot, scope
        self.names = tuple(name for item in proposals for name in item["order"])
        self.moves = tuple(
            sorted({part for item in proposals for part in item.get("placement", {})})
        )
        scopes = {item["scope"] for item in proposals}
        if len(scopes) != 1:
            raise ValueError(
                "A combined batch cannot mix checkpoint and whole-net validation"
            )
        self.scope = next(iter(scopes))
        contracts = [
            RouteContract(
                c["net"],
                Point(*c["start"]),
                c["start_layer"],
                Point(*c["end"]),
                c["end_layer"],
            )
            for item in proposals
            for c in item["route_contracts"]
        ]
        if {c.net for c in contracts} != set(self.names):
            raise RuntimeError("A candidate is missing its endpoint contracts")
        track_nets = {
            item.m_Uuid.AsString(): item.GetNetname()
            for item in load_board(snapshot.board_path).GetTracks()
        }
        self.changes = [
            (self._net(change, track_nets), change)
            for item in proposals
            for change in item["unvalidated_campaign_changes"]
        ]
        for net, change in self.changes:
            if change.get("op") != "remove":
                continue
            index = next((i for i, c in enumerate(contracts) if c.net == net), None)
            if index is None:
                raise RuntimeError("A removed track has no matching net contract")
            contracts[index] = replace(
                contracts[index],
                removals=(*contracts[index].removals, change["target"]),
            )
        self.contracts = contracts

    @staticmethod
    def _net(change: dict, track_nets: dict[str, str]) -> str | None:
        """The net whose copper a change adds or removes; None for a part move."""
        if change.get("op") == "remove":
            return track_nets.get(change.get("target", {}).get("uuid"))
        if change.get("op") == "insert":
            return parse(change["expression"]).children("net")[0].atoms()[1].value
        return None

    def part(self, names: tuple[str, ...]) -> list[dict]:
        """The part moves and the copper changes of some of the nets."""
        return [
            change for net, change in self.changes if net is None or net in set(names)
        ]

    def evidence(self, names: tuple[str, ...]) -> dict:
        """Check some of the nets natively; raises CandidateRejected for bad copper."""
        return validate_routes(
            self.snapshot.board_path,
            sha(self.snapshot.board_path),
            self.part(names),
            [contract for contract in self.contracts if contract.net in set(names)],
            require_full_nets=self.scope == "whole_net",
            footprint_moves=self.moves,
            move_scope=self.move_scope,
        )

    def passing(self, names: tuple[str, ...]) -> dict | None:
        """The evidence for some of the nets, or None when they are rejected."""
        try:
            evidence = self.evidence(names)
        except CandidateRejected:
            return None
        return evidence if evidence["status"] == "no_new_drc_violations" else None


class PreviewRound:
    """Searches disjoint batches in parallel and validates their combined proposal."""

    @staticmethod
    def check_requests(requests: list[dict]) -> None:
        """Raise ValueError unless the batches can be searched in parallel.

        They must be a nonempty list that shares one placement policy, names distinct
        nets, gives each batch a bounded window that no net overrides, and has no
        overlapping windows.
        """
        if not isinstance(requests, list) or not requests:
            raise ValueError("A routing round needs at least one batch")
        if any(
            request.get("placement") != requests[0].get("placement")
            for request in requests
        ):
            raise ValueError("Parallel batches must share one placement policy")
        windows = []
        names = set()
        for request in requests:
            _, nets, _ = configurations(request)
            if names.intersection(nets):
                raise ValueError("Parallel batches must contain distinct nets")
            names.update(nets)
            shared = request.get("shared", {})
            window = shared.get("bounds_mm")
            if not isinstance(window, list):
                raise ValueError("Each parallel batch needs a bounded search window")
            window = tuple(window)
            # SearchWindow.overlaps validates the complete window, including
            # finite coordinates.
            if not SearchWindow.overlaps(window, window):
                raise ValueError("Invalid batch window")
            for settings in request["nets"]:
                if "bounds_mm" in settings and settings["bounds_mm"] != list(window):
                    raise ValueError("A net cannot escape its parallel batch window")
            if any(SearchWindow.overlaps(window, existing) for existing in windows):
                raise ValueError("Parallel batch windows overlap")
            windows.append(window)

    @staticmethod
    def _with_rejection(result: dict, rejection: dict) -> dict:
        """A search result with one more rejected candidate."""
        return {
            **result,
            "rejected_candidates": [*result.get("rejected_candidates", []), rejection],
        }

    def __call__(
        self,
        project: Path,
        requests: list[dict],
        *,
        workers: int = 2,
        executor=None,
        precomputed: list[dict] | None = None,
    ) -> dict:
        """Return a native-validated preview; never write the saved design."""
        PreviewRound.check_requests(requests)
        if isinstance(workers, bool) or not isinstance(workers, int) or workers < 1:
            raise ValueError("workers must be a positive integer")
        project = project.resolve()
        source = native_path(project, ".kicad_pcb")
        schematic = native_path(project, ".kicad_sch")
        if not schematic.is_file():
            raise ValueError("A saved schematic is required to protect the design")
        with Snapshot(source) as snapshot:
            schematic_bytes = (snapshot.directory / schematic.name).read_bytes()
            move_scope = MoveScope.from_config(requests[0].get("placement"))
            protected = ProtectedState.capture(
                snapshot.original, schematic_bytes, movable=move_scope
            )
            arguments = [(str(snapshot.directory), request) for request in requests]
            if precomputed is not None:
                if not isinstance(precomputed, list) or len(precomputed) != len(
                    requests
                ):
                    raise ValueError(
                        "Precomputed searches must match the requested batches"
                    )
                for request, item in strict_zip(requests, precomputed):
                    if not isinstance(item, dict):
                        raise ValueError("A precomputed search must be an object")
                    if item.get("source_sha256") != snapshot.fingerprints[source]:
                        raise RuntimeError(
                            "Precomputed search source differs from the current snapshot"
                        )
                    if item.get("planner_sha256") != snapshot.tool_hashes:
                        raise RuntimeError("Precomputed search tools changed")
                    if item.get("request_fingerprint") != search_key(request):
                        raise RuntimeError(
                            "Precomputed search request differs from the current request"
                        )
                results = list(precomputed)
            elif workers == 1 or len(arguments) == 1:
                results = [_search(argument) for argument in arguments]
            elif executor is not None:
                results = list(executor.map(_search, arguments))
            else:
                context = multiprocessing.get_context("spawn")
                with concurrent.futures.ProcessPoolExecutor(
                    max_workers=min(workers, len(arguments)), mp_context=context
                ) as temporary_executor:
                    results = list(temporary_executor.map(_search, arguments))
            snapshot.check()
            successful = [
                item
                for item in results
                if item.get("status") == "geometric_candidate_only"
            ]
            failed = [
                item
                for item in results
                if item.get("status")
                not in {"geometric_candidate_only", "already_connected"}
            ]
            if not successful:
                return {
                    "status": "no_candidate_found",
                    "source_sha256": sha(source),
                    "publication_enabled": False,
                    "attempts": results,
                    "reason": "No sampled candidate; feasibility remains unknown.",
                }
            copper = BatchCopper(snapshot, successful, move_scope)
            names, rejection = copper.names, None
            try:
                evidence = copper.evidence(names)
                if evidence["status"] != "no_new_drc_violations":
                    rejection = {"validation": evidence}
            except CandidateRejected as error:
                snapshot.check()
                rejection = {"reason": str(error)}
            if rejection and requests[0].get("joint"):
                changed = tuple(name for name in names if copper.part((name,)))
                names, evidence = passing_nets(changed, copper.passing)
                snapshot.check()
                if names:
                    left_out = [name for name in changed if name not in names]
                    note = {
                        "reason": "Left out so that the other nets pass the native "
                        f"checks: {', '.join(left_out)}",
                        "nets": left_out,
                    }
                    results = [self._with_rejection(item, note) for item in results]
                    rejection = None
            if rejection:
                if "reason" in rejection:
                    results = [
                        self._with_rejection(item, rejection) for item in results
                    ]
                return {
                    "status": "rejected",
                    "source_sha256": sha(source),
                    **rejection,
                    "publication_enabled": False,
                    "attempts": results,
                }
            changes = copper.part(names)
            changes.extend(evidence.pop("_zone_refill_changes", []))
            candidate = CampaignPlanner(snapshot.directory).plan("pcb", changes)
            if candidate.result_sha256 != evidence["candidate_sha256"]:
                raise RuntimeError(
                    "Combined candidate differs from the native validation"
                )
            differences = protected.differences(candidate.after, schematic_bytes)
            if differences:
                raise RuntimeError(
                    f"Candidate changes protected items: {', '.join(differences)}"
                )
            snapshot.check()
            return {
                "status": "validated_preview",
                "scope": copper.scope,
                "source_sha256": snapshot.fingerprints[source],
                "candidate_sha256": candidate.result_sha256,
                "nets": list(names),
                "changes": changes,
                "validation": evidence,
                "electrical_status": "not_assessed",
                "reference_copper_status": "not_assessed",
                "publication_enabled": False,
                "attempted_batches": len(results),
                "failed_batches": len(failed),
                "attempts": [
                    {
                        key: item[key]
                        for key in (
                            "status",
                            "reason",
                            "search",
                            "trials",
                            "checkpoints",
                            "rejected_candidates",
                            "routing_cost",
                            "rework_cost",
                            "cost",
                        )
                        if key in item
                    }
                    for item in results
                ],
            }


preview_round = PreviewRound()
