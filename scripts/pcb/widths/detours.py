"""detours.py: try detours, shifts and coordinated widenings one at a time.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import json
from collections import Counter

from pcb.widths.coupled import CoupledWidening
from pcb.widths.edit import WidthEdit
from pcb.widths.findings import DrcFindings
from pcb.widths.proofs import ConnectivityRegression
from pcb.widths.reroute import WidthReroute
from pcb.widths.series import SeriesRuns
from pcb.widths.shift import ShiftedWidening


class DetourSearch:
    """The one-at-a-time trials of a width repair's detour modes."""

    def coordinated_groups(self) -> dict:
        """Probe which movable neighbours each widening obstructs.

        This only schedules trials; every edit is checked afterwards from a clean
        private copy.

        Outputs:
            Mapping from the uuid of each widened track to its neighbour uuids.
        """
        import pcbnew
        from pcb.route_validation import _drc

        snapshot, minima = self.snapshot, self.minima
        groups = {}
        # Probe moderate rises together; this only schedules trials.
        # Every selected edit is then checked from a clean private copy.
        probe = {uid: width for uid, width in minima.items() if width <= 1500000}
        movable = {
            uid
            for uid, item in self.tracks.items()
            if item.Type() == pcbnew.PCB_TRACE_T
            and not item.IsLocked()
            and item.GetParentGroup() is None
            and item.GetNetname() not in self.critical
            and (
                uid in minima
                or item.GetNetClassName() in {"CORE_SIGNAL", "FIELD_SIGNAL"}
            )
        }
        if probe:
            snapshot.board_path.write_bytes(
                WidthEdit.candidate(snapshot.directory, probe)
            )
            atlas = _drc(
                self.cli,
                snapshot.board_path,
                snapshot.directory / "width-obstacles.json",
                schematic_parity=True,
            )
            groups = CoupledWidening.neighbors(atlas, set(probe) & movable, movable)
        snapshot.board_path.write_bytes(snapshot.original)
        return groups

    def detour_trials(self, groups: dict) -> list:
        """List the trials of the detour modes in the order they are tried.

        Inputs:
            groups: Neighbours per track from ``coordinated_groups``.
        Outputs:
            A list of (uuid, width in nm, site), where the site is a layer name, a (dx,
            dy) shift in nm, or None.
        """
        from pcb.net_routing.isolation import run_native

        snapshot, minima = self.snapshot, self.minima
        if self.series:
            from pcb.route_native import _configured_copper_thicknesses

            trials = SeriesRuns.trials(
                self.board,
                minima,
                dict(_configured_copper_thicknesses(snapshot.original)),
                same_layer=self.same_layer_series,
            )
            print(
                f"{len(trials)} eligible trials for complete terminal runs",
                flush=True,
            )
        elif self.shift:
            trials = run_native(ShiftedWidening.sites, snapshot.directory, minima)
            print(
                f"{len({uid for uid, _, _ in trials})} traces have candidate lateral shifts",
                flush=True,
            )
        else:
            ordered = sorted(
                groups if self.coordinated else minima,
                key=lambda uid: (
                    len(groups.get(uid, ())),
                    minima[uid],
                    -self.tracks[uid].GetLength(),
                    uid,
                ),
            )
            trials = [(uid, minima[uid], None) for uid in ordered]
        return trials

    def detour_trial(
        self, index: int, shown: int, uid: str, minimum: int, site, groups: dict
    ) -> None:
        """Plan, check and record one detour, shift or coordinated trial.

        Inputs:
            index: Position of the trial in the schedule.
            shown: Number of scheduled trials shown in the progress text.
            uid: Uuid of the track to repair.
            minimum: Width the track needs, in nm.
            site: The layer or shift of the trial, or None.
            groups: Neighbours per track from ``coordinated_groups``.
        Outputs:
            None. An accepted trial updates the accepted widths, the retained nets and
            the routed candidate; a rejected one is counted in the blockers.
        """
        snapshot = self.snapshot
        if uid in self.accepted:
            return
        snapshot.board_path.write_bytes(self.routed_candidate or snapshot.original)
        net = str(self.tracks[uid].GetNetname())
        method = (
            "Coordinated width"
            if self.coordinated
            else "Shifted width"
            if self.shift
            else "Detour"
        )
        location = f" to {site}" if site and not self.shift else ""
        print(
            f"{method} {index + 1}/{shown}: {net}{location}; "
            f"{len(self.accepted)} retained",
            flush=True,
        )
        self.moving_nets = self.retained_nets | {net}
        candidate = self._plan_trial(uid, minimum, site, groups)
        if candidate is None:
            self.moving_nets = self.retained_nets.copy()
            reason = (
                "shift_did_not_preserve_contacts" if self.shift else "no_sampled_detour"
            )
            self.rejection_counts[reason] += 1
            print(
                "  Shift could not keep all original contacts"
                if self.shift
                else "  No sampled rule-aware detour; feasibility remains unknown",
                flush=True,
            )
            return
        self._judge_trial(uid, candidate)

    def _plan_trial(self, uid: str, minimum: int, site, groups: dict) -> bytes | None:
        """Propose the board of one trial in a native worker.

        Inputs: as for ``detour_trial``.
        Outputs:
            The candidate board, or None. A coordinated trial adds the nets of its
            neighbours to the moving nets.
        """
        from pcb.net_routing.isolation import run_native

        snapshot, minima, tracks = self.snapshot, self.minima, self.tracks
        if self.coordinated:
            neighbors = {
                key: max(tracks[key].GetWidth(), minima.get(key, 0))
                for key in groups[uid]
            }
            self.moving_nets.update(str(tracks[key].GetNetname()) for key in neighbors)
            return run_native(
                CoupledWidening.plan,
                snapshot.directory,
                uid,
                minima[uid],
                neighbors,
                self.seconds_per_route,
            )
        if self.shift:
            return run_native(
                ShiftedWidening.plan,
                snapshot.directory,
                uid,
                minimum,
                site,
            )
        return run_native(
            WidthReroute.plan,
            snapshot.directory,
            uid,
            minimum,
            self.seconds_per_route,
            target_layer=site,
            same_layer_series=self.same_layer_series,
        )

    def _judge_trial(self, uid: str, candidate: bytes) -> None:
        """Check a trial's board, and retain it when it repairs the track."""
        minima = self.minima
        try:
            conflicts = self.check(candidate)
        except ConnectivityRegression as error:
            conflicts = [str(error)]
        if conflicts:
            self.moving_nets = self.retained_nets.copy()
            reasons = Counter(
                value.get("type", "native_reference")
                if isinstance(value, dict)
                else value
                for value in conflicts
            )
            self.rejection_counts.update(reasons)
            print("  Rejected detour: " + "; ".join(reasons), flush=True)
            return
        remaining = DrcFindings.required_widths(json.loads(self.output.read_bytes()))
        if uid in remaining:
            self.moving_nets = self.retained_nets.copy()
            self.rejection_counts["required_width_unchanged"] += 1
            return
        self.accepted.update(
            {key: minima[key] for key in minima.keys() - remaining.keys()}
        )
        self.routed_candidate = candidate
        self.retained_nets = self.moving_nets.copy()
        print(f"  Retained {len(self.accepted)} checked detours", flush=True)

    def search_detours(self) -> tuple:
        """Try the scheduled trials and keep the accepted ones.

        Outputs:
            (accepted widths, deferred uuids).
        """
        minima = self.minima
        self.accepted, self.moving_nets, self.retained_nets = {}, set(), set()
        groups = self.coordinated_groups() if self.coordinated else {}
        trials = self.detour_trials(groups)
        shown = min(self.max_checks, len(trials))
        for index, (uid, minimum, site) in enumerate(trials[: self.max_checks]):
            self.detour_trial(index, shown, uid, minimum, site, groups)
        return self.accepted, set(minima) - set(self.accepted)
