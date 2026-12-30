"""branch_checks.py: native steps on a branch of the board: its reference-copper
repairs and checks, the board of a validated preview and its measurements.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import tempfile
from dataclasses import asdict
from pathlib import Path
from core.kicad_campaign import CampaignPlanner
from core.project import native_path
from pcb.net_routing.native import Snapshot
from pcb.net_routing.native import sha
from pcb.net_routing.native_preview import NativePreview
from pcb.net_routing.reference_repair import compile_reference_repairs


class ReferenceRepairInsertion:
    """Adds reference-copper repair rounds to a work plan."""

    def __call__(self, plan: dict, repairs: dict) -> None:
        """Close unfinished connections before revisiting existing reference gaps.

        New reference damage remains an independent rejection at every stage.
        Existing gaps stay in the queue and remain completion blockers.
        """
        plan["rounds"].extend(repairs["rounds"])
        plan["island_counts"].update(repairs["island_counts"])


insert_reference_repairs = ReferenceRepairInsertion()


class ReferenceRepairs:
    """Compiles reference-copper repairs in a native worker process."""

    def __call__(
        self, directory: Path, reference: dict, policy: dict, workers: int
    ) -> dict:
        """Compile repairs for the reference copper of the snapshot's board.

        Inputs:
            directory: Snapshot folder.
            reference: Reference-copper report.
            policy: Routing policy.
            workers: One or two parallel searches.
        Outputs:
            The repair plan with its rounds and blockers.
        """
        return compile_reference_repairs(
            NativePreview.board(native_path(directory, ".kicad_pcb")),
            reference,
            policy,
            workers=workers,
        )


_reference_repairs_native = ReferenceRepairs()


class CumulativeReferenceCheck:
    """Compares reference copper across a two-step branch of the board."""

    def __call__(
        self, original: Path, candidate: Path, critical_nets: tuple[str, ...]
    ) -> dict:
        """Compare the entire two-step branch, including independently refilled
        zones."""
        from pcb.net_routing.native import load_board
        from pcb.net_routing.reference import compare_reference, sample_reference

        # A prior/checkpoint PCB often has a different stem. Refilling it in place
        # would silently use defaults instead of the candidate's .kicad_pro/.dru,
        # inventing a return-copper regression even for unchanged physical copper.
        project = next(
            (
                path
                for path in (
                    candidate.with_suffix(".kicad_pro"),
                    native_path(candidate.parent, ".kicad_pro"),
                    original.with_suffix(".kicad_pro"),
                    native_path(original.parent, ".kicad_pro"),
                )
                if path.is_file()
            ),
            None,
        )
        rules = project.with_suffix(".kicad_dru") if project else None
        context = {}
        if project is not None:
            context[".kicad_pro"] = project.read_bytes()
        if rules is not None and rules.is_file():
            context[".kicad_dru"] = rules.read_bytes()
        with tempfile.TemporaryDirectory(prefix="autopcb-reference-context-") as folder:
            boards = []
            for name, source in (("before", original), ("after", candidate)):
                directory = Path(folder) / name
                directory.mkdir()
                target = native_path(directory, ".kicad_pcb")
                target.write_bytes(source.read_bytes())
                for suffix, data in context.items():
                    target.with_suffix(suffix).write_bytes(data)
                boards.append(load_board(target, refill_zones=True))
            return asdict(
                compare_reference(
                    *(
                        sample_reference(board, set(critical_nets), project=project)
                        for board in boards
                    )
                )
            )


_verify_cumulative_reference_native = CumulativeReferenceCheck()


class ValidatedBoard:
    """Builds the board of a validated preview."""

    def __call__(self, snapshot: Snapshot, result: dict) -> bytes:
        """Apply a preview's changes to the board of its snapshot.

        Raises RuntimeError when either differs from what was validated.
        """
        plan = CampaignPlanner(snapshot.directory).plan("pcb", result["changes"])
        if (
            plan.result_sha256 != result["candidate_sha256"]
            or sha(snapshot.board_path) != result["source_sha256"]
        ):
            raise RuntimeError("Preview no longer matches the validated board")
        return plan.after


_validated_board = ValidatedBoard()


class BranchMeasurements:
    """Lists what a run records of a branch that was checked as a whole."""

    def __call__(self, verified: dict, comparison: dict) -> dict:
        """Collect the measurements of a branch.

        Inputs:
            verified: Native preparation of the branch.
            comparison: Its reference copper against that of the retained preview.
        Outputs:
            The fields of a preview result that ``SearchRound.accept`` reads.
        """
        native = verified["drc"]
        return {
            "candidate_reference": verified["reference_copper"],
            "candidate_geometry": verified["geometry"],
            "validation": {
                "candidate_unconnected": native["open_connections"],
                "candidate_open_items": native["open_items"],
                "candidate_errors": native["errors"],
                "candidate_warnings": native["warnings"],
                "candidate_schematic_parity": native["parity_findings"],
                "reference_comparison": comparison,
            },
        }


_branch_measurements = BranchMeasurements()
