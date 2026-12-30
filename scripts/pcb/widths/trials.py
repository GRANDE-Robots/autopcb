"""trials.py: check each width-repair proposal and the retained batch natively.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import json
from collections import Counter
from core.kicad_campaign import CampaignPlanner
from pcb.widths.covered import CoveredCopper
from pcb.widths.edit import WidthEdit
from pcb.widths.findings import DrcFindings
from pcb.widths.necks import NeckRegions
from pcb.widths.proofs import ConnectivityRegression
from pcb.widths.proofs import EditProofs


class TrialChecks:
    """The checks that a width repair's proposals must pass."""

    def check_covered(self, removed) -> None:
        """Check that a covered-copper deletion kept copper, fills and plated lands exact.

        Inputs:
            removed: Uuids of the removed segments.
        Outputs:
            None. Raises ConnectivityRegression when anything retained changed.
        """
        import pcbnew

        EditProofs.covered_edit(
            self.filled_baseline,
            self.snapshot.board_path.read_bytes(),
            set(removed),
        )
        if (
            CoveredCopper.plated_flashes(
                pcbnew.LoadBoard(str(self.snapshot.board_path))
            )
            != self.flash_baseline
        ):
            raise ConnectivityRegression("Covered cleanup changed a plated land")

    def rejoin_ground(self, candidate: bytes, after: dict) -> tuple:
        """Rejoin ground islands that a widening disconnected.

        Inputs:
            candidate: Board bytes of the widened trial.
            after: Native DRC report of the trial, with its open connections.
        Outputs:
            (new DRC report, board with the stitches). Raises ConnectivityRegression
            when a disconnection lies outside the ground net or no stitch fits, and
            RuntimeError when stitching changes protected content, retained routing or
            adds copper that is not ground.
        """
        from pcb.branch_widths import WidthRules
        from pcb.net_routing.isolation import run_native
        from pcb.net_routing.native import load_board
        from pcb.net_routing.style import audit_style
        from pcb.net_routing.zone_stitch import prepare_ground_access
        from pcb.route_validation import _drc

        snapshot = self.snapshot
        missing = after["unconnected_items"]
        if not all(
            entry.get("items")
            and all(item.get("uuid") in self.ground_ids for item in entry["items"])
            for entry in missing
        ):
            raise ConnectivityRegression(
                "Widening disconnected copper outside the ground net"
            )
        stitch = run_native(
            prepare_ground_access, snapshot.directory, self.route_policy
        )
        if not stitch["proposed_stitches"]:
            raise ConnectivityRegression("No ground stitch fit the affected island")
        revised = snapshot.board_path.read_bytes()
        if self.protected.differences(revised, self.schematic):
            raise RuntimeError("Ground stitching changed protected content")
        before_stitch, after_stitch = (
            EditProofs.copper_forms(candidate),
            EditProofs.copper_forms(revised),
        )
        if any(
            after_stitch.get(uid) != record for uid, record in before_stitch.items()
        ):
            raise RuntimeError("Ground stitching changed retained routing")
        trial_board = load_board(snapshot.board_path)
        added = [
            item
            for item in trial_board.GetTracks()
            if item.m_Uuid.AsString() not in before_stitch
        ]
        if not added or any(str(item.GetNetname()) != "GND" for item in added):
            raise RuntimeError("Ground stitching added unexpected copper")
        trial_rules, _ = WidthRules.compile(trial_board, self.policy)
        EditProofs.tap_proofs(self.bound_rules, trial_rules)
        EditProofs.routing_style(self.original_style, audit_style(trial_board))
        self.output.unlink()
        after = _drc(self.cli, snapshot.board_path, self.output, schematic_parity=True)
        self.ground_stitches = stitch["proposed_stitches"]
        print(
            f"  Rejoined {stitch['proposed_stitches']} ground island(s) on the private board",
            flush=True,
        )
        return after, trial_board

    def check_trimmed_tips(self, proposal, candidate: bytes) -> set:
        """Check a terminal-tip removal against the stored fills.

        Inputs:
            proposal: Uuids of the removed tips.
            candidate: Board bytes of the trial.
        Outputs:
            The nets that the removal changed. Raises ConnectivityRegression when
            retained copper changed or native DRC with the stored fills finds anything
            new.
        """
        from pcb.route_validation import _drc_native

        snapshot = self.snapshot
        EditProofs.covered_edit(snapshot.original, candidate, set(proposal))
        changed_nets = {str(self.tracks[uid].GetNetname()) for uid in proposal}
        self.stored_output.unlink(missing_ok=True)
        stored_after = _drc_native(
            self.cli,
            snapshot.board_path,
            self.stored_output,
            schematic_parity=True,
            refill_zones=False,
        )
        if DrcFindings.introduced(
            self.stored_baseline,
            stored_after,
            stable_neck_nets=self.unchanged_necks - changed_nets,
        ):
            raise ConnectivityRegression(
                "Terminal cleanup introduced a finding with the stored fills"
            )
        return changed_nets

    def check_reference(self, proposal) -> list:
        """Check that the edit did not degrade the sampled reference copper.

        Inputs:
            proposal: The edited uuids, or the candidate board bytes.
        Outputs:
            An empty list when the reference holds; otherwise findings that name the
            edited tracks that block it. Raises ConnectivityRegression when the
            degradation is not attributable to an edited track.
        """
        from pcb.net_routing.native import load_board
        from pcb.net_routing.reference import reference_conflicts
        from pcb.net_routing.branch_checks import _verify_cumulative_reference_native

        snapshot = self.snapshot
        reference = _verify_cumulative_reference_native(
            self.prior, snapshot.board_path, tuple(sorted(self.critical))
        )
        if reference["status"] == "degraded":
            widened = load_board(snapshot.board_path)
            sources = set(reference["degraded_track_ids"])
            edited = (
                set(proposal)
                if not isinstance(proposal, bytes)
                else {
                    t.m_Uuid.AsString()
                    for t in widened.GetTracks()
                    if t.m_Uuid.AsString() not in self.tracks
                }
            )
            hits = {
                c.blocking_item_id
                for c in reference_conflicts(widened, self.critical)
                if c.high_speed_item_id in sources
            } & edited
            if not hits:
                raise ConnectivityRegression(
                    "Width edit degraded unattributed reference copper"
                )
            return [{"items": [{"uuid": uid}]} for uid in hits]
        self.reference = reference
        return []

    def check(self, proposal):
        """Run every trial check on one proposal.

        Writes the proposal to the private board, checks protected items, branch proofs,
        routing style, native DRC against the baseline, the mode-specific proofs and the
        reference copper.

        Inputs:
            proposal: Mapping of uuid to width, a collection of uuids to remove, or
                candidate board bytes.
        Outputs:
            An empty list when the proposal passes, otherwise the new findings. Raises
            ConnectivityRegression for a rejected trial and RuntimeError when a
            protected item changes.
        """
        from pcb.branch_widths import WidthRules
        from pcb.net_routing.native import load_board
        from pcb.route_validation import _drc

        snapshot = self.snapshot
        snapshot.board_path.write_bytes(snapshot.original)
        self.ground_stitches = 0
        candidate = self._candidate(proposal)
        snapshot.board_path.write_bytes(candidate)
        if self.protected.differences(candidate, self.schematic):
            raise RuntimeError("Width repair altered a protected item")
        trial_board = self._prove_spatial_change() if self.spatial_change else None
        self.output.unlink(missing_ok=True)
        after = _drc(
            self.cli,
            snapshot.board_path,
            self.output,
            schematic_parity=True,
            save_refill=self.prune_covered,
        )
        if self.ground_stitch and after["unconnected_items"]:
            after, trial_board = self.rejoin_ground(candidate, after)
        if self.prune_covered:
            self.check_covered(proposal)
        if self.trim_terminal_ends:
            changed_nets = self.check_trimmed_tips(proposal, candidate)
        else:
            changed_nets = self.moving_nets
        conflicts = self._new_findings(after, changed_nets, trial_board)
        if conflicts:
            kinds = Counter(v.get("type", "reference_copper") for v in conflicts)
            print("  New conflicts:", dict(kinds), flush=True)
            return conflicts
        if trial_board is None:
            trial_board = load_board(snapshot.board_path)
            trial_rules, _ = WidthRules.compile(trial_board, self.policy)
            EditProofs.tap_proofs(self.bound_rules, trial_rules)
        return self.check_reference(proposal)

    def _candidate(self, proposal) -> bytes:
        """The board of a proposal: its bytes, or the saved board with the listed
        segments removed or widened."""
        snapshot = self.snapshot
        if isinstance(proposal, bytes):
            return proposal
        if self.removes_copper:
            return (
                CampaignPlanner(snapshot.directory)
                .plan(
                    "pcb",
                    [
                        {
                            "op": "remove",
                            "target": {"kind": "segment", "uuid": uid},
                            "path": [],
                        }
                        for uid in sorted(proposal)
                    ],
                )
                .after
            )
        return WidthEdit.candidate(snapshot.directory, proposal)

    def _prove_spatial_change(self):
        """Load an edit that moved or removed copper, and check its branch proofs and
        routing style.

        Outputs:
            The loaded trial board.
        """
        from pcb.branch_widths import WidthRules
        from pcb.net_routing.native import load_board
        from pcb.net_routing.style import audit_style

        trial_board = load_board(self.snapshot.board_path)
        trial_rules, _ = WidthRules.compile(trial_board, self.policy)
        EditProofs.tap_proofs(self.bound_rules, trial_rules)
        # Covered cleanup proves the same physical conductor below.
        # Its deleted labels in the centerline graph can change bend attribution.
        if self.detours or self.trim_terminal_ends:
            EditProofs.routing_style(self.original_style, audit_style(trial_board))
        return trial_board

    def _new_findings(self, after: dict, changed_nets: set, trial_board) -> list:
        """What native DRC finds that the saved board did not have."""
        necks = (
            self.unchanged_necks
            if self.prune_covered
            else self.stable_necks - changed_nets
        )
        return DrcFindings.introduced(
            self.baseline,
            after,
            stable_neck_nets=necks,
            neck_regions=NeckRegions.unchanged(self.board, trial_board)
            if self.detours
            else None,
            include_widths=self.spatial_change,
        )

    def verify_final(self, targets: dict) -> tuple:
        """Revalidate the retained batch and its native round trip.

        Inputs:
            targets: The retained widths or uuids.
        Outputs:
            (final DRC report, board bytes). Raises RuntimeError when the batch does not
            revalidate, native width violations are not reduced, protected content
            changes, the round trip introduces a finding, or the branch targets changed.
        """
        from pcb.net_routing.native import load_board
        from pcb.route_validation import _drc

        snapshot, minima = self.snapshot, self.minima
        # A budget exit may follow a rejected trial. Rebuild the accepted state.
        if self.check(self.routed_candidate or targets):
            raise RuntimeError("The retained width batch did not revalidate")
        after = json.loads(self.output.read_bytes())
        candidate = snapshot.board_path.read_bytes()
        remaining = DrcFindings.required_widths(after)
        if set(remaining) & set(targets) or len(remaining) >= len(minima):
            raise RuntimeError(
                "Width repair did not independently reduce native width violations"
            )
        if self.protected.differences(candidate, self.schematic):
            raise RuntimeError("Width repair altered a protected item")
        # Native DRC refills privately. A terminal tip on a net without zones
        # does not require replacing the existing saved fills.
        self.output.unlink(missing_ok=True)
        final = _drc(
            self.cli,
            snapshot.board_path,
            self.output,
            save_refill=not self.trim_terminal_ends,
            schematic_parity=True,
        )
        if self.prune_covered:
            self.check_covered(targets)
        if self.trim_terminal_ends:
            EditProofs.covered_edit(
                snapshot.original, snapshot.board_path.read_bytes(), set(targets)
            )
        if self.protected.differences(snapshot.board_path.read_bytes(), self.schematic):
            raise RuntimeError("Native round trip altered protected content")
        final_changed_nets = (
            {str(self.tracks[uid].GetNetname()) for uid in targets}
            if self.trim_terminal_ends
            else self.moving_nets
        )
        if DrcFindings.introduced(
            self.baseline,
            final,
            stable_neck_nets=self.unchanged_necks
            if self.prune_covered
            else self.stable_necks - final_changed_nets,
            neck_regions=NeckRegions.unchanged(
                self.board, load_board(snapshot.board_path)
            )
            if self.detours
            else None,
            include_widths=self.spatial_change,
        ):
            raise RuntimeError("Final width-repair round trip introduced a finding")
        candidate = snapshot.board_path.read_bytes()
        changes = self.protected.differences(candidate, self.schematic)
        if changes:
            raise RuntimeError(
                "Native round trip altered protected content: " + ", ".join(changes)
            )
        snapshot.check()
        if self.policy_path.read_bytes() != self.policy_bytes:
            raise RuntimeError("Branch targets changed during width repair")
        return final, candidate
