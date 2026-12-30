"""width_repair.py: Repair track-width findings in checked batches of ordinary copper.

Native DRC lists the tracks narrower than the minimum width of their net. One mode per
run repairs them: widen in place, detour, shift sideways, relocate a series run, widen
with neighbours, remove copper that retained copper already covers, remove redundant
terminal tips, or widen and rejoin ground islands. A batch is kept only when, on a
private copy of the board, native DRC finds nothing new, protected design items,
branch-width proofs, routing style and reference copper are unchanged, and the saved
board is still the one that was checked. With --apply the checked board is saved.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import argparse
from pathlib import Path

from core.console import RefusalMessage
from core.paths import required_policy
from core.pcb_io import quiet_duplicate_image_handlers
from pcb.widths.repair import WidthRepair


class WidthRepairCommand:
    """Command-line entry that runs one checked width repair."""

    def __call__(self, argv=None) -> int:
        """Parse the command line, run the repair and print its report.

        Inputs:
            argv: Command-line arguments; the process arguments when None.
        Outputs:
            Exit status 0.
        """
        parser = self._parser()
        args = parser.parse_args(argv)
        required_policy(parser, args.project, "branch_widths.json")
        if args.ground_stitch:
            required_policy(parser, args.project, "autopcb.json")
        with quiet_duplicate_image_handlers():
            result = WidthRepair(
                args.project,
                apply=args.apply,
                max_checks=args.max_checks,
                reroute=args.reroute,
                seconds_per_route=args.seconds_per_route,
                prune_covered=args.prune_covered,
                coordinated=args.coordinated,
                series=args.series,
                ground_stitch=args.ground_stitch,
                same_layer_series=args.same_layer,
                shift=args.shift,
                trim_terminal_ends=args.trim_terminal_ends,
            ).run()
        self._print(result)
        return 0

    @staticmethod
    def _parser() -> argparse.ArgumentParser:
        """The command line of a width repair."""
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--project", required=True, type=Path)
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--max-checks", type=int, default=16)
        parser.add_argument(
            "--reroute",
            action="store_true",
            help="Try rule-aware detours instead of centerline widening",
        )
        parser.add_argument(
            "--coordinated",
            action="store_true",
            help="Widen traces while rerouting eligible obstructing neighbors on their existing layers",
        )
        parser.add_argument(
            "--prune-covered",
            action="store_true",
            help="Remove flagged segments fully covered by retained pads, tracks or freshly filled copper",
        )
        parser.add_argument(
            "--trim-terminal-ends",
            action="store_true",
            help="Remove tiny redundant tips where a proven sense branch already contacts its pad",
        )
        parser.add_argument(
            "--series",
            action="store_true",
            help="Widen complete via-terminated runs on eligible alternate layers",
        )
        parser.add_argument(
            "--same-layer",
            action="store_true",
            help="With --series, rebuild complete pad/via runs on their original layer",
        )
        parser.add_argument(
            "--ground-stitch",
            action="store_true",
            help="Widen unobstructed traces and rejoin any affected ground islands",
        )
        parser.add_argument(
            "--shift",
            action="store_true",
            help="Shift straight traces laterally while retaining all original copper contacts",
        )
        parser.add_argument("--seconds-per-route", type=float, default=5)
        return parser

    @staticmethod
    def _print(result: dict) -> None:
        """Print the outcome, counts and blockers of a repair report."""
        print("Width repair:", result["status"])
        for name in (
            "changed_tracks",
            "deferred_tracks",
            "width_errors_before",
            "width_errors_after",
            "open_connections",
            "ground_stitches",
        ):
            if name in result:
                print(f"  {name.replace('_', ' ')}: {result[name]}")
        if result.get("blockers"):
            print(
                "  Blockers:",
                ", ".join(
                    f"{name}={count}"
                    for name, count in sorted(result["blockers"].items())
                ),
            )
        print(
            "Normal-current targets; electrical, fault-energy and manufacturing qualification remain open."
        )


main = RefusalMessage("Width repair", WidthRepairCommand())


if __name__ == "__main__":
    raise SystemExit(main())
