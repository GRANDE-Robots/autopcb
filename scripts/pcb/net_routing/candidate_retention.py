"""candidate_retention.py: check a private candidate and record what a search brought.

A candidate becomes the new private preview of its run only after native DRC,
connectivity, protected-item, style and reference checks pass. A search that found
none adds its time to the preview. The live PCB is never changed.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from core.project import native_path

import json
import math
import time
from collections import Counter
from copy import deepcopy
from itertools import permutations
from pathlib import Path

from core.toolchain import kicad_cli

from core.paths import asset_root, config_path, results_path
from pcb.board_copper import Trace, read_copper
from pcb.policy_reader import read_config
from pcb.net_routing.class_dimensions import board_policy
from pcb.net_routing.controller import (
    conflict_policy,
    decode_checkpoint,
    encode_checkpoint,
)
from pcb.net_routing.coupled_pairs import drawn_pairs
from pcb.net_routing.isolation import run_native
from pcb.net_routing.native import Snapshot, sha
from pcb.net_routing.prepare import prepare_project, verify_parity_copper_unchanged
from pcb.net_routing.protection import ProtectedState
from pcb.net_routing.runner import (
    _check_sources,
    _exclusive,
    _progress_elapsed,
    _progress_sample,
    _publish_progress,
    _reference_repairs_native,
    _replan,
    _run_id,
    _save,
    _same_snapshot_inputs,
    _source_hashes,
    _verify_cumulative_reference_native,
    _verify_resume_connectivity,
    insert_reference_repairs,
    verify_resume_reports,
)
from pcb.route_validation import _drc, stable_connection_items


class PreviewState:
    """Builds the resumable routing state that follows a retained candidate."""

    @staticmethod
    def accepted_state(
        old: dict,
        run_id: str,
        opens: int,
        plan: dict,
        reference: dict,
        repair_blockers: list,
        elapsed: float,
        *,
        open_items: list,
        allow_equal: bool = False,
    ) -> dict:
        """Create a new resumable state without changing the preceding run.

        Inputs:
            old: The preceding run state.
            run_id: Identifier of the new state.
            opens: Open connections of the retained preview.
            plan: New work plan with rounds, blocked nets and island counts.
            reference: Reference-copper record of the retained preview.
            repair_blockers: Reference repair blockers for the new plan.
            elapsed: Search seconds spent on this candidate.
            open_items: The connections that the retained preview leaves open.
            allow_equal: Accept a preview whose open count equals the previous best.
        Outputs:
            A copy of the old state with the new run, plan and counters and no failure
            record. Raises ValueError unless the preview improves on the old open count
            (or equals it when allowed) and the elapsed time is finite and nonnegative.
        """
        if not isinstance(allow_equal, bool):
            raise ValueError("The equal-open optimization flag must be boolean")
        if (
            isinstance(opens, bool)
            or not isinstance(opens, int)
            or opens < 0
            or opens > old["best_preview_opens"]
            or (opens == old["best_preview_opens"] and not allow_equal)
        ):
            raise ValueError("A retained preview must show a strict improvement")
        if not math.isfinite(elapsed) or elapsed < 0:
            raise ValueError("Elapsed time must be nonnegative")
        state = deepcopy(old)
        state.update(
            run_id=_run_id(run_id),
            renewed_from=old["run_id"],
            status="paused",
            best_preview_opens=opens,
            open_items=open_items,
            accepted_preview_batches=old["accepted_preview_batches"] + 1,
            elapsed_seconds=old["elapsed_seconds"] + elapsed,
            queue=plan["rounds"],
            blocked_nets=plan["blocked_nets"],
            island_counts=plan["island_counts"],
            failed_sweeps=0,
            sweep_start_opens=opens,
            reference=reference,
            reference_repair_blockers=repair_blockers,
            attempted_searches=[],
            target_attempts={},
            last_result={
                "nets": [],
                "outcome": "accepted_external_preview",
                "attempts": [],
            },
        )
        state.pop("failure", None)
        return state


class PreviewQualification:
    """Decides whether a cleanup candidate removes only what its objective allows."""

    @staticmethod
    def qualifies_via_reduction(
        old_opens: int,
        new_opens: int,
        before: dict,
        after: dict,
        *,
        before_copper: list | None = None,
        after_copper: list | None = None,
    ) -> bool:
        """Require fewer vias without new copper, opens, length or actual joints.

        A removed via can expose an already-existing two-track junction, increasing
        the display's degree-two count without creating a new copper joint. Permit
        that reclassification only when an exact copper-subset comparison proves
        nothing was added; native style and connectivity checks are still required.

        Inputs:
            old_opens, new_opens: Open connection counts before and after.
            before, after: Geometry summaries with via_count, degree_two_joints and
                track_length_mm (mm).
            before_copper, after_copper: Optional copper items for the subset check.
        Outputs:
            True only for a strict via reduction; False for invalid counts or a missing key.
        """
        try:
            old_vias, new_vias = before["via_count"], after["via_count"]
            old_joints, new_joints = (
                before["degree_two_joints"],
                after["degree_two_joints"],
            )
            old_length, new_length = before["track_length_mm"], after["track_length_mm"]
            counts = (old_opens, new_opens, old_vias, new_vias, old_joints, new_joints)
            lengths = (old_length, new_length)
            if any(
                isinstance(value, bool) or not isinstance(value, int) or value < 0
                for value in counts
            ) or any(
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or value < 0
                for value in lengths
            ):
                return False
            joints_ok = new_joints <= old_joints or (
                before_copper is not None
                and after_copper is not None
                and PreviewQualification.removes_only_copper(
                    before_copper, after_copper
                )
            )
            return (
                new_opens <= old_opens
                and new_vias < old_vias
                and joints_ok
                and new_length <= old_length + 1e-9
            )
        except (KeyError, TypeError):
            return False

    @staticmethod
    def removes_only_copper(before: list, after: list) -> bool:
        """Pruning may delete existing copper, but cannot introduce new geometry.

        Inputs:
            before: Copper items before the change.
            after: Copper items after the change.
        Outputs:
            True when no item appears more often after than before.
        """
        return not bool(Counter(after) - Counter(before))

    @staticmethod
    def qualifies_warning_reduction(
        old_opens: int,
        new_opens: int,
        before_drc: dict,
        after_drc: dict,
        before_geometry: dict,
        after_geometry: dict,
        before_copper: list,
        after_copper: list,
    ) -> bool:
        """Accept only a shorter, trace-removal-only cleanup with fewer warnings.

        Independent native DRC, pad connectivity, protected-item and reference
        checks still determine whether a candidate can actually be retained.

        Inputs:
            old_opens, new_opens: Open connection counts before and after.
            before_drc, after_drc: DRC summaries with warnings and errors.
            before_geometry, after_geometry: Geometry summaries with via_count and
                track_length_mm (mm).
            before_copper, after_copper: Copper items before and after.
        Outputs:
            True only when no opens, errors, vias or length were added, warnings fell and
            only existing traces were removed; False for invalid counts or a missing key.
        """
        try:
            counts = (
                old_opens,
                new_opens,
                before_drc["warnings"],
                after_drc["warnings"],
                before_drc["errors"],
                after_drc["errors"],
                before_geometry["via_count"],
                after_geometry["via_count"],
            )
            lengths = (
                before_geometry["track_length_mm"],
                after_geometry["track_length_mm"],
            )
            if any(
                isinstance(value, bool) or not isinstance(value, int) or value < 0
                for value in counts
            ) or any(
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or value < 0
                for value in lengths
            ):
                return False
            removed = Counter(before_copper) - Counter(after_copper)
            return (
                new_opens <= old_opens
                and after_drc["warnings"] < before_drc["warnings"]
                and after_drc["errors"] <= before_drc["errors"]
                and after_geometry["via_count"] == before_geometry["via_count"]
                and after_geometry["track_length_mm"]
                <= before_geometry["track_length_mm"] + 1e-9
                and PreviewQualification.removes_only_copper(
                    before_copper, after_copper
                )
                and bool(removed)
                and all(isinstance(item, Trace) for item in removed)
            )
        except (KeyError, TypeError):
            return False

    @staticmethod
    def qualifies_corner_cleanup(
        old_opens: int,
        new_opens: int,
        before_drc: dict,
        after_drc: dict,
        before_geometry: dict,
        after_geometry: dict,
        before_copper: list,
        after_copper: list,
    ) -> bool:
        """Independently prove a single dead-end removal with a local 45-degree corner.

        This is deliberately narrower than general rerouting. Native DRC, original
        connectivity, protected-item, style and reference checks remain mandatory.

        Inputs:
            old_opens, new_opens: Open connection counts before and after.
            before_drc, after_drc: DRC summaries with warnings and errors.
            before_geometry, after_geometry: Geometry summaries with via_count and
                track_length_mm (mm).
            before_copper, after_copper: Copper items before and after.
        Outputs:
            True only when the open count, DRC errors and vias did not grow, warnings and
            total track length (mm) fell, and three traces on one net, layer and width were
            replaced by three shorter ones that cut a right-angle junction with a 45-degree
            diagonal of at most 250000 nm (0.25 mm) per axis. False for anything else,
            including invalid counts or a missing key.
        """
        from pcb.net_routing.geometry import intersection, on_segment
        from pcb.route_optimizer import Point, Segment

        try:
            counts = (
                old_opens,
                new_opens,
                before_drc["warnings"],
                after_drc["warnings"],
                before_drc["errors"],
                after_drc["errors"],
                before_geometry["via_count"],
                after_geometry["via_count"],
            )
            lengths = (
                before_geometry["track_length_mm"],
                after_geometry["track_length_mm"],
            )
            if (
                any(
                    isinstance(n, bool) or not isinstance(n, int) or n < 0
                    for n in counts
                )
                or any(
                    isinstance(n, bool)
                    or not isinstance(n, (int, float))
                    or not math.isfinite(n)
                    or n < 0
                    for n in lengths
                )
                or new_opens > old_opens
                or after_drc["warnings"] >= before_drc["warnings"]
                or after_drc["errors"] > before_drc["errors"]
                or after_geometry["via_count"] != before_geometry["via_count"]
                or after_geometry["track_length_mm"]
                >= before_geometry["track_length_mm"]
            ):
                return False
            removed = list((Counter(before_copper) - Counter(after_copper)).elements())
            added = list((Counter(after_copper) - Counter(before_copper)).elements())
            if (
                len(removed) != 3
                or len(added) != 3
                or any(not isinstance(item, Trace) for item in (*removed, *added))
                or len(
                    {(item.net, item.layer, item.width) for item in (*removed, *added)}
                )
                != 1
            ):
                return False

            def total(items):
                """Total length of the traces in nm."""
                return sum(math.dist(item.start, item.end) for item in items)

            if total(added) >= total(removed):
                return False

            def shape(trace):
                """Describe a trace as a routing segment on its layer."""
                return Segment(Point(*trace.start), Point(*trace.end), trace.layer)

            for diagonal, short_trunk, short_branch in permutations(added):
                dx = abs(diagonal.end[0] - diagonal.start[0])
                dy = abs(diagonal.end[1] - diagonal.start[1])
                if not 0 < dx == dy <= 250_000:
                    continue
                for trunk, branch, spur in permutations(removed):
                    a, b = shape(trunk), shape(branch)
                    joint = intersection(a, b)
                    if (
                        joint is None
                        or joint in (a.start, a.end)
                        or joint not in (b.start, b.end)
                    ):
                        continue
                    trunk_cut = set((short_trunk.start, short_trunk.end)) & set(
                        (diagonal.start, diagonal.end)
                    )
                    branch_cut = set((short_branch.start, short_branch.end)) & set(
                        (diagonal.start, diagonal.end)
                    )
                    if (
                        len(trunk_cut) != 1
                        or len(branch_cut) != 1
                        or trunk_cut == branch_cut
                    ):
                        continue
                    cut_a, cut_b = (
                        Point(*next(iter(trunk_cut))),
                        Point(*next(iter(branch_cut))),
                    )
                    if not on_segment(cut_a, a) or not on_segment(cut_b, b):
                        continue
                    remaining_a = set((short_trunk.start, short_trunk.end)) - trunk_cut
                    remaining_b = (
                        set((short_branch.start, short_branch.end)) - branch_cut
                    )
                    if (
                        len(remaining_a) != 1
                        or len(remaining_b) != 1
                        or not remaining_a <= {trunk.start, trunk.end}
                        or not remaining_b <= {branch.start, branch.end}
                        or next(iter(remaining_b)) == (joint.x, joint.y)
                    ):
                        continue
                    free = {trunk.start, trunk.end} - remaining_a
                    if len(free) != 1 or not free & {spur.start, spur.end}:
                        continue
                    va = (cut_a.x - joint.x, cut_a.y - joint.y)
                    vb = (cut_b.x - joint.x, cut_b.y - joint.y)
                    if (
                        not (
                            (va[0] == 0) != (va[1] == 0)
                            and (vb[0] == 0) != (vb[1] == 0)
                        )
                        or va[0] * vb[0] + va[1] * vb[1] != 0
                        or max(abs(va[0]), abs(va[1])) != dx
                        or max(abs(vb[0]), abs(vb[1])) != dx
                    ):
                        continue
                    return True
            return False
        except (KeyError, TypeError, ValueError):
            return False


class CheckedBoards:
    """Compares independently measured board checks for a retained candidate."""

    @staticmethod
    def compare_checked_board(
        snapshot: Snapshot,
        baseline: dict,
        candidate: dict,
        expected_opens: int,
        original: bytes,
    ) -> None:
        """Compare independently measured checks and recompute connectivity/style.

        Inputs:
            snapshot: The private snapshot holding the candidate board.
            baseline: Checks measured on the saved board.
            candidate: Checks measured on the candidate.
            expected_opens: Open connection count the candidate must show.
            original: Bytes of the board the candidate must preserve.
        Outputs:
            None. Raises RuntimeError when the reports or connectivity differ, or the
            snapshot's sources changed.
        """
        identical = _same_snapshot_inputs(snapshot, original)
        stable = (
            None
            if identical
            else stable_connection_items(original, snapshot.board_path.read_bytes())
        )
        verify_resume_reports(
            baseline["drc"],
            candidate["drc"],
            expected_opens=expected_opens,
            identical_inputs=identical,
            stable_connection_items=stable,
        )
        run_native(_verify_resume_connectivity, snapshot.directory, original)
        snapshot.check()


class CandidateRetention:
    """Retains an independently checked candidate as a new private preview.

    The module-level instance retain_candidate is the callable used across the package.
    """

    ENGINES = frozenset(
        {
            "native-zone-stitch",
            "native-via-prune",
            "native-dangling-prune",
            "native-dangling-chamfer",
            "native-staircase-repair",
            "native-rounding-repair",
        }
    )

    def __call__(
        self,
        project: Path,
        previous_run: str,
        candidate_path: Path,
        *,
        engine: str,
        routing_seconds: float = 0.0,
        progress=None,
        expected_previous: bytes | None = None,
        objective: str = "reduce-opens",
    ) -> dict:
        """Retain an independently checked improvement, never the live PCB.

        Inputs:
            project: Project directory.
            previous_run: Run identifier of the source preview.
            candidate_path: Candidate board file.
            engine: Native operation that produced the candidate.
            routing_seconds: Seconds the producer spent on the candidate.
            progress: Optional callable that receives status messages.
            expected_previous: Bytes the source preview state must still have.
            objective: Preview objective (reduce-opens, minimize-vias, reduce-warnings,
                repair-rounding or repair-staircase); it must match the engine.
        Outputs:
            A dictionary with status private_preview_retained, the run, saved and preview
            opens, errors, warnings and reference comparison. Raises ValueError for invalid
            arguments or provenance, and RuntimeError when any independent check fails,
            the candidate touches protected items or differential pairs, or the source
            preview or candidate changes during verification.
        """
        started = time.monotonic()

        def stage(message: str) -> None:
            """Report a status message when a progress callable was given."""
            if progress:
                progress(message)

        if (
            isinstance(routing_seconds, bool)
            or not isinstance(routing_seconds, (int, float))
            or not math.isfinite(routing_seconds)
            or routing_seconds < 0
        ):
            raise ValueError("Routing time must be a nonnegative number")
        if engine not in self.ENGINES:
            raise ValueError("Unsupported candidate provenance")
        if objective not in {
            "reduce-opens",
            "minimize-vias",
            "reduce-warnings",
            "repair-rounding",
            "repair-staircase",
        }:
            raise ValueError("Unsupported preview objective")
        if (engine == "native-via-prune") != (objective == "minimize-vias"):
            raise ValueError(
                "Via pruning needs its own optimization objective and provenance"
            )
        if (engine in {"native-dangling-prune", "native-dangling-chamfer"}) != (
            objective == "reduce-warnings"
        ):
            raise ValueError(
                "Dangling-track pruning needs its own objective and provenance"
            )
        if (engine == "native-rounding-repair") != (objective == "repair-rounding"):
            raise ValueError("Rounding repair needs its own objective and provenance")
        if (engine == "native-staircase-repair") != (objective == "repair-staircase"):
            raise ValueError("Staircase repair needs its own objective and provenance")
        project, candidate_path = project.resolve(), candidate_path.resolve()
        assets = asset_root(project)
        policy_path = config_path(project, "autopcb.json")
        policy, policy_hash = read_config(policy_path)
        output = results_path(project, "autoroute")
        output.mkdir(parents=True, exist_ok=True)
        previous_id = _run_id(previous_run)
        previous_path = output / f"{previous_id}.json"
        candidate = candidate_path.read_bytes()
        with (
            _exclusive(output / "active.lock", wait_seconds=55, progress=stage),
            Snapshot(native_path(project, ".kicad_pcb")) as snapshot,
        ):
            previous_bytes = previous_path.read_bytes()
            if expected_previous is not None and previous_bytes != expected_previous:
                raise RuntimeError("The source preview changed during the search")
            old = json.loads(previous_bytes)
            if old.get("schema") != 1 or old.get("run_id") != previous_id:
                raise ValueError("Invalid source routing run")
            inputs = _source_hashes(snapshot, project, assets)
            retained = decode_checkpoint(
                old["checkpoint"],
                inputs,
                snapshot.tool_hashes,
                policy_hash,
                allow_tool_changes=True,
            )
            schematic = (native_path(snapshot.directory, ".kicad_sch")).read_bytes()
            protected = ProtectedState.capture(snapshot.original, schematic)
            if protected.differences(retained, schematic) or protected.differences(
                candidate, schematic
            ):
                raise RuntimeError("The candidate changed protected design items")
            snapshot.board_path.write_bytes(retained)
            stage("Rechecking the previous private preview")
            saved_checks = run_native(prepare_project, project)
            baseline = run_native(prepare_project, snapshot.directory)
            CheckedBoards.compare_checked_board(
                snapshot,
                saved_checks,
                baseline,
                old["best_preview_opens"],
                snapshot.original,
            )
            prior = snapshot.directory / "candidate-prior.kicad_pcb"
            prior.write_bytes(retained)
            critical = tuple(baseline["reference_copper"]["high_speed_nets"])
            if not critical:
                raise RuntimeError("High-speed net classification is unavailable")
            original_board = None
            if objective in {"repair-rounding", "repair-staircase"}:
                import pcbnew

                original_board = pcbnew.LoadBoard(str(snapshot.board_path))
                if original_board is None:
                    raise RuntimeError("KiCad could not read the rounding baseline")
            snapshot.board_path.write_bytes(candidate)
            cli = kicad_cli()
            stage("Refilling and checking the new private candidate")
            _drc(
                cli,
                snapshot.board_path,
                snapshot.directory / "candidate-refill.json",
                save_refill=True,
                schematic_parity=True,
            )
            if protected.differences(snapshot.board_path.read_bytes(), schematic):
                raise RuntimeError("Native refill changed protected design items")
            before_copper = read_copper(prior, compare=True)
            after_copper = read_copper(snapshot.board_path, compare=True)
            verify_parity_copper_unchanged(baseline["drc"], before_copper, after_copper)
            from pcb.net_routing.via_guard import verify_files as verify_via_pad_files

            run_native(verify_via_pad_files, prior, snapshot.board_path)
            paired = drawn_pairs(old).union(critical)
            if Counter(item for item in before_copper if item.net in paired) != Counter(
                item for item in after_copper if item.net in paired
            ):
                raise RuntimeError("The candidate changed a differential pair")
            verified = run_native(prepare_project, snapshot.directory)
            opens = verified["drc"]["open_connections"]
            verify_resume_reports(
                baseline["drc"],
                verified["drc"],
                expected_opens=opens,
                stable_connection_items=stable_connection_items(
                    prior.read_bytes(), snapshot.board_path.read_bytes()
                ),
            )
            rounding_proof = staircase_proof = None
            if objective in {"repair-rounding", "repair-staircase"}:
                from pcb.net_routing.protection import unqualified_working_nets

                revised_board = pcbnew.LoadBoard(str(snapshot.board_path))
                if revised_board is None:
                    raise RuntimeError("KiCad could not inspect the style candidate")
                names = {
                    str(name) for name in original_board.GetNetsByName() if str(name)
                }
                eligible = (
                    names
                    - set(critical)
                    - unqualified_working_nets(
                        original_board, tuple(policy.get("exclude_nets", ()))
                    )
                    - unqualified_working_nets(
                        revised_board, tuple(policy.get("exclude_nets", ()))
                    )
                )
                if objective == "repair-rounding":
                    from pcb.net_routing.rounding import verify_candidate

                    rounding_proof = verify_candidate(
                        retained,
                        snapshot.board_path.read_bytes(),
                        original_board,
                        revised_board,
                        eligible,
                    )
                else:
                    from pcb.net_routing.staircase_repair import verify_candidate

                    staircase_proof = verify_candidate(
                        retained,
                        snapshot.board_path.read_bytes(),
                        original_board,
                        revised_board,
                        eligible,
                    )
            if (
                objective == "minimize-vias"
                and not PreviewQualification.removes_only_copper(
                    before_copper, after_copper
                )
            ):
                raise RuntimeError("Via pruning introduced new copper")
            if (
                objective == "minimize-vias"
                and not PreviewQualification.qualifies_via_reduction(
                    old["best_preview_opens"],
                    opens,
                    baseline["geometry"],
                    verified["geometry"],
                    before_copper=before_copper,
                    after_copper=after_copper,
                )
            ):
                raise RuntimeError(
                    "Via optimization did not preserve opens and reduce vias without longer or new copper"
                )
            warning_check = (
                PreviewQualification.qualifies_corner_cleanup
                if engine == "native-dangling-chamfer"
                else PreviewQualification.qualifies_warning_reduction
            )
            if objective == "reduce-warnings" and not warning_check(
                old["best_preview_opens"],
                opens,
                baseline["drc"],
                verified["drc"],
                baseline["geometry"],
                verified["geometry"],
                before_copper,
                after_copper,
            ):
                raise RuntimeError(
                    "Dangling cleanup did not meet its geometry and warning checks"
                )
            run_native(_verify_resume_connectivity, snapshot.directory, retained)
            reference = run_native(
                _verify_cumulative_reference_native,
                prior,
                snapshot.board_path,
                critical,
            )
            if reference["status"] == "degraded":
                raise RuntimeError("The candidate degraded sampled reference copper")
            stage("Comparing the candidate with the saved board")
            CheckedBoards.compare_checked_board(
                snapshot, saved_checks, verified, opens, snapshot.original
            )
            single = old.get("single_net_search", False)
            if not isinstance(single, bool):
                raise ValueError(
                    "Invalid net-search batching mode in the source preview"
                )
            policy = conflict_policy(
                board_policy(policy, snapshot.board_path),
                verified["drc"],
                old.get("coupled_pairs", ()),
            )
            plan = _replan(
                snapshot, policy, verified["reference_copper"], workers=2, single=single
            )
            repairs = run_native(
                _reference_repairs_native,
                snapshot.directory,
                verified["reference_copper"],
                policy,
                2,
            )
            insert_reference_repairs(plan, repairs)
            run_id = previous_id
            state = PreviewState.accepted_state(
                old,
                run_id,
                opens,
                plan,
                verified["reference_copper"],
                repairs["blockers"],
                routing_seconds + time.monotonic() - started,
                open_items=verified["drc"]["open_items"],
                allow_equal=objective
                in {
                    "minimize-vias",
                    "reduce-warnings",
                    "repair-rounding",
                    "repair-staircase",
                },
            )
            state.pop("renewed_from", None)
            state["attempted_board_sha256"] = sha(snapshot.board_path)
            state["checkpoint"] = encode_checkpoint(
                snapshot.board_path.read_bytes(),
                inputs,
                snapshot.tool_hashes,
                policy_hash,
            )
            state["external_provenance"] = {
                "engine": engine,
                "reference_comparison": reference["status"],
                "electrical_verification": "not complete",
                "objective": objective,
            }
            if rounding_proof is not None:
                state["external_provenance"]["rounding_proof"] = rounding_proof
            if staircase_proof is not None:
                state["external_provenance"]["staircase_proof"] = staircase_proof
            _progress_sample(
                state,
                sha(snapshot.board_path),
                verified["drc"],
                verified["geometry"],
                state["elapsed_seconds"],
            )
            _check_sources(snapshot, project, assets, inputs, policy_path, policy_hash)
            if (
                previous_path.read_bytes() != previous_bytes
                or candidate_path.read_bytes() != candidate
            ):
                raise RuntimeError(
                    "The preview or candidate changed during verification"
                )
            state_path = output / f"{run_id}.json"
            if state_path.read_bytes() != previous_bytes:
                raise RuntimeError(
                    "The current preview changed before checkpoint replacement"
                )
            _save(state_path, state)
            try:
                _publish_progress(project, inputs, state)
            except (OSError, RuntimeError, ValueError):
                _save(state_path, state)
                raise
            return {
                "status": "private_preview_retained",
                "run_id": run_id,
                "saved_board_opens": state["saved_board_opens"],
                "preview_opens": opens,
                "errors": verified["drc"]["errors"],
                "warnings": verified["drc"]["warnings"],
                "reference_comparison": reference["status"],
            }


retain_candidate = CandidateRetention()


class UnimprovedBatchRecord:
    """Records a search batch's measured time on a preview that did not improve.

    The module-level instance record_unimproved_batch is the callable used across the package.
    """

    @staticmethod
    def _publish_recorded_progress(
        project: Path, inputs: dict, state_path: Path, state: dict
    ) -> None:
        """Keep an already saved measurement when a progress export fails.

        Inputs:
            project: Project directory.
            inputs: Hashes of the source files.
            state_path: Path of the preview state file.
            state: The updated preview run state.
        Outputs:
            None. Raises RuntimeError that names the recovery command when the plot cannot
            be updated.
        """
        try:
            _publish_progress(project, inputs, state)
        except (OSError, RuntimeError, ValueError) as error:
            try:
                _save(
                    state_path, state
                )  # Preserve the export error when the drive is available.
            except (OSError, RuntimeError, ValueError):
                pass
            raise RuntimeError(
                f"The search-time measurement was saved, but the progress plot could not be updated. "
                f"When the project is available, run python run.py review progress --preview-run {state['run_id']}."
            ) from error

    def __call__(self, project: Path, run_id: str, elapsed: float) -> None:
        """Update the existing preview's measured search time without inventing routes.

        Inputs:
            project: Project directory.
            run_id: Preview run to update.
            elapsed: Search seconds to add; nonnegative and finite.
        Outputs:
            None. Raises ValueError for an invalid time or preview and RuntimeError when
            protected items or the preview change.
        """
        if (
            isinstance(elapsed, bool)
            or not isinstance(elapsed, (int, float))
            or not math.isfinite(elapsed)
            or elapsed < 0
        ):
            raise ValueError("Batch time must be nonnegative and finite")
        project = project.resolve()
        assets = asset_root(project)
        policy_path = config_path(project, "autopcb.json")
        _, policy_hash = read_config(policy_path)
        state_path = results_path(project, "autoroute") / f"{_run_id(run_id)}.json"
        with (
            _exclusive(state_path.parent / "active.lock", wait_seconds=55),
            Snapshot(native_path(project, ".kicad_pcb")) as snapshot,
        ):
            before = state_path.read_bytes()
            state = json.loads(before)
            if state.get("schema") != 1 or state.get("run_id") != run_id:
                raise ValueError("Invalid source preview")
            inputs = _source_hashes(snapshot, project, assets)
            candidate = decode_checkpoint(
                state["checkpoint"],
                inputs,
                snapshot.tool_hashes,
                policy_hash,
                allow_tool_changes=True,
            )
            schematic = (native_path(snapshot.directory, ".kicad_sch")).read_bytes()
            if ProtectedState.capture(snapshot.original, schematic).differences(
                candidate, schematic
            ):
                raise RuntimeError(
                    "The retained preview changed protected design items"
                )
            state["elapsed_seconds"] += elapsed
            _progress_elapsed(state, state["checkpoint"]["candidate_sha256"])
            _check_sources(snapshot, project, assets, inputs, policy_path, policy_hash)
            if state_path.read_bytes() != before:
                raise RuntimeError("The preview changed during progress recording")
            _save(state_path, state)
            UnimprovedBatchRecord._publish_recorded_progress(
                project, inputs, state_path, state
            )


record_unimproved_batch = UnimprovedBatchRecord()
