"""inputs.py: measure the saved board and choose what a width repair targets.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import json
from core.compat import file_sha256
from core.paths import data_path
from core.pcb_io import BoardSaveGuard
from core.project import PROFILE_NAME
from core.project import ProjectProfile
from pcb.widths.coupled import CoupledWidening
from pcb.widths.covered import CoveredCopper
from pcb.widths.edit import WidthEdit
from pcb.widths.findings import DrcFindings


class RepairInputs:
    """What a width repair reads before its trials."""

    def inventory(self) -> None:
        """Fingerprint the inputs and measure the width findings of the saved board.

        Runs native DRC with refilled zones on the private board, then restores the
        original board bytes. Raises RuntimeError when the native save changes protected
        content.
        """
        import pcbnew
        from pcb.net_routing.protection import ProtectedState
        from pcb.net_routing.rules_check import check_rules
        from pcb.route_validation import _drc

        snapshot = self.snapshot
        self.dependencies = dict(snapshot.fingerprints)
        self.dependencies[self.policy_path] = file_sha256(self.policy_path)
        for name in ("POWER_LOAD_BUDGET.csv", "STACKUP_CURRENT.json"):
            path = data_path(self.project, name)
            if path.is_file():
                self.dependencies[path] = file_sha256(path)
        self.guard = BoardSaveGuard(snapshot.source, tuple(self.dependencies.items()))
        self.guard.verify_editor_unlocked()
        self.schematic = snapshot.source.with_suffix(".kicad_sch").read_bytes()
        self.protected = ProtectedState.capture(snapshot.original, self.schematic)
        print(
            "Inventorying all native width findings; saved board stays unchanged",
            flush=True,
        )
        check_rules(
            pcbnew.LoadBoard(str(snapshot.board_path)),
            snapshot.board_path.with_suffix(".kicad_dru"),
        )
        self.baseline = _drc(
            self.cli,
            snapshot.board_path,
            snapshot.directory / "before.json",
            save_refill=True,
            schematic_parity=True,
        )
        self.filled_baseline = snapshot.board_path.read_bytes()
        self.filled_board = (
            pcbnew.LoadBoard(str(snapshot.board_path)) if self.prune_covered else None
        )
        self.flash_baseline = (
            CoveredCopper.plated_flashes(self.filled_board)
            if self.prune_covered
            else None
        )
        self.protected.check_native_save(
            snapshot.board_path.read_bytes(), self.schematic
        )
        snapshot.board_path.write_bytes(snapshot.original)

    def read_board(self) -> None:
        """Load the private board and derive the targets.

        Reads the required widths, the compiled branch rules, the high-speed nets and
        the recommended widths. Raises RuntimeError when the branch proofs are stale, no
        high-speed classification exists or a high-speed track needs a width change.
        """
        from pcb.branch_widths import RuleText, WidthRules
        from pcb.net_routing.native import load_board
        from pcb.net_routing.reference import project_high_speed_nets

        snapshot = self.snapshot
        self.minima = DrcFindings.required_widths(self.baseline)
        self.board = board = load_board(snapshot.board_path)
        self.bound_rules, _ = WidthRules.compile(board, self.policy)
        rules = snapshot.board_path.with_suffix(".kicad_dru")
        saved_rules = rules.read_text(encoding="utf-8") if rules.is_file() else ""
        if RuleText.replace_managed(saved_rules, self.bound_rules) != saved_rules:
            raise RuntimeError(
                "Branch proofs are stale; run pcb branch-widths --apply first"
            )
        self.tracks = {track.m_Uuid.AsString(): track for track in board.GetTracks()}
        design = snapshot.board_path.with_suffix(".kicad_pro")
        self.critical = project_high_speed_nets(
            design, {str(net) for net in board.GetNetsByName() if str(net)}
        )
        if not self.critical and not ProjectProfile.without_pairs(design):
            raise RuntimeError(
                "This project names no net of the board that carries USB or Ethernet "
                "data, and the tracks of such nets must keep their width. In KiCad, give "
                "those nets the net class USB_DATA or ETH_DATA. Or list the pairs, with "
                f"their net names on the board, in {PROFILE_NAME} with high_speed_reviewed "
                "set to true; an empty list says that there are none. Then run this again."
            )
        if any(self.tracks[uid].GetNetname() in self.critical for uid in self.minima):
            raise RuntimeError(
                "High-speed width changes require impedance-qualified pair routing"
            )
        recommendations = {
            rail["net"]: rail.get("recommended_width_mm", rail["width_mm"])
            for rail in self.policy.get("rails", [])
        }
        zoned = {
            str(zone.GetNetname()) for zone in board.Zones() if not zone.GetIsRuleArea()
        }
        self.stable_necks = frozenset(
            str(net)
            for net in board.GetNetsByName()
            if str(net) and str(net) not in zoned
        )
        self.unchanged_necks = frozenset(
            str(net) for net in board.GetNetsByName() if str(net)
        )
        self.targets = {
            uid: max(
                width,
                round(recommendations.get(self.tracks[uid].GetNetname(), 0) * 1e6),
            )
            for uid, width in self.minima.items()
        }

    def select_targets(self) -> None:
        """Narrow the targets for the removal and ground-stitch modes.

        Covered copper, redundant terminal tips or ground-stitch candidates replace the
        default targets. Raises ValueError when a ground-stitch run starts with open
        connections.
        """
        if self.prune_covered:
            self._target_covered()
        if self.trim_terminal_ends:
            self._target_terminal_ends()
        if self.ground_stitch:
            self._target_ground_stitches()

    def _target_covered(self) -> None:
        """Target the flagged segments that lie entirely in retained copper."""
        minima, tracks = self.minima, self.tracks
        eligible = {
            uid for uid in minima if tracks[uid].GetNetname() not in self.critical
        }
        self.targets = {
            uid: minima[uid]
            for uid in CoveredCopper.tracks(self.filled_board, eligible)
        }
        print(
            f"{len(self.targets)} flagged segments lie entirely in retained copper",
            flush=True,
        )

    def _target_terminal_ends(self) -> None:
        """Target the redundant terminal tips, and measure the board with its stored
        fills when there are some."""
        from pcb.route_validation import _drc_native

        snapshot, minima = self.snapshot, self.minima
        self.targets = {
            uid: minima[uid]
            for uid in CoveredCopper.terminal_ends(
                self.board, set(minima), self.bound_rules
            )
        }
        print(
            f"{len(self.targets)} flagged terminal tips have an independent retained pad contact",
            flush=True,
        )
        if self.targets:
            self.stored_baseline = _drc_native(
                self.cli,
                snapshot.board_path,
                snapshot.directory / "stored-before.json",
                schematic_parity=True,
                refill_zones=False,
            )
            self.stored_output = snapshot.directory / "stored-after.json"

    def _target_ground_stitches(self) -> None:
        """Target the widenings that clear copper and drills, with ground stitches.

        Raises ValueError when the board has open connections.
        """
        import pcbnew
        from pcb.route_validation import _drc

        snapshot, minima, tracks = self.snapshot, self.minima, self.tracks
        if self.baseline["unconnected_items"]:
            raise ValueError("Ground-stitch width repair starts from a connected board")
        self.route_policy = json.loads(
            (self.assets / "config/autopcb.json").read_bytes()
        )
        self.ground_ids = {
            item.m_Uuid.AsString()
            for item in (
                *self.board.GetPads(),
                *self.board.GetTracks(),
                *self.board.Zones(),
            )
            if str(item.GetNetname()) == "GND"
        }
        eligible = {
            uid: value
            for uid, value in minima.items()
            if value <= 1500000
            and tracks[uid].Type() == pcbnew.PCB_TRACE_T
            and not tracks[uid].IsLocked()
            and tracks[uid].GetParentGroup() is None
        }
        snapshot.board_path.write_bytes(
            WidthEdit.candidate(snapshot.directory, eligible)
        )
        atlas = _drc(
            self.cli,
            snapshot.board_path,
            snapshot.directory / "width-stitch-atlas.json",
            schematic_parity=True,
        )
        clear = CoupledWidening.neighbors(atlas, set(eligible), set())
        self.targets = {uid: eligible[uid] for uid in clear}
        snapshot.board_path.write_bytes(snapshot.original)
        print(
            f"{len(self.targets)} candidate widenings clear copper and drill spacing",
            flush=True,
        )

    def prepare_checks(self) -> None:
        """Create the files and the style baseline that the trial checks use."""
        from pcb.net_routing.style import audit_style

        snapshot = self.snapshot
        self.output = snapshot.directory / "after.json"
        self.prior = snapshot.directory / "width-prior.kicad_pcb"
        self.prior.write_bytes(snapshot.original)
        self.original_style = (
            audit_style(self.board)
            if self.detours or self.ground_stitch or self.trim_terminal_ends
            else None
        )
