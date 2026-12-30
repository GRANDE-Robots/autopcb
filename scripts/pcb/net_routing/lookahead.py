"""lookahead.py: try follow-up previews on a temporary branch of a preview that
leaves as many connections open.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import hashlib
from copy import deepcopy
from core.project import native_path
from pcb.move_scope import MoveScope
from pcb.net_routing.branch_checks import _branch_measurements
from pcb.net_routing.branch_checks import _validated_board
from pcb.net_routing.branch_checks import _verify_cumulative_reference_native
from pcb.net_routing.isolation import run_native
from pcb.net_routing.native import Snapshot
from pcb.net_routing.native import sha
from pcb.net_routing.native_preview import NativePreview
from pcb.net_routing.native_preview import _replan
from pcb.net_routing.preview_judge import PreviewJudge
from pcb.net_routing.protection import ProtectedState
from pcb.net_routing.resume_check import verify_resume_board
from pcb.net_routing.round_queue import RoundQueue
from pcb.net_routing.search_budget import apply_search_budget


class NeutralLookahead:
    """Tries follow-up previews on a temporary branch of an equal-open preview."""

    def __call__(
        self,
        snapshot: Snapshot,
        neutral_board: bytes,
        initial: dict,
        policy: dict,
        *,
        best_opens: int,
        preferred_nets: tuple[str, ...],
        workers: int,
        seconds_per_batch: float | None,
        progress=None,
    ) -> dict | None:
        """Try two fresh follow-ups without replacing the best retained checkpoint.

        Only a strictly lower open count can leave this disposable branch, after an
        independent comparison against the pre-branch board. Equal-open changes do
        not claim a symmetry or cost improvement.
        """
        if not PreviewJudge.neutral_eligible(initial, best_opens):
            raise ValueError("Lookahead requires a checked neutral preview")
        if hashlib.sha256(neutral_board).hexdigest() != initial.get("candidate_sha256"):
            raise RuntimeError("Neutral preview differs from its native validation")
        if sha(snapshot.board_path) != initial.get("source_sha256"):
            raise RuntimeError("Neutral preview source changed")
        with Snapshot(snapshot.board_path) as branch:
            schematic = (native_path(branch.directory, ".kicad_sch")).read_bytes()
            protected = ProtectedState.capture(
                branch.original,
                schematic,
                movable=MoveScope.from_config(policy.get("placement")),
            )
            if protected.differences(neutral_board, schematic):
                raise RuntimeError("Neutral preview changed a protected design item")
            branch.board_path.write_bytes(neutral_board)
            if progress:
                progress(
                    {
                        "event": "stage",
                        "message": "Trying a temporary rearrangement and replanning nearby work",
                    }
                )
            reference = initial["candidate_reference"]
            critical = tuple(reference.get("high_speed_nets", []))
            choices = self._choices(
                _replan(branch, policy, reference, workers=workers, single=True),
                initial,
                preferred_nets,
            )
            for request in choices[:2]:
                result = self._follow_up(
                    branch,
                    request,
                    critical,
                    best_opens,
                    seconds_per_batch,
                    progress,
                )
                if result is None:
                    continue
                candidate = _validated_board(branch, result)
                if protected.differences(candidate, schematic):
                    raise RuntimeError("Lookahead changed a protected design item")
                branch.board_path.write_bytes(candidate)
                return self._checked(
                    snapshot, branch, result, candidate, critical, progress
                )
        return None

    @staticmethod
    def _choices(plan: dict, initial: dict, preferred_nets: tuple[str, ...]) -> list:
        """The requests of a plan near the neutral preview, the preferred nets first."""
        choices = [request for group in plan["rounds"] for request in group]
        preferred = set(preferred_nets) | set(initial.get("nets", []))
        choices = [
            request
            for request in choices
            if preferred.intersection(RoundQueue.targets([request]))
        ]
        primary = set(preferred_nets)
        choices.sort(
            key=lambda request: (
                not bool(primary.intersection(RoundQueue.targets([request])))
            )
        )
        return choices

    @staticmethod
    def _follow_up(
        branch: Snapshot,
        request: dict,
        critical: tuple[str, ...],
        best_opens: int,
        seconds_per_batch: float | None,
        progress,
    ) -> dict | None:
        """Preview one follow-up on the branch.

        Outputs:
            Its preview result when native validation accepts it with fewer open
            connections than the retained preview, else None.
        """
        request = deepcopy(request)
        apply_search_budget([request], {}, seconds_per_batch)
        if progress:
            progress(
                {
                    "event": "stage",
                    "message": "Checking temporary follow-up: "
                    + ", ".join(RoundQueue.targets([request])),
                }
            )
        result = run_native(
            NativePreview.preview_round,
            branch.directory,
            [request],
            1,
            critical,
            progress=progress,
        )
        validation = result.get("validation", {})
        comparison = validation.get("reference_comparison", {})
        opens = validation.get("candidate_unconnected")
        if (
            result.get("status") != "validated_preview"
            or result.get("new_style_issues") not in ((), [])
            or validation.get("status") != "no_new_drc_violations"
            or validation.get("schematic_parity_checked") is not True
            or not isinstance(opens, int)
            or isinstance(opens, bool)
            or opens >= best_opens
            or comparison.get("status")
            not in {"unchanged_sampled", "unverified", "no_high_speed_classification"}
        ):
            return None
        return result

    @staticmethod
    def _checked(
        snapshot: Snapshot,
        branch: Snapshot,
        result: dict,
        candidate: bytes,
        critical: tuple[str, ...],
        progress,
    ) -> dict | None:
        """Check the branch with its follow-up against the board before the branch.

        Outputs:
            The follow-up result with the branch's ``board`` and measurements, or None
            when the reference copper degraded.
        """
        cumulative = run_native(
            _verify_cumulative_reference_native,
            branch.source,
            branch.board_path,
            critical,
        )
        if cumulative.get("status") not in {"unchanged_sampled", "unverified"}:
            return None
        validation = result.get("validation", {})
        verified = verify_resume_board(
            branch,
            snapshot.directory,
            validation.get("candidate_unconnected"),
            progress=progress,
        )
        branch.check()
        measured = _branch_measurements(verified, cumulative)
        return {
            **measured,
            "board": candidate,
            "nets": result.get("nets", []),
            "attempts": result.get("attempts", []),
            "validation": {**validation, **measured["validation"]},
        }


_neutral_lookahead = NeutralLookahead()
