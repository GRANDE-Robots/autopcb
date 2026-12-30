"""native_preview.py: the planning, searching and checking steps of a preview that
run in native worker processes.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import concurrent.futures
import multiprocessing
from contextlib import ExitStack
from dataclasses import asdict
from pathlib import Path
import pcbnew
from core.compat import strict_zip
from core.kicad_campaign import CampaignPlanner
from core.project import native_path
from pcb.net_routing.batch import _search
from pcb.net_routing.batch import preview_round
from pcb.net_routing.controller import make_work_plan
from pcb.net_routing.inventory import inventory_board
from pcb.net_routing.isolation import end_with_parent
from pcb.net_routing.isolation import run_native
from pcb.net_routing.native import Snapshot
from pcb.net_routing.native import sha
from pcb.net_routing.pair_leg import PairBlocked
from pcb.net_routing.pair_tree import PairOutOfTime
from pcb.net_routing.pair_tree import pair_search
from pcb.net_routing.preview_judge import PreviewJudge
from pcb.net_routing.protection import unqualified_working_nets
from pcb.net_routing.reference import reference_report
from pcb.net_routing.reroute import compile_reroutes
from pcb.net_routing.scheduler import SearchWindow
from pcb.net_routing.scheduler import work_from_board
from pcb.net_routing.search_budget import apply_search_budget
from pcb.net_routing.steps import tell_step


class NativePreview:
    """Steps of the routing preview that run in a fresh native worker process.

    Each step takes plain data and a snapshot folder, loads KiCad boards itself and
    returns plain records, so a worker can be given the step by name.
    """

    @staticmethod
    def board(path: Path):
        """Load a board; raise RuntimeError when KiCad cannot load it."""
        board = pcbnew.LoadBoard(str(path))
        if board is None:
            raise RuntimeError("KiCad cannot load the private candidate")
        return board

    @staticmethod
    def replan(
        directory: Path,
        policy: dict,
        reference: dict,
        *,
        workers: int,
        single: bool,
        offset: int,
    ) -> dict:
        """Plan fresh work for the board in a snapshot folder.

        Inputs:
            directory: Snapshot folder.
            policy: Routing policy.
            reference: Reference-copper report of the board.
            workers: One or two parallel searches.
            single: Plan one net per batch.
            offset: Checkpoint offset for the new requests.
        Outputs:
            The work plan.
        """
        return make_work_plan(
            NativePreview._preparation(directory, policy, reference),
            policy,
            workers=workers,
            max_batch_nets=1 if single else 3,
            checkpoint_offset=offset,
        )

    @staticmethod
    def _preparation(directory: Path, policy: dict, reference: dict) -> dict:
        """What the work plan needs to know about the board in a snapshot folder.

        Inputs: as for ``replan``.
        """
        board = NativePreview.board(native_path(directory, ".kicad_pcb"))
        work = work_from_board(
            board,
            inventory_board(board),
            policy.get("priorities", {}),
            margin_mm=policy.get("search_margin_mm") or 8.0,
        )
        box = board.GetBoardEdgesBoundingBox()
        bounds = [
            box.GetX() / 1e6,
            box.GetY() / 1e6,
            box.GetRight() / 1e6,
            box.GetBottom() / 1e6,
        ]
        return {
            "work": asdict(work),
            "reference_copper": reference,
            "unqualified_nets": sorted(
                unqualified_working_nets(board, tuple(policy.get("exclude_nets", ())))
            ),
            "board_bounds_mm": bounds,
        }

    @staticmethod
    def preview_pair(
        directory: Path,
        policy: dict,
        reference: dict,
        pair: dict,
        *,
        workers: int,
        critical_nets: tuple[str, ...],
        limits: dict,
        seconds: float | None,
    ) -> dict:
        """Draw a coupled pair, or join the pads that its legs leave open, and check it.

        Inputs:
            directory: Snapshot folder.
            policy: Routing policy.
            reference: Reference-copper report of the board.
            pair: Record of the pair.
            workers: One or two parallel searches.
            critical_nets: High-speed nets.
            limits, seconds: As for ``SearchBudget``.
        Outputs:
            A preview round, with the ``legs`` of the pair when it draws them and the
            parts ``unreached`` by them.
        """
        request = make_work_plan.pair(
            NativePreview._preparation(directory, policy, reference), policy, pair
        )
        apply_search_budget([request], limits, seconds)
        if pair["legs"]:
            return NativePreview.preview_round(
                directory, [request], workers, critical_nets
            )
        try:
            drawn = pair_search(native_path(directory, ".kicad_pcb"), pair, request)
        except PairBlocked as error:
            limits = ["seconds"] if isinstance(error, PairOutOfTime) else []
            return NativePreview.no_pair("pair_blocked", str(error), limits)
        result = NativePreview.preview_round(
            directory, [request], workers, critical_nets, precomputed=[drawn]
        )
        return {**result, **{key: drawn[key] for key in ("legs", "unreached")}}

    @staticmethod
    def no_pair(status: str, reason: str, limits_hit: list[str]) -> dict:
        """The result of a round that could not draw a pair.

        Inputs:
            status, reason, limits_hit: as in the attempts of other rounds.
        """
        search = {"limits_hit": limits_hit}
        return {
            "status": "no_candidate_found",
            "attempts": [{"status": status, "reason": reason, "search": search}],
        }

    @staticmethod
    def reroutes(
        directory: Path, request: dict, policy: dict, critical_nets: tuple[str, ...]
    ) -> dict:
        """Compile rip-up and move requests for a recovery target.

        Inputs:
            directory: Snapshot folder.
            request: Stage-four request for the target net.
            policy: Routing policy.
            critical_nets: High-speed nets, protected together with the unqualified
                nets.
        Outputs:
            The compiled candidates, requests and blockers.
        """
        board = NativePreview.board(native_path(directory, ".kicad_pcb"))
        protected = set(critical_nets) | unqualified_working_nets(
            board, tuple(policy.get("exclude_nets", ()))
        )
        return compile_reroutes(
            board,
            request,
            policy,
            tuple(sorted(protected)),
            reference_nets=critical_nets,
        )

    @staticmethod
    def preview_round(
        directory: Path,
        requests: list[dict],
        workers: int,
        critical_nets: tuple[str, ...],
        *,
        precomputed: list[dict] | None = None,
    ) -> dict:
        """Bound native board lifetimes to one search/validation transaction."""
        source = native_path(directory, ".kicad_pcb")
        result = preview_round(
            directory, requests, workers=workers, precomputed=precomputed
        )
        if result["status"] == "validated_preview":
            style = result["validation"].get("new_style_issues")
            if not isinstance(style, list):
                raise RuntimeError("Native preview did not report routing style checks")
            plan = CampaignPlanner(directory).plan("pcb", result["changes"])
            if (
                plan.result_sha256 != result["candidate_sha256"]
                or sha(source) != result["source_sha256"]
            ):
                raise RuntimeError("Preview no longer matches the validated board")
            candidate = directory / "candidate.kicad_pcb"
            candidate.write_bytes(plan.after)
            board = NativePreview.board(candidate)
            result["new_style_issues"] = tuple(style)
            result["candidate_reference"] = reference_report(board, set(critical_nets))
            from review.geometry_metrics import measure_board

            result["candidate_geometry"] = asdict(measure_board(board))
        return result

    @staticmethod
    def search_alternatives(
        directory: Path, requests: list[dict], workers: int
    ) -> list[dict]:
        """Search concurrently; workers exit before any native DRC begins."""
        if not requests or workers not in {1, 2} or len(requests) > workers:
            raise ValueError(
                "Alternative previews need one request per available worker"
            )
        arguments = [(str(directory), request) for request in requests]
        if len(arguments) == 1:
            return [_search(arguments[0])]
        # Two searches would tell unrelated numbers in turn, so this process tells.
        tell_step("search", total=len(arguments))
        # One fresh process per search: KiCad's SWIG board wrappers can retain
        # native allocations between loads.
        context = multiprocessing.get_context("spawn")
        with ExitStack() as stack:
            futures = [
                stack.enter_context(
                    concurrent.futures.ProcessPoolExecutor(
                        max_workers=1, mp_context=context, initializer=end_with_parent
                    )
                ).submit(_search, argument)
                for argument in arguments
            ]
            return [future.result() for future in futures]

    @staticmethod
    def validate_alternative(
        directory: Path, request: dict, result: dict, critical_nets: tuple[str, ...]
    ) -> dict:
        """Validate one searched alternative on a fresh snapshot and return its preview
        round."""
        with Snapshot(native_path(directory, ".kicad_pcb")) as snapshot:
            return NativePreview.preview_round(
                snapshot.directory, [request], 1, critical_nets, precomputed=[result]
            )

    @staticmethod
    def validate_searches(
        directory: Path,
        requests: list[dict],
        searches: list[dict],
        critical_nets: tuple[str, ...],
    ) -> list[dict]:
        """Validate competing proposals independently in fresh native processes."""
        results = []
        for request, search in strict_zip(requests, searches):
            if search.get("status") == "geometric_candidate_only":
                results.append(
                    run_native(
                        NativePreview.validate_alternative,
                        directory,
                        request,
                        search,
                        critical_nets,
                    )
                )
            else:
                results.append(
                    {
                        "status": "no_candidate_found",
                        "attempts": [search],
                        "reason": "No sampled candidate; feasibility remains unknown.",
                    }
                )
        return results

    @staticmethod
    def preview_alternatives(
        directory: Path,
        requests: list[dict],
        workers: int,
        critical_nets: tuple[str, ...],
    ) -> list[dict]:
        """Run parallel searches, then validate each proposal in a fresh process."""
        searches = NativePreview.search_alternatives(directory, requests, workers)
        return NativePreview.validate_searches(
            directory, requests, searches, critical_nets
        )

    @staticmethod
    def preview_ordinary(
        directory: Path,
        requests: list[dict],
        workers: int,
        critical_nets: tuple[str, ...],
        previous_opens: int,
    ) -> dict:
        """Combine independent successes when one native validation accepts them."""
        searches = NativePreview.search_alternatives(directory, requests, workers)
        windows = [tuple(request["shared"]["bounds_mm"]) for request in requests]
        can_combine = (
            len(requests) == 2
            and all(
                item.get("status") == "geometric_candidate_only" for item in searches
            )
            and not SearchWindow.overlaps(windows[0], windows[1])
        )
        if can_combine:
            combined = NativePreview.preview_round(
                directory, requests, workers, critical_nets, precomputed=searches
            )
            validation = combined.get("validation", {})
            opens = validation.get("candidate_unconnected")
            if (
                combined.get("status") == "validated_preview"
                and combined.get("new_style_issues") in ((), [])
                and validation.get("status") == "no_new_drc_violations"
                and validation.get("schematic_parity_checked") is True
                and isinstance(opens, int)
                and not isinstance(opens, bool)
                and opens >= 0
                and PreviewJudge.is_improvement(
                    previous_opens,
                    opens,
                    validation.get("reference_comparison", {}),
                )
            ):
                return {
                    "result": combined,
                    "combined": True,
                    "alternatives": [],
                    "selected_index": None,
                }
        alternatives = NativePreview.validate_searches(
            directory, requests, searches, critical_nets
        )
        selected = PreviewJudge.select_alternative(alternatives, previous_opens)
        index = next(i for i, item in enumerate(alternatives) if item is selected)
        return {
            "result": {
                **selected,
                "attempts": [
                    attempt
                    for item in alternatives
                    for attempt in item.get("attempts", [])
                ],
            },
            "combined": False,
            "alternatives": alternatives,
            "selected_index": index,
        }


class Replan:
    """Plans fresh work for a snapshot in a native worker process."""

    def __call__(
        self,
        snapshot: Snapshot,
        policy: dict,
        reference: dict,
        *,
        workers: int,
        single: bool,
        offset: int = 0,
    ) -> dict:
        """Plan fresh work for a snapshot's board in a native worker process.

        Inputs:
            snapshot: Private snapshot of the board.
            policy: Routing policy.
            reference: Reference-copper report of the board.
            workers: One or two parallel searches.
            single: Plan one net per batch.
            offset: Checkpoint offset for the new requests.
        Outputs:
            The work plan.
        """
        return run_native(
            NativePreview.replan,
            snapshot.directory,
            policy,
            reference,
            workers=workers,
            single=single,
            offset=offset,
        )


_replan = Replan()
