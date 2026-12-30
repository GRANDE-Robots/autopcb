"""repair.py: run one checked width repair of a project and save it on request.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import json
import math
from collections import Counter
from datetime import datetime
from datetime import timezone
from pathlib import Path
from core.compat import file_sha256
from core.paths import asset_root
from core.project import native_path
from core.toolchain import kicad_cli
from pcb.widths.batches import WidthBatches
from pcb.widths.detours import DetourSearch
from pcb.widths.findings import DrcFindings
from pcb.widths.inputs import RepairInputs
from pcb.widths.trials import TrialChecks


class WidthRepair(RepairInputs, TrialChecks, DetourSearch):
    """One checked width repair of a project.

    Inputs:
        project: Folder of the KiCad project.
        apply: Save the checked board when True; only preview it when False.
        max_checks: Most native trial checks, 1 to 512.
        reroute, coordinated, prune_covered, trim_terminal_ends, series, ground_stitch,
            shift: The repair mode; at most one may be set.
        same_layer_series: With ``series``, rebuild runs on their own layer.
        seconds_per_route: Search budget per route, in seconds, up to 60.
    """

    def __init__(
        self,
        project: Path,
        *,
        apply: bool = False,
        max_checks: int = 16,
        reroute: bool = False,
        seconds_per_route: float = 5,
        prune_covered: bool = False,
        coordinated: bool = False,
        series: bool = False,
        ground_stitch: bool = False,
        same_layer_series: bool = False,
        shift: bool = False,
        trim_terminal_ends: bool = False,
    ):
        """Validate the budget and mode.

        Inputs:
            project: Folder of the KiCad project.
            apply: Save the checked board when True.
            max_checks: Most native trial checks, 1 to 512.
            reroute, coordinated, prune_covered, trim_terminal_ends, series,
                ground_stitch, shift: The repair mode; at most one may be set.
            same_layer_series: With ``series``, rebuild runs on their own layer.
            seconds_per_route: Search budget per route, in seconds; above 0 and up to
                60.
        Outputs:
            None. Raises ValueError for a flag that is not a bool, more than one mode,
            ``same_layer_series`` without ``series``, or a budget out of range.
        """
        modes = (
            reroute,
            prune_covered,
            coordinated,
            series,
            ground_stitch,
            shift,
            trim_terminal_ends,
        )
        if (
            any(
                not isinstance(flag, bool)
                for flag in (apply, same_layer_series, *modes)
            )
            or (same_layer_series and not series)
            or sum(modes) > 1
            or not 1 <= max_checks <= 512
            or not math.isfinite(seconds_per_route)
            or not 0 < seconds_per_route <= 60
        ):
            raise ValueError("Invalid width-repair budget")
        self.project = project.resolve()
        self.apply = apply
        self.max_checks = max_checks
        self.reroute = reroute
        self.seconds_per_route = seconds_per_route
        self.prune_covered = prune_covered
        self.coordinated = coordinated
        self.series = series
        self.ground_stitch = ground_stitch
        self.same_layer_series = same_layer_series
        self.shift = shift
        self.trim_terminal_ends = trim_terminal_ends
        self.removes_copper = prune_covered or trim_terminal_ends
        self.detours = reroute or coordinated or series or shift
        self.spatial_change = self.detours or self.removes_copper or ground_stitch
        self.ground_stitches = 0
        self.reference = None
        self.moving_nets = set()
        self.routed_candidate = None
        self.rejection_counts = Counter()

    @staticmethod
    def announce(text: str) -> None:
        """Print progress text immediately."""
        print(text, flush=True)

    @staticmethod
    def write(path, content) -> bool:
        """Write bytes to a file and report success to the save guard.

        Inputs:
            path: Target file.
            content: Bytes to write.
        Outputs:
            True.
        """
        Path(path).write_bytes(content)
        return True

    def mode(self) -> str:
        """Name the repair mode for the report."""
        return (
            "coordinated"
            if self.coordinated
            else "covered_copper_removed"
            if self.prune_covered
            else "redundant_terminal_ends_removed"
            if self.trim_terminal_ends
            else "width_with_ground_stitch"
            if self.ground_stitch
            else "terminal_series"
            if self.same_layer_series
            else "series_relocated"
            if self.series
            else "shifted"
            if self.shift
            else "rerouted"
            if self.reroute
            else "width_only"
        )

    def report(self, targets: dict, deferred: set, final: dict) -> dict:
        """Build the report of a checked repair.

        Inputs:
            targets: The retained widths or uuids.
            deferred: Uuids not repaired.
            final: Final native DRC report.
        Outputs:
            The report with status ``preview_checked``, counts, blockers, the reference
            check and the check time in UTC.
        """
        return {
            "status": "preview_checked",
            "changed_tracks": len(targets),
            "mode": self.mode(),
            "ground_stitches": self.ground_stitches,
            "blockers": dict(self.rejection_counts),
            "width_errors_before": len(self.minima),
            "width_errors_after": len(DrcFindings.required_widths(final)),
            "deferred_tracks": len(deferred),
            "open_connections": len(final["unconnected_items"]),
            "deferred_uuids": sorted(deferred),
            "reference": self.reference,
            "manufacturing_approved": False,
            "checked_utc": datetime.now(timezone.utc).isoformat(),
        }

    def save_journal(self, report: dict, tools: dict) -> None:
        """Record the pre-save checkpoint before the board is replaced.

        Inputs:
            report: The checked report.
            tools: Fingerprints of the routing tools.
        Outputs:
            None. Writes ``working-save.json`` under the project's autoroute preimages.
        """
        from pcb.net_routing.controller import encode_checkpoint
        from pcb.net_routing.run_store import _save

        inputs = {
            path.relative_to(self.project).as_posix(): digest
            for path, digest in self.dependencies.items()
        }
        checkpoint = encode_checkpoint(
            self.snapshot.original,
            inputs,
            tools,
            self.dependencies[self.policy_path],
        )
        journal = {
            "kind": "pre_width_repair_save",
            "created_utc": report["checked_utc"],
            "manufacturing_approved": False,
            "board_before": checkpoint,
        }
        _save(
            self.assets / "results" / "autoroute" / "preimages" / "working-save.json",
            journal,
        )

    def run(self) -> dict:
        """Retain a source-bound batch only after independent native closing checks.

        Outputs:
            The report. ``status`` is ``obstructed`` when nothing could be repaired,
            ``preview_checked`` for a preview and ``saved_width_repairs`` after --apply,
            with the track counts, the native width errors before and after and the open
            connections. Raises ValueError when the branch policy claims electrical
            verification, and RuntimeError when a check fails, a protected item changes
            or the tools change before saving.
        """
        import pcbnew
        from pcb.net_routing.native import Snapshot
        from pcb.net_routing.run_store import _exclusive, _save

        project = self.project
        self.assets = assets = asset_root(project)
        self.policy_path = assets / "config" / "branch_widths.json"
        self.policy_bytes = self.policy_path.read_bytes()
        self.policy = json.loads(self.policy_bytes)
        if self.policy.get("electrically_verified") is not False:
            raise ValueError(
                "Width targets must retain their unqualified electrical status"
            )
        self.cli = kicad_cli()
        with _exclusive(assets / "results" / "autoroute" / "active.lock"):
            with Snapshot(native_path(project, ".kicad_pcb")) as snapshot:
                self.snapshot = snapshot
                self.inventory()
                self.read_board()
                self.select_targets()
                self.prepare_checks()
                if self.detours:
                    targets, deferred = self.search_detours()
                else:
                    targets, deferred = WidthBatches.select(
                        self.targets,
                        self.minima,
                        self.check,
                        max_checks=self.max_checks,
                        progress=self.announce,
                    )
                    if self.removes_copper or self.ground_stitch:
                        deferred = set(self.minima) - set(targets)
                if not targets:
                    return {
                        "status": "obstructed",
                        "changed_tracks": 0,
                        "deferred_tracks": len(deferred),
                        "blockers": dict(self.rejection_counts),
                    }
                final, candidate = self.verify_final(targets)
                report = self.report(targets, deferred, final)
                tools = dict(snapshot.tool_hashes)
                if self.apply:
                    self.save_journal(report, tools)
            if self.apply:
                if Snapshot.tools() != tools:
                    raise RuntimeError("Routing tools changed before saving")
                self.guard.save(
                    candidate, self.guard.source, self.write, pcbnew.LoadBoard
                )
                report["status"] = "saved_width_repairs"
                report["pcb_sha256"] = file_sha256(self.guard.source)
                _save(assets / "results" / "width_repair.json", report)
            return report
