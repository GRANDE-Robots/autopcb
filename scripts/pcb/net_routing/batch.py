"""batch.py: search disjoint batches on one snapshot and validate them together.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from core.project import native_path

import concurrent.futures
import math
import multiprocessing
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path

from core.kicad_campaign import CampaignPlanner
from core.kicad_sexpr import parse
from core.pcb_io import quiet_duplicate_image_handlers
from pcb.net_routing.branches import Branch
from pcb.net_routing.native import Snapshot, load_board, sha
from pcb.net_routing.checkpoint import (
    CheckpointExhausted,
    CheckpointWindowUnavailable,
)
from pcb.net_routing.culprits import Culprits, passing_nets
from pcb.net_routing.isolation import end_with_parent
from pcb.net_routing.mend import added, mend_pours, settled
from pcb.move_scope import MoveScope
from pcb.net_routing.protection import ProtectedState
from pcb.net_routing.recovery import search_key
from pcb.net_routing.scheduler import SearchWindow
from pcb.net_routing.steps import tell_step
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
            The planner result plus request_fingerprint. An exhausted checkpoint, or one
            outside the board, becomes a checkpoint_exhausted result instead of an error.
        """
        project, request = args
        try:
            result = plan_nets(
                request, Path(project), validate=False, include_changes=True
            )
        except (CheckpointExhausted, CheckpointWindowUnavailable) as error:
            result = {
                "status": "checkpoint_exhausted",
                "reason": str(error),
                "search": {},
            }
        return {**result, "request_fingerprint": search_key(request)}


_search = PlanSearch()


@dataclass(frozen=True)
class Share:
    """The part of a round's new copper that stays.

    Inputs:
        names: its nets, in routing order.
        contracts: the connections that it makes.
        left_out: UUIDs of the new tracks and vias of these nets that go and of the
            saved tracks that stay although the round replaces them.
        cut: the nets that lose some of their new copper.
        redrawn: the changes that add tracks in the place of some that go.
    """

    names: tuple[str, ...]
    contracts: tuple[RouteContract, ...]
    left_out: frozenset[str] = frozenset()
    cut: frozenset[str] = frozenset()
    redrawn: tuple[dict, ...] = ()


class BatchCopper:
    """The copper that a round proposes, checked as a whole or for a part of it."""

    OTHER_FAULTS = (
        "new_style_issues",
        "new_via_in_pad",
        "misplaced_parts",
        "new_schematic_parity",
        "net_identity_changes",
    )

    def __init__(
        self,
        snapshot: Snapshot,
        proposals: list[dict],
        scope: MoveScope,
        mend: dict | None = None,
        *,
        cut: bool = False,
    ):
        """Collect the changes and contracts of the searches that found a candidate.

        Inputs:
            snapshot: the board the searches ran on.
            proposals: their planner results.
            scope: the part moves that the policy allows.
            mend: a joint search for the nets whose pours the round may join again with
                tracks; None when it may not.
            cut: whether the searches joined the pieces that an earlier plan left of the
                pours.
        Raises ValueError for a mix of whole-net and partial proposals and
        RuntimeError for a net without a contract or a removal without a net.
        """
        self.snapshot, self.move_scope = snapshot, scope
        self.moves = tuple(
            sorted({part for item in proposals for part in item.get("placement", {})})
        )
        scopes = {item["scope"] for item in proposals}
        if len(scopes) != 1:
            raise ValueError(
                "A combined batch cannot mix checkpoint and whole-net validation"
            )
        self.scope = next(iter(scopes))
        board = load_board(snapshot.board_path)
        self._saved_nets = {
            item.m_Uuid.AsString(): item.GetNetname()
            for item in (*board.GetTracks(), *board.GetPads())
        }
        self.changes = [
            (self._net(change), change)
            for item in proposals
            for change in item["unvalidated_campaign_changes"]
        ]
        self.everything = Share(
            tuple(name for item in proposals for name in item["order"]),
            tuple(self._contracts(proposals, self.changes)),
        )
        if {c.net for c in self.everything.contracts} != set(self.everything.names):
            raise RuntimeError("A candidate is missing its endpoint contracts")
        self._mend, self._cut = mend or {"nets": []}, cut
        self._searched, self._found = None, None
        self._asked, self._answer = None, {}
        self.leave_cut()

    @staticmethod
    def _contracts(proposals: list[dict], changes: list) -> list[RouteContract]:
        """The contracts of proposals, each net's first with the copper it removes.

        Inputs:
            proposals: planner results.
            changes: their changes, each with its net.
        Raises RuntimeError for a removed track without a contract of its net.
        """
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
        return BatchCopper._with_removals(contracts, changes)

    @staticmethod
    def _with_removals(contracts: list, changes: list) -> list[RouteContract]:
        """Contracts, each net's first with the saved copper that its changes remove."""
        contracts = list(contracts)
        for net, change in changes:
            if change.get("op") != "remove":
                continue
            index = next((i for i, c in enumerate(contracts) if c.net == net), None)
            if index is None:
                raise RuntimeError("A removed track has no matching net contract")
            contracts[index] = replace(
                contracts[index],
                removals=(*contracts[index].removals, change["target"]),
            )
        return contracts

    def _net(self, change: dict) -> str | None:
        """The net whose copper a change adds or removes; None for a part move."""
        if change.get("op") == "remove":
            return self._saved_nets.get(change.get("target", {}).get("uuid"))
        if change.get("op") == "insert":
            return parse(change["expression"]).children("net")[0].atoms()[1].value
        return None

    def of_pieces(self, proposal: dict) -> BatchCopper:
        """The copper of a plan that joins the pieces that this one left of the pours."""
        return BatchCopper(
            self.snapshot, [proposal], self.move_scope, self._mend, cut=True
        )

    def nets(self, names: tuple[str, ...]) -> Share:
        """All the new copper of some of the nets."""
        contracts = self.everything.contracts
        return Share(names, tuple(c for c in contracts if c.net in set(names)))

    def part(self, share: Share) -> list[dict]:
        """The part moves, the copper changes of a share and the mended pours."""
        changes = [
            change
            for net, change in self.changes
            if net is None or net in set(share.names)
        ]
        copper = {
            **added(changes),
            **{c["target"]["uuid"]: c for c in changes if c.get("op") == "remove"},
        }
        dropped = [copper[uuid] for uuid in share.left_out.intersection(copper)]
        return settled(
            [*(change for change in changes if change not in dropped), *share.redrawn],
            self.mended,
            self._saved_nets,
        )

    def mend(self, share: Share, evidence: dict) -> bool:
        """Join the pours that the copper of a share cuts apart with new tracks.

        Inputs:
            share: the copper that stays.
            evidence: what the check of the round found.
        Outputs:
            Whether there are new tracks. They stay part of the round.
        """
        nets = self.parted_pours(evidence)
        if not nets:
            return False
        changes = self.part(share)
        if self._searched != (changes, nets):
            self._searched = changes, nets
            try:
                self._found = mend_pours(
                    self.snapshot, changes, {**self._mend, "nets": nets}
                )
            except (RuntimeError, ValueError):
                # The pours may need layers or a grid that the round does not have.
                self.snapshot.check()
                self._found = None
        if not self._found:
            return False
        self.mended = self._found["unvalidated_campaign_changes"]
        saved = [
            (self._net(change), change)
            for change in self.mended
            if change["op"] == "insert" or change["target"]["uuid"] in self._saved_nets
        ]
        self.mended_contracts = self._contracts([self._found], saved)
        return True

    @property
    def mended_nets(self) -> tuple[str, ...]:
        """The nets of the pours that new tracks join again."""
        return tuple(dict.fromkeys(c.net for c in self.mended_contracts))

    def leave_cut(self) -> None:
        """Drop the tracks that join cut pours."""
        self.mended: list[dict] = []
        self.mended_contracts: list[RouteContract] = []

    def whole(self, evidence: dict | None) -> dict | None:
        """Join the pours that the round cuts, when that is all that is wrong with it.

        Inputs:
            evidence: what the check of every net found; None when it found no more than
                a reason to reject them.
        Outputs:
            The evidence for every net and the new tracks; None when they do not pass.
        """
        if (
            not evidence
            or not self._parted(evidence)
            or self._beside_cuts(evidence)
            or any(evidence[fault] for fault in self.OTHER_FAULTS)
            or evidence.get("reference_comparison", {}).get("status") == "degraded"
            or not self.mend(self.everything, evidence)
        ):
            return None
        passed = self.passing(self.everything)
        if not passed:
            self.leave_cut()
        return passed

    def parted_pours(self, evidence: dict) -> list[dict]:
        """The nets that a check found parted and whose pours tracks may join."""
        parted = self._parted(evidence)
        return [net for net in self._mend["nets"] if net["name"] in parted]

    @staticmethod
    def _parted(evidence: dict) -> set[str]:
        """The nets with saved or new connections that are not there."""
        broken = {item["net"] for item in evidence["broken_existing_connections"]}
        return broken.union(evidence["unjoined_nets"])

    def _beside_cuts(self, evidence: dict) -> list[dict]:
        """The new violations other than pads that a parted pour left short of spokes."""
        parted = self._parted(evidence)
        return [
            violation
            for violation in evidence["new_violations"]
            if violation["type"] != "starved_thermal"
            or parted.isdisjoint(
                self._saved_nets.get(item.get("uuid")) for item in violation["items"]
            )
        ]

    def evidence(self, share: Share) -> dict:
        """Check a share natively.

        Raises CandidateRejected when the checks cannot tell what is wrong with it.
        """
        asked = self.part(share), share.contracts, share.cut, self.mended_contracts
        if self._asked != asked:
            try:
                self._answer = self._checked(share)
            except CandidateRejected as error:
                if error.evidence is None:
                    raise
                self._answer = error.evidence
            self._asked = asked
        return dict(self._answer)

    def _checked(self, share: Share) -> dict:
        """The evidence for a share; raises CandidateRejected for open connections."""
        tell_step("check")
        return validate_routes(
            self.snapshot.board_path,
            sha(self.snapshot.board_path),
            self.part(share),
            [*share.contracts, *self.mended_contracts],
            require_full_nets=self.scope == "whole_net",
            partial_nets=share.cut.union(self.mended_nets).difference(
                set(share.names) - share.cut
            ),
            footprint_moves=self.moves,
            move_scope=self.move_scope,
        )

    def passing(self, share: Share) -> dict | None:
        """The evidence for a share, or None when it is rejected."""
        try:
            evidence = self.evidence(share)
        except CandidateRejected:
            return None
        return evidence if evidence["status"] == "no_new_drc_violations" else None

    @property
    def changed(self) -> tuple[str, ...]:
        """The nets with new copper, in routing order."""
        nets = {net for net, _ in self.changes}
        return tuple(name for name in self.everything.names if name in nets)

    def salvage(
        self, evidence: dict | None, opens: float = math.inf
    ) -> tuple[Share, dict | None]:
        """Leave out copper of a failed round until the rest passes.

        Inputs:
            evidence: what the check of every net found; None when it found no more than
                a reason to reject them.
            opens: the open connections of another plan that passes. This one gives up
                when it cannot have fewer or no finding points at its copper.
        Outputs:
            The copper that passes and the evidence for it; no nets and None without any.
        """
        if evidence and all(net for net, _ in self.changes):
            for mendable in (True, False):
                answer = self._without_faults(evidence, mendable, opens)
                if answer:
                    return answer
                if not self.mended:
                    break
                self.leave_cut()
        if opens < math.inf:
            return self.nets(()), None
        names, evidence = passing_nets(
            self.changed, lambda names: self.passing(self.nets(names))
        )
        return self.nets(names), evidence

    def _without_faults(
        self, evidence: dict, mendable: bool, opens: float
    ) -> tuple[Share, dict | None] | None:
        """Leave out the branches that the findings point at until the others pass.

        Inputs:
            evidence: what the check of every net found.
            mendable: whether tracks may join the pours that the other branches cut.
            opens: as for ``salvage``.
        Outputs:
            As for ``salvage``, or None when the findings of a check point at no branch,
            nothing can stay beside the tracks that join the pours or the round replaces
            saved copper.
        """
        with tempfile.TemporaryDirectory(prefix="autopcb-round-") as directory:
            candidate = Path(directory) / self.snapshot.board_path.name
            self.write(candidate, self.everything)
            culprits = Culprits(
                self.snapshot.board_path, candidate, self.changed, cut=self._cut
            )
            if not culprits.splits:
                return None
            kept = culprits.branches
            while True:
                # Only copper that parts a pour can go and leave fewer connections open.
                if (
                    not self._parted(evidence)
                    and evidence["candidate_unconnected"] >= opens
                ):
                    return self.nets(()), None
                faulty = culprits(
                    kept, {**evidence, "new_violations": self._beside_cuts(evidence)}
                )
                kept = culprits.joining(kept, faulty)
                parted = self._parted(evidence)
                cutting = culprits.cutting(kept) if parted else set()
                if not faulty | cutting:
                    return None
                if cutting and mendable:
                    mendable = False
                    share = self._share(culprits, kept)
                    if self.mend(share, evidence):
                        self.write(candidate, share)
                        mended = frozenset(added(self.mended))
                        culprits.hold(candidate, mended, share.left_out)
                        cutting = culprits.cutting(kept)
                kept = culprits.joining(kept, cutting)
                if not kept:
                    return None if self.mended else (self.nets(()), None)
                share = self._share(culprits, kept)
                try:
                    evidence = self.evidence(share)
                except CandidateRejected:
                    return None
                if evidence["status"] == "no_new_drc_violations":
                    return share, evidence

    def write(self, board: Path, share: Share) -> None:
        """Write the saved board with the copper of a share."""
        campaign = CampaignPlanner(self.snapshot.directory)
        board.write_bytes(campaign.plan("pcb", self.part(share)).after)

    def _share(self, culprits: Culprits, kept: tuple[Branch, ...]) -> Share:
        """The new copper that some branches hold, with the connections it makes."""
        items = {uuid for branch in kept for uuid in branch.items}
        names = tuple(dict.fromkeys(branch.net for branch in kept))
        cut = {branch.net for branch in culprits.branches if branch not in kept}
        cut.intersection_update(names)
        contracts = [
            contract
            for name in names
            for contract in (
                culprits.contracts(name, kept)
                if name in cut
                else self.nets((name,)).contracts
            )
        ]
        gone, redrawn = culprits.redrawn(kept, cut)
        removed = [
            (net, change)
            for net, change in self.changes
            if net in cut
            and change["op"] == "remove"
            and change["target"]["uuid"] not in gone
        ]
        return Share(
            names,
            tuple(self._with_removals(contracts, removed)),
            frozenset(culprits.copper).difference(items) | gone,
            frozenset(cut),
            redrawn,
        )


class CheckedPlan:
    """All the copper that searches propose and what the native checks say about it.

    ``share`` is the copper that passes and ``evidence`` that of its check, with the
    tracks that join the pours it cuts; ``rejection`` tells what is wrong with a plan
    that fails. ``leave_out_faults`` finds a share of such a plan.
    """

    def __init__(self, copper: BatchCopper):
        """Check the copper of a round."""
        self.copper, self.share = copper, copper.everything
        self.evidence, self.rejection = None, None
        try:
            found = copper.evidence(copper.everything)
        except CandidateRejected as error:
            copper.snapshot.check()
            self.rejection = {"reason": str(error)}
            return
        passed = found["status"] == "no_new_drc_violations"
        self.evidence = found if passed else copper.whole(found)
        if not self.evidence:
            self.rejection = {"validation": found}

    @property
    def findings(self) -> dict | None:
        """The evidence for a plan that fails, unless the checks gave only a reason."""
        return (self.rejection or {}).get("validation")

    @property
    def opens(self) -> float:
        """The connections that the share leaves open, infinite when nothing passes."""
        return self.evidence["candidate_unconnected"] if self.evidence else math.inf

    def leave_out_faults(self, opens: float = math.inf) -> None:
        """Leave out copper of a plan that fails until the rest passes.

        Inputs:
            opens: the open connections of another plan that passes, which this one has
                to beat.
        """
        if self.rejection:
            self.share, self.evidence = self.copper.salvage(self.findings, opens)
            self.copper.snapshot.check()

    def again(self, request: dict) -> tuple[CheckedPlan, dict] | None:
        """Plan the round once more when its tracks cut pours apart.

        The pieces compete for the room with the other connections then, while tracks
        that join them afterwards only get what is left.

        Inputs:
            request: the joint search that found this plan.
        Outputs:
            The second plan and the planner's result for it, or None when the tracks cut
            no pour or no second plan can be made.
        """
        copper = self.copper
        nets = copper.parted_pours(self.findings) if self.findings else []
        if not nets:
            return None
        first, *_ = request["nets"]
        grid = {key: first[key] for key in ("step_mm", "max_cells") if key in first}
        planned = {net["name"] for net in request["nets"]}
        pours = [{**net, **grid} for net in nets if net["name"] not in planned]
        with tempfile.TemporaryDirectory(prefix="autopcb-round-") as directory:
            candidate = Path(directory) / copper.snapshot.board_path.name
            copper.write(candidate, copper.everything)
            try:
                result = plan_nets(
                    {**request, "nets": [*request["nets"], *pours]},
                    copper.snapshot.directory,
                    include_changes=True,
                    cut_by=candidate,
                )
            except (RuntimeError, ValueError):
                # The pours may need layers or a grid that the round does not have.
                copper.snapshot.check()
                return None
        if result["status"] != "geometric_candidate_only":
            return None
        return CheckedPlan(copper.of_pieces(result)), result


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
                tell_step("search", total=len(arguments))
                context = multiprocessing.get_context("spawn")
                with concurrent.futures.ProcessPoolExecutor(
                    max_workers=min(workers, len(arguments)),
                    mp_context=context,
                    initializer=end_with_parent,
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
            joint = requests[0].get("joint")
            plan = CheckedPlan(
                BatchCopper(snapshot, successful, move_scope, requests[0].get("mend"))
            )
            if joint:
                second = plan.again(requests[0])
                if second and second[0].evidence:
                    plan.leave_out_faults(second[0].opens)
                else:
                    plan.leave_out_faults()
                    if second:
                        second[0].leave_out_faults(plan.opens)
                if second and second[0].opens < plan.opens:
                    plan, results = second[0], [second[1]]
            snapshot.check()
            copper, evidence, rejection = plan.copper, plan.evidence, plan.rejection
            share = plan.share
            if rejection and joint:
                if share.names:
                    left_out = {
                        name: f"part of {name}" if name in share.cut else name
                        for name in copper.changed
                        if name in share.cut
                        or name not in (*share.names, *copper.mended_nets)
                    }
                    note = {
                        "reason": "Left out so that the rest passes the native "
                        f"checks: {', '.join(left_out.values())}",
                        "nets": list(left_out),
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
            changes = copper.part(share)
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
                "scope": "partial_net_checkpoint" if share.cut else copper.scope,
                "source_sha256": snapshot.fingerprints[source],
                "candidate_sha256": candidate.result_sha256,
                "nets": list(dict.fromkeys((*share.names, *copper.mended_nets))),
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
