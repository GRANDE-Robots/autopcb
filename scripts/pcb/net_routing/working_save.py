"""working_save.py: safely save an independently checked routing work-in-progress preview.

The saved board is replaced only after the preview passes native DRC,
connectivity, protected-item, style and reference checks and the source files and
editor state still match. Electrical and manufacturing qualification stay open.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from core.project import native_path

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import os
import sys
from pathlib import Path

from core.paths import asset_root, config_path, data_path, results_path, stored_result
from core.kicad_sexpr import parse
from core.kicad_editor import ONE_KICAD
from core.pcb_io import BoardSaveGuard, quiet_duplicate_image_handlers
from pcb.board_copper import read_copper
from pcb.policy_reader import read_config
from pcb.move_scope import MoveScope, moved_parts
from pcb.open_editor import OpenEditor
from pcb.net_routing.apply_history import ApplyHistory
from pcb.net_routing.candidate_retention import PreviewQualification
from pcb.net_routing.controller import (
    decode_checkpoint,
    rebind_exact_saved_checkpoint,
)
from pcb.net_routing.coupled_pairs import CoupledPairs, drawn_pairs, remeasured_pair
from pcb.net_routing.isolation import run_native
from pcb.net_routing.native import Snapshot, sha
from pcb.net_routing.prepare import prepare_project, verify_parity_copper_unchanged
from pcb.net_routing.protection import (
    BoardMeaning,
    ProtectedState,
    protected_footprint_changes,
    unqualified_working_nets,
)
from pcb.route_validation import _canonical, stable_connection_items
from pcb.net_routing.branch_checks import _verify_cumulative_reference_native
from pcb.net_routing.report_check import verify_resume_reports
from pcb.net_routing.resume_check import _verify_resume_connectivity
from pcb.net_routing.run_sources import _check_sources, _source_hashes
from pcb.net_routing.run_store import _exclusive, _run_id, _save


class WorkingQualification:
    """Decides which changes a work-in-progress board may carry into the saved board."""

    @staticmethod
    def verify_design(
        source: Path,
        original: bytes,
        candidate: bytes,
        schematic: bytes,
        scope: MoveScope | None,
    ) -> None:
        """Allow only exact native pose changes to existing, policy-permitted parts."""
        protected = ProtectedState.capture(original, schematic)
        changes = protected.differences(candidate, schematic)
        if changes and (changes != ("fixed footprints",) or scope is None):
            raise RuntimeError("The preview changes protected design items")
        if scope is None:
            return

        from pcb.footprint_pose import verify_native_pose_change

        text = candidate.decode("utf-8-sig")
        board = parse(text)
        old_groups = parse(original.decode("utf-8-sig")).children("group")
        if Counter(map(_canonical, old_groups)) != Counter(
            map(_canonical, board.children("group"))
        ):
            raise RuntimeError("The placement preview changes board groups")
        if not changes:
            return
        remaining, meaning = dict(protected.fixed_footprints), BoardMeaning(board)
        for footprint in board.children("footprint"):
            uid = protected.form_id(footprint)
            if uid not in remaining:
                raise RuntimeError("The placement preview adds a footprint")
            if remaining.pop(uid) == protected.digest(meaning(footprint)):
                continue
            verify_native_pose_change(
                source,
                {
                    "document": "pcb",
                    "target": {
                        "kind": "footprint",
                        "reference": scope.reference(footprint),
                    },
                    "op": "replace",
                    "path": [],
                    "expression": text[footprint.start : footprint.end],
                },
                scope,
            )
        if remaining:
            raise RuntimeError("The placement preview removes a footprint")

    @staticmethod
    def working_improvement(
        before: dict,
        after: dict,
        before_copper: list,
        after_copper: list,
        provenance: dict,
        *,
        rounding_proof: dict | None = None,
        staircase_proof: dict | None = None,
    ) -> str:
        """Validate the narrow improvement types allowed for an unfinished board.

        Inputs:
            before, after: Native check records of the saved board and the preview, with
                drc and geometry summaries.
            before_copper, after_copper: Copper items before and after.
            provenance: The preview's external provenance (engine and objective).
            rounding_proof, staircase_proof: Style-repair proofs with a corrected count.
        Outputs:
            A label: fewer opens, fewer off-angle tracks, fewer staircases, fewer vias or
            fewer dangling warnings. Raises ValueError for invalid open counts and
            RuntimeError when the preview worsens connectivity or an equal-open preview
            is not a verified cleanup.
        """
        old_opens, new_opens = (
            before["drc"]["open_connections"],
            after["drc"]["open_connections"],
        )
        if any(
            isinstance(value, bool) or not isinstance(value, int) or value < 0
            for value in (old_opens, new_opens)
        ):
            raise ValueError("Invalid native open-connection counts")
        if new_opens < old_opens:
            return "fewer opens"
        if new_opens > old_opens:
            raise RuntimeError("The preview worsens saved-board connectivity")
        if not isinstance(provenance, dict):
            raise RuntimeError(
                "The preview has as many open connections as the saved board, so there "
                "is nothing to save"
            )
        engine, objective = provenance.get("engine"), provenance.get("objective")
        if (
            engine == "native-rounding-repair"
            and objective == "repair-rounding"
            and isinstance(rounding_proof, dict)
            and isinstance(rounding_proof.get("corrected"), int)
            and not isinstance(rounding_proof.get("corrected"), bool)
            and rounding_proof["corrected"] > 0
        ):
            return "fewer off-angle tracks"
        if (
            engine == "native-staircase-repair"
            and objective == "repair-staircase"
            and isinstance(staircase_proof, dict)
            and isinstance(staircase_proof.get("corrected"), int)
            and not isinstance(staircase_proof.get("corrected"), bool)
            and staircase_proof["corrected"] > 0
        ):
            return "fewer staircases"
        if (
            engine == "native-via-prune"
            and objective == "minimize-vias"
            and PreviewQualification.removes_only_copper(before_copper, after_copper)
            and PreviewQualification.qualifies_via_reduction(
                old_opens,
                new_opens,
                before["geometry"],
                after["geometry"],
                before_copper=before_copper,
                after_copper=after_copper,
            )
        ):
            return "fewer vias"
        if (
            engine == "native-dangling-prune"
            and objective == "reduce-warnings"
            and PreviewQualification.qualifies_warning_reduction(
                old_opens,
                new_opens,
                before["drc"],
                after["drc"],
                before["geometry"],
                after["geometry"],
                before_copper,
                after_copper,
            )
        ):
            return "fewer dangling warnings"
        if (
            engine == "native-dangling-chamfer"
            and objective == "reduce-warnings"
            and PreviewQualification.qualifies_corner_cleanup(
                old_opens,
                new_opens,
                before["drc"],
                after["drc"],
                before["geometry"],
                after["geometry"],
                before_copper,
                after_copper,
            )
        ):
            return "fewer dangling warnings"
        raise RuntimeError(
            "The preview has as many open connections as the saved board and is not a "
            "verified cleanup"
        )

    @staticmethod
    def verify_working_net_copper(
        board,
        before: list,
        after: list,
        excluded: tuple[str, ...],
        after_board=None,
        *,
        allow_isolated_removals: bool = False,
        critical_nets: frozenset[str] = frozenset(),
        pairs: frozenset[str] = frozenset(),
    ) -> None:
        """Reject unqualified changes except independently proven isolated debris.

        Inputs:
            board: Board before the change.
            before, after: Copper items before and after.
            excluded: Net names the routing policy excludes.
            after_board: Optional board after the change, whose protected nets also count.
            allow_isolated_removals: Permit removing isolated debris from protected nets.
            critical_nets: High-speed net names required for that permission.
            pairs: Nets of coupled pairs that may change though they are protected.
        Outputs:
            None. Raises ValueError for invalid permission arguments and RuntimeError when
            a protected net changed, unless the changes are proven isolated removals.
        """
        if not isinstance(allow_isolated_removals, bool) or not isinstance(
            critical_nets, frozenset
        ):
            raise ValueError("Invalid isolated-removal permission")
        protected = unqualified_working_nets(board, excluded)
        if after_board is not None:
            protected |= unqualified_working_nets(after_board, excluded)
        protected -= pairs
        old, new = Counter(before), Counter(after)
        removed, added = old - new, new - old
        changed = {item.net for item in removed + added} & protected
        if changed:
            if allow_isolated_removals:
                from pcb.net_routing.isolated_copper import (
                    verify_isolated_protected_removals,
                )

                if not critical_nets:
                    raise RuntimeError("High-speed net classification is unavailable")
                verify_isolated_protected_removals(
                    board, removed, added, protected, set(excluded) | set(critical_nets)
                )
                return
            raise RuntimeError(
                "Working save requires electrical qualification for changed nets: "
                + ", ".join(sorted(changed))
            )


class WorkingSave:
    """Saves a checked work-in-progress preview to the project's board.

    The module-level instance save_working is the callable used by the native worker.
    """

    @staticmethod
    def _read_copper_pair(before: Path, after: Path) -> tuple[list, list]:
        """Read the copper of two board files.

        Inputs:
            before: First board file.
            after: Second board file.
        Outputs:
            The copper item lists of the first and second board.
        """
        return read_copper(before, compare=True), read_copper(after, compare=True)

    @staticmethod
    def _write_board(path: str, content: bytes) -> bool:
        """Write board bytes to a path; the save guard's write callback.

        Inputs:
            path: Destination file path.
            content: Bytes to write.
        Outputs:
            True after the file is written.
        """
        Path(path).write_bytes(content)
        return True

    @staticmethod
    def _open_editor(
        board: Path, copy: Path, advice: str = OpenEditor.BEFORE_APPLY
    ) -> OpenEditor | None:
        """The KiCad window that has the board open, once it is safe to save the file.

        Inputs:
            board: The saved board file.
            copy: A copy of it.
            advice: What the user can do about changes that are not saved there.
        Outputs:
            None when the board is not open. Raises RuntimeError when it is open in a
            KiCad that does not report it or that has changes which are not saved.
        """
        editor = OpenEditor.holding(board)
        if editor is not None:
            editor.verify_saved(copy, advice)
            return editor
        try:
            BoardSaveGuard(board, ()).verify_editor_unlocked()
        except RuntimeError as error:
            only = f" {ONE_KICAD}" if os.name == "nt" else ""
            raise RuntimeError(
                "KiCad has this board open and does not answer AutoPCB. Answer any "
                "question KiCad shows and close the PCB editor, or turn on Preferences > "
                "Plugins > Enable KiCad API there, and try again. If KiCad is not "
                f"running, delete ~{board.name}.lck.{only}"
            ) from error
        return None

    @staticmethod
    def replace_board(guard: BoardSaveGuard, content: bytes, kept: Path) -> None:
        """Put a board in place of the saved one, whole or not at all.

        Inputs:
            guard: The saved board and the files that must not change meanwhile.
            content: The board to save.
            kept: The copy of the saved board, for the message of a late error.
        Outputs:
            None. Raises OSError or RuntimeError; the message says so when the board was
            already replaced.
        """
        import pcbnew

        guard.save(content, guard.source, WorkingSave._write_board, pcbnew.LoadBoard)
        replaced = (
            "The board was already replaced, so check it again. "
            f"The board before is kept as {kept}"
        )
        if guard.source.read_bytes() != content:
            raise RuntimeError(
                f"The saved PCB did not match the board that was written. {replaced}"
            )
        for path, expected in guard.fingerprints:
            if path != guard.source and sha(path) != expected:
                raise RuntimeError(f"{path.name} changed during saving. {replaced}")

    def __call__(
        self, project: Path, run_id: str, *, apply: bool = False, progress=print
    ) -> dict:
        """Recheck and atomically save a WIP only while all source/editor guards pass.

        Inputs:
            project: Project directory.
            run_id: Preview run to save.
            apply: When false, run every check and report a dry run without saving.
            progress: Callable that receives status messages.
        Outputs:
            A dictionary with status dry_run_passed or saved_work_in_progress, the
            improvement label, saved and preview open and warning counts, the moved parts
            and, after saving, the preimage path, ``shown_in_kicad``: whether the KiCad
            window that has the board open loaded it again, or None without one, and
            ``record_error``: None, or why the run's record could not follow the saved
            board. Raises ValueError for invalid arguments and RuntimeError when a check,
            guard or source comparison fails; the message says so when the board was
            already replaced.
        """
        import pcbnew

        if not isinstance(apply, bool):
            raise ValueError("Apply must be true or false")
        project, run_id = project.resolve(), _run_id(run_id)
        assets = asset_root(project)
        board_path = native_path(project, ".kicad_pcb")
        policy_path = config_path(project, "autopcb.json")
        policy, policy_hash = read_config(policy_path)
        state_path = results_path(project, "autoroute") / f"{run_id}.json"
        source_state = stored_result(project, "autoroute", state_path.name)
        state_bytes = source_state.read_bytes()
        state = json.loads(state_bytes)
        if state.get("run_id") != run_id or state.get("schema") != 1:
            raise ValueError("Invalid preview run")
        state_path.parent.mkdir(parents=True, exist_ok=True)
        with _exclusive(state_path.parent / "active.lock"):
            if (
                source_state != state_path
                and (source_state.parent / "active.lock").exists()
            ):
                raise RuntimeError("A legacy routing job is active for this board")
            with Snapshot(board_path) as snapshot:
                inputs = _source_hashes(snapshot, project, assets)
                candidate = decode_checkpoint(
                    state["checkpoint"],
                    inputs,
                    snapshot.tool_hashes,
                    policy_hash,
                    allow_tool_changes=True,
                )
                schematic = (native_path(snapshot.directory, ".kicad_sch")).read_bytes()
                scope = (
                    MoveScope.from_config(policy.get("placement"))
                    if state.get("keep_placement") is False
                    else None
                )
                WorkingQualification.verify_design(
                    snapshot.board_path, snapshot.original, candidate, schematic, scope
                )
                editor = WorkingSave._open_editor(board_path, snapshot.board_path)
                progress(
                    "Checking the saved board and the selected work-in-progress preview"
                )
                baseline = run_native(prepare_project, project)
                prior = snapshot.directory / "working-save-prior.kicad_pcb"
                prior.write_bytes(snapshot.original)
                # Load under the project filename so KiCad also loads its net classes.
                original_board = pcbnew.LoadBoard(str(snapshot.board_path))
                if original_board is None:
                    raise RuntimeError(
                        "KiCad could not inspect the saved board's net roles"
                    )
                snapshot.board_path.write_bytes(candidate)
                checked = run_native(prepare_project, snapshot.directory)
                before, after = baseline["drc"], checked["drc"]
                verify_resume_reports(
                    before,
                    after,
                    expected_opens=state["best_preview_opens"],
                    stable_connection_items=stable_connection_items(
                        snapshot.original, candidate
                    ),
                )
                before_copper, after_copper = run_native(
                    WorkingSave._read_copper_pair, prior, snapshot.board_path
                )
                verify_parity_copper_unchanged(before, before_copper, after_copper)
                candidate_board = pcbnew.LoadBoard(str(snapshot.board_path))
                if candidate_board is None:
                    raise RuntimeError(
                        "KiCad could not inspect the preview board's net roles"
                    )
                from pcb.net_routing.relocation import misplaced_parts
                from pcb.net_routing.via_guard import verify_no_new_via_pad_overlaps

                verify_no_new_via_pad_overlaps(original_board, candidate_board)
                # The saved board says which pairs may be routed, so a changed run
                # record opens no other net. Tracks of a pair can be from this run.
                pairs = drawn_pairs(state).intersection(
                    net
                    for pair in baseline["coupled_pairs"]
                    if pair["reason"] in (None, CoupledPairs.DRAWN)
                    for net in pair["nets"]
                )
                provenance = state.get("external_provenance", {})
                allow_isolated = isinstance(provenance, dict) and (
                    provenance.get("engine"),
                    provenance.get("objective"),
                ) == ("native-dangling-prune", "reduce-warnings")
                WorkingQualification.verify_working_net_copper(
                    original_board,
                    before_copper,
                    after_copper,
                    tuple(policy.get("exclude_nets", ())),
                    candidate_board,
                    allow_isolated_removals=allow_isolated,
                    critical_nets=frozenset(
                        baseline["reference_copper"]["high_speed_nets"]
                    ),
                    pairs=pairs,
                )
                misplaced = misplaced_parts(original_board, candidate_board)
                if misplaced:
                    raise RuntimeError(
                        "The preview puts a moved part onto another part, off the board "
                        f"or further from the chip it supplies: {', '.join(misplaced)}"
                    )
                changed_parts = protected_footprint_changes(
                    original_board,
                    candidate_board,
                    snapshot.original,
                    candidate,
                    tuple(policy.get("exclude_nets", ())),
                )
                if changed_parts:
                    raise RuntimeError(
                        "Working save requires electrical qualification for changed footprints: "
                        + ", ".join(changed_parts)
                    )
                rounding_proof = staircase_proof = None
                if isinstance(provenance, dict) and (
                    provenance.get("engine"),
                    provenance.get("objective"),
                ) in {
                    ("native-rounding-repair", "repair-rounding"),
                    ("native-staircase-repair", "repair-staircase"),
                }:
                    critical_names = set(
                        baseline["reference_copper"]["high_speed_nets"]
                    )
                    names = {
                        str(name)
                        for name in original_board.GetNetsByName()
                        if str(name)
                    }
                    eligible = (
                        names
                        - critical_names
                        - unqualified_working_nets(
                            original_board, tuple(policy.get("exclude_nets", ()))
                        )
                        - unqualified_working_nets(
                            candidate_board, tuple(policy.get("exclude_nets", ()))
                        )
                    )
                    if provenance["engine"] == "native-rounding-repair":
                        from pcb.net_routing.rounding import verify_candidate

                        rounding_proof = verify_candidate(
                            snapshot.original,
                            candidate,
                            original_board,
                            candidate_board,
                            eligible,
                        )
                    else:
                        from pcb.net_routing.staircase_repair import verify_candidate

                        staircase_proof = verify_candidate(
                            snapshot.original,
                            candidate,
                            original_board,
                            candidate_board,
                            eligible,
                        )
                improvement = WorkingQualification.working_improvement(
                    baseline,
                    checked,
                    before_copper,
                    after_copper,
                    provenance,
                    rounding_proof=rounding_proof,
                    staircase_proof=staircase_proof,
                )
                if (
                    before["exclusions"] != after["exclusions"]
                    or after["errors"] > before["errors"]
                ):
                    raise RuntimeError(
                        "The preview changed exclusions or introduced DRC errors"
                    )
                run_native(
                    _verify_resume_connectivity, snapshot.directory, snapshot.original
                )
                critical = tuple(baseline["reference_copper"]["high_speed_nets"])
                deferred = set(critical) - pairs
                if Counter(
                    item for item in before_copper if item.net in deferred
                ) != Counter(item for item in after_copper if item.net in deferred):
                    raise RuntimeError(
                        "The preview changed a deferred USB or Ethernet net"
                    )
                progress("Comparing sampled high-speed reference copper")
                reference = run_native(
                    _verify_cumulative_reference_native,
                    prior,
                    snapshot.board_path,
                    critical,
                )
                if reference["status"] == "degraded":
                    raise RuntimeError("The preview degraded sampled reference copper")
                _check_sources(
                    snapshot, project, assets, inputs, policy_path, policy_hash
                )
                if source_state.read_bytes() != state_bytes or (
                    source_state != state_path and state_path.exists()
                ):
                    raise RuntimeError("The preview changed while checking")
                dependencies = dict(snapshot.fingerprints)
                for name in ("POWER_LOAD_BUDGET.csv", "STACKUP_CURRENT.json"):
                    path = data_path(project, name)
                    if path.is_file():
                        dependencies[path.resolve()] = sha(path)
                dependencies[policy_path.resolve()] = policy_hash
                guard = BoardSaveGuard(
                    board_path,
                    tuple(dependencies.items()),
                    editor.verify_unchanged if editor else None,
                )
                guard.verify_unchanged()
                guard.verify_editor_unlocked()
                tools = dict(snapshot.tool_hashes)
                expected_source = snapshot.original
                moved = moved_parts(expected_source, candidate)
                if not apply:
                    return {
                        "status": "dry_run_passed",
                        "improvement": improvement,
                        "saved_opens": before["open_connections"],
                        "preview_opens": after["open_connections"],
                        "saved_warnings": before["warnings"],
                        "preview_warnings": after["warnings"],
                        "moved_parts": moved,
                    }
                backup = ApplyHistory(state_path.parent / "preimages").keep(
                    "apply",
                    board_path.name,
                    expected_source,
                    candidate,
                    run_id=run_id,
                    run=state,
                    run_written_s=source_state.stat().st_mtime,
                )
                _check_sources(
                    snapshot, project, assets, inputs, policy_path, policy_hash
                )
                if source_state.read_bytes() != state_bytes or (
                    source_state != state_path and state_path.exists()
                ):
                    raise RuntimeError("The preview changed before saving")
            if Snapshot.tools() != tools:
                raise RuntimeError("Routing tools changed before saving")
            WorkingSave.replace_board(guard, candidate, backup)
            record_error = None
            try:
                rebound_inputs = dict(inputs)
                rebound_inputs[board_path.name] = sha(board_path)
                rebound = SavedPreview.saved_state(
                    state,
                    candidate,
                    rebound_inputs,
                    tools,
                    policy_hash,
                    checked,
                    policy,
                )
                if source_state.read_bytes() != state_bytes:
                    raise RuntimeError("the record changed during saving")
                _save(state_path, rebound)
            except (OSError, RuntimeError, ValueError) as error:
                # The board is saved, so this must not read as a failed Apply.
                record_error = (
                    "The record of this run could not be updated: "
                    f"{getattr(error, 'strerror', None) or error}. "
                    "To route further, start a new preview."
                )
            shown = None if editor is None else editor.show()
            return {
                "status": "saved_work_in_progress",
                "improvement": improvement,
                "saved_opens": before["open_connections"],
                "preview_opens": after["open_connections"],
                "saved_warnings": before["warnings"],
                "preview_warnings": after["warnings"],
                "moved_parts": moved,
                "preimage": str(backup),
                "shown_in_kicad": shown,
                "record_error": record_error,
            }


save_working = WorkingSave()


class SavedPreview:
    """Rebinds a preview run's state to a saved board without writing a design file."""

    @staticmethod
    def saved_state(
        state: dict,
        board: bytes,
        inputs: dict,
        tools: dict,
        policy_hash: str,
        checked: dict,
        policy: dict | None = None,
        *,
        allow_rule_changes: bool = False,
    ) -> dict:
        """Rebind a preview state to the exact board that was saved.

        Inputs:
            state: The preview run state.
            board: Bytes of the saved board.
            inputs, tools, policy_hash: Source hashes, tool hashes and policy hash bound
                into the checkpoint.
            checked: Native checks measured on the saved board.
            policy: When given, the work plan is recompiled from the checked board.
            allow_rule_changes: Accept an intentionally updated rule file.
        Outputs:
            A copy of the state with the rebound checkpoint, equal saved and preview open
            counts, reset sweep counters and, with a policy, the new queue, turns and
            reference.
            Raises RuntimeError when the native open count differs from the preview's.
        """
        result = dict(state)
        result["checkpoint"] = rebind_exact_saved_checkpoint(
            state["checkpoint"],
            board,
            inputs,
            tools,
            policy_hash,
            allow_rule_changes=allow_rule_changes,
        )
        opens = checked["drc"]["open_connections"]
        if opens != state["best_preview_opens"]:
            raise RuntimeError(
                "Saved-preview adoption has a different native open count"
            )
        result.update(
            saved_board_opens=opens,
            best_preview_opens=opens,
            failed_sweeps=0,
            sweep_start_opens=opens,
            attempted_board_sha256=result["checkpoint"]["candidate_sha256"],
            last_saved_utc=datetime.now(timezone.utc).isoformat(),
        )
        if policy is not None:
            from pcb.net_routing.controller import conflict_policy, make_work_plan
            from pcb.net_routing.recovery import RecoveryPolicy
            from pcb.net_routing.take_back import TakeBackTurns

            # The run knows more than the saved board about the pairs that are open, but
            # other rules can open the way for one without tracks.
            tried = {
                frozenset(pair["nets"]): pair
                for pair in state.get("coupled_pairs", ())
                if pair["legs"] or not allow_rule_changes
            }
            pairs = [
                remeasured_pair(tried.get(frozenset(pair["nets"]), pair), pair)
                for pair in checked["coupled_pairs"]
            ]
            single = bool(state.get("single_net_search"))
            plan = make_work_plan(
                checked,
                conflict_policy(policy, checked["drc"], pairs),
                workers=2,
                max_batch_nets=1 if single else 3,
            )
            result.update(
                take_back=TakeBackTurns.begin(
                    single, RecoveryPolicy.from_config(policy.get("recovery"))
                ),
                queue=plan["rounds"],
                island_counts=plan["island_counts"],
                blocked_nets=plan["blocked_nets"],
                coupled_pairs=pairs,
                rules_left_to_kicad=checked["rules_left_to_kicad"],
                reference=checked["reference_copper"],
            )
            result.pop("attempted_searches", None)
        return result

    @staticmethod
    def adopt_saved(
        project: Path, run_id: str, *, progress=print, allow_rule_changes: bool = False
    ) -> dict:
        """Recheck and rebind a current checkpoint without writing a design file.

        Inputs:
            project: Project directory.
            run_id: Preview run to adopt.
            progress: Callable that receives status messages.
            allow_rule_changes: Accept an intentionally updated rule file.
        Outputs:
            A dictionary with status saved_preview_adopted and the saved and preview open
            and warning counts. Raises RuntimeError when the checkpoint no longer matches
            the saved board or the preview changed during adoption.
        """
        project = project.resolve()
        assets = asset_root(project)
        run_id = _run_id(run_id)
        path = results_path(project, "autoroute") / f"{run_id}.json"
        source_state = stored_result(project, "autoroute", f"{run_id}.json")
        policy_path = config_path(project, "autopcb.json")
        policy, policy_hash = read_config(policy_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with (
            _exclusive(path.parent / "active.lock"),
            Snapshot(native_path(project, ".kicad_pcb")) as snapshot,
        ):
            original = source_state.read_bytes()
            state = json.loads(original)
            inputs = _source_hashes(snapshot, project, assets)
            rebind_exact_saved_checkpoint(
                state["checkpoint"],
                snapshot.original,
                inputs,
                snapshot.tool_hashes,
                policy_hash,
                allow_rule_changes=allow_rule_changes,
            )
            if allow_rule_changes:
                progress(
                    "Revalidating the exact saved PCB under the intentionally updated custom rules"
                )
            progress(
                "Rechecking the exact saved preview before continuing the current run"
            )
            checked = run_native(prepare_project, project)
            revised = SavedPreview.saved_state(
                state,
                snapshot.original,
                inputs,
                snapshot.tool_hashes,
                policy_hash,
                checked,
                policy,
                allow_rule_changes=allow_rule_changes,
            )
            if allow_rule_changes:
                revised["rule_update"] = {
                    "native_rechecked": True,
                    "manufacturing_approved": False,
                    "rules": inputs[native_path(project, ".kicad_dru").name],
                }
            snapshot.check()
            if source_state.read_bytes() != original or (
                source_state != path and path.exists()
            ):
                raise RuntimeError(
                    "The current preview changed during saved-source adoption"
                )
            _save(path, revised)
            count = checked["drc"]
            return {
                "status": "saved_preview_adopted",
                "saved_opens": count["open_connections"],
                "preview_opens": count["open_connections"],
                "saved_warnings": count["warnings"],
                "preview_warnings": count["warnings"],
            }


class WorkingSaveCommand:
    """Command line that saves or adopts a checked work-in-progress preview."""

    def __call__(self, argv: list[str] | None = None) -> int:
        """Save, dry-run or adopt a preview and print the outcome.

        Inputs:
            argv: Command-line arguments; the process arguments when None.
        Outputs:
            Exit status 0 after a result is printed, and 1 when an OSError, RuntimeError or
            ValueError stops it (the message goes to standard error).
        """
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--project", type=Path, required=True)
        parser.add_argument("--run", required=True)
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument(
            "--apply", action="store_true", help="save the checked work-in-progress PCB"
        )
        mode.add_argument(
            "--adopt-saved",
            action="store_true",
            help="continue only from the exact preview already saved to disk",
        )
        mode.add_argument(
            "--adopt-rules",
            action="store_true",
            help="recheck that exact saved preview after intentional custom-rule changes",
        )
        args = parser.parse_args(argv)
        try:
            with quiet_duplicate_image_handlers():

                def report(message):
                    """Print a status message immediately."""
                    print(message, flush=True)

                result = (
                    SavedPreview.adopt_saved(
                        args.project,
                        args.run,
                        progress=report,
                        allow_rule_changes=args.adopt_rules,
                    )
                    if args.adopt_saved or args.adopt_rules
                    else save_working(
                        args.project, args.run, apply=args.apply, progress=report
                    )
                )
            print(
                f"Result: {result['status']}; {result['saved_opens']} -> {result['preview_opens']} opens; "
                f"{result['saved_warnings']} -> {result['preview_warnings']} warnings",
                flush=True,
            )
            if "preimage" in result:
                print("The board before this save:", result["preimage"], flush=True)
            if result.get("record_error"):
                print(result["record_error"], flush=True)
            if result.get("shown_in_kicad") is False:
                print(
                    "Choose File > Revert in KiCad now: its window still shows the old "
                    "board, and saving there would put it back.",
                    flush=True,
                )
            print(
                "Electrical, high-speed and manufacturing qualification remain incomplete.",
                flush=True,
            )
            return 0
        except (OSError, RuntimeError, ValueError) as error:
            print(f"Working save stopped: {error}", file=sys.stderr)
            return 1


main = WorkingSaveCommand()


if __name__ == "__main__":
    raise SystemExit(main())
