"""autoroute_cli.py: prepare, preview and inspect board-wide AutoPCB runs.

Searches run on private copies and leave the saved board unchanged. `autopcb apply`
saves a preview to the board, and `autopcb verify` checks the saved board.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import argparse
from pathlib import Path

from core.console import Console, ProgressHeartbeat, add_output_arguments
from core.pcb_io import quiet_duplicate_image_handlers
from pcb.net_routing.presentation import (
    RoutingDisplay,
    show_preparation,
    show_run,
)
from pcb.net_routing.prepare import prepare_project
from pcb.net_routing.run_status import read_status
from pcb.net_routing.runner import run_project
from pcb.net_routing.resources import limit_resources


class AutorouteCommand:
    """Command line that prepares, previews and inspects board-wide AutoPCB runs."""

    @staticmethod
    def _parser() -> argparse.ArgumentParser:
        """Build the parser with the prepare, run and status commands."""
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--project", type=Path, required=True)
        commands = parser.add_subparsers(dest="command", required=True)
        prepare = commands.add_parser(
            "prepare", help="inventory and check every saved-board net"
        )
        run = commands.add_parser(
            "run", help="run resumable, nonpublishing routing previews"
        )
        reuse = run.add_mutually_exclusive_group()
        reuse.add_argument("--resume", help="resume a source-matched run ID")
        reuse.add_argument(
            "--renew",
            help="recheck a preview after code updates and rebuild its queue in a new run",
        )
        run.add_argument(
            "--max-rounds",
            type=int,
            help="pause after this many search rounds; 0 initializes without searching",
        )
        run.add_argument(
            "--seconds-per-batch", type=float, help="override the per-batch search time"
        )
        run.add_argument(
            "--previous-board",
            type=Path,
            help="preimage for an explicitly renewed layer-annotation-only change",
        )
        run.add_argument(
            "--previous-policy",
            type=Path,
            help="preimage for an explicitly renewed soft layer-cost change",
        )
        run.add_argument("--workers", type=int, default=2, choices=(1, 2))
        run.add_argument(
            "--single-net-search",
            action="store_true",
            help="search one net per worker to avoid dividing its time across a group",
        )
        run.add_argument(
            "--keep-placement",
            action="store_true",
            help="preserve every footprint and exclude placement moves from recovery",
        )
        run.add_argument(
            "--search-cells", type=int, help="runtime grid-cell budget, at most 8000000"
        )
        run.add_argument(
            "--search-expansions",
            type=int,
            help="runtime path-expansion budget, at most 2000000",
        )
        run.add_argument(
            "--search-grid-mm",
            type=float,
            help="runtime grid ceiling from 0.025 to 0.5 mm; finer recovery grids are preserved",
        )
        run.add_argument(
            "--search-heuristic-weight",
            type=float,
            help="search greediness from 1 to 20; actual routing costs and hard rules stay unchanged",
        )
        run.add_argument(
            "--memory-gib",
            type=float,
            help="explicit aggregate memory budget, up to 6 GiB; default: half available RAM",
        )
        run.add_argument(
            "--wait-for-memory",
            type=float,
            default=0,
            help="wait at most this many seconds for the launch memory budget",
        )
        status = commands.add_parser("status", help="show a saved preview run")
        status.add_argument("--run", required=True, dest="run_id")
        for command in (prepare, run, status):
            add_output_arguments(command, full_alias=True)
        return parser

    @staticmethod
    def _run(args, console: Console, display: RoutingDisplay) -> int:
        """Run resumable routing previews under the resource limits and show the result.

        Inputs:
            args: Parsed run arguments.
            console: Console that prints the result.
            display: Progress display.
        Outputs:
            Exit status 0 when the run paused or found zero opens, otherwise 2.
        """
        with (
            ProgressHeartbeat(display),
            limit_resources(
                memory_gib=args.memory_gib,
                wait_seconds=args.wait_for_memory,
                progress=display,
            ) as resource_limits,
        ):
            display({"event": "resources", **resource_limits, "workers": args.workers})
            result = run_project(
                args.project,
                resume=args.resume,
                renew=args.renew,
                max_rounds=args.max_rounds,
                workers=args.workers,
                seconds_per_batch=args.seconds_per_batch,
                progress=display,
                resource_limits=resource_limits,
                previous_board=args.previous_board,
                previous_policy=args.previous_policy,
                single_net_search=args.single_net_search,
                keep_placement=args.keep_placement,
                search_cells=args.search_cells,
                search_expansions=args.search_expansions,
                search_step_mm=args.search_grid_mm,
                search_heuristic_weight=args.search_heuristic_weight,
            )
            console.result(result, show_run)
            return 0 if result["status"] in {"paused", "preview_zero_opens"} else 2

    @quiet_duplicate_image_handlers()
    def __call__(self, argv: list[str] | None = None) -> int:
        """Parse the command line and run the chosen board-wide action.

        Inputs:
            argv: Command-line arguments; the process arguments when None.
        Outputs:
            Exit status 0 on success, and 2 for a failed run or an OSError, ValueError,
            RuntimeError or MemoryError (reported through the console).
        """
        args = AutorouteCommand._parser().parse_args(argv)
        console = Console(json_mode=args.json, verbose=args.verbose)
        display = RoutingDisplay(console)
        try:
            if args.command == "status":
                console.result(read_status(args.project, args.run_id), show_run)
                return 0
            if args.command == "run":
                return AutorouteCommand._run(args, console, display)
            with ProgressHeartbeat(display):
                report = prepare_project(args.project, progress=display)
            console.result(report, show_preparation)
            return 0
        except (OSError, ValueError, RuntimeError, MemoryError) as error:
            console.error(error)
            return 2


main = AutorouteCommand()


if __name__ == "__main__":
    raise SystemExit(main())
