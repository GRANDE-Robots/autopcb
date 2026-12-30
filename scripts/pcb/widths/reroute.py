"""reroute.py: search a rule-aware detour that replaces a thin series run.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import math
import tempfile
import time
from itertools import product
from pathlib import Path
from core.kicad_campaign import CampaignPlanner
from core.pcb_io import copper_boundary
from core.project import native_path
from pcb.widths.proofs import ConnectivityRegression
from pcb.widths.proofs import EditProofs
from pcb.widths.route_ends import RouteEnds
from pcb.widths.series import SeriesRuns


class WidthReroute:
    """Searches one rule-aware detour that replaces a thin series run.

    Inputs:
        project: Folder of the KiCad project.
        uid: Uuid of the thin track.
        minimum: Required width, in nm; at least 150000.
        seconds: Search budget, in seconds.
        relocate: Allow a track already at the minimum width.
        target_layer: Move the run to this layer; None keeps the layers the run allows.
        same_layer_series: Rebuild a pad or via run on its own layer; needs
            ``target_layer``.
    """

    def __init__(
        self,
        project: Path,
        uid: str,
        minimum: int,
        seconds: float,
        *,
        relocate: bool = False,
        target_layer: str | None = None,
        same_layer_series: bool = False,
    ):
        """Store the request.

        Inputs:
            project: Folder of the KiCad project.
            uid: Uuid of the thin track.
            minimum: Required width, in nm; at least 150000.
            seconds: Search budget, in seconds; finite and positive.
            relocate: Allow a track already at the minimum width.
            target_layer: Layer to move the run to, or None.
            same_layer_series: Rebuild a pad or via run on its own layer.
        Outputs:
            None. Raises ValueError for a bad budget or minimum, or
            ``same_layer_series`` without ``target_layer``.
        """
        if (
            (same_layer_series and target_layer is None)
            or not math.isfinite(seconds)
            or seconds <= 0
            or not isinstance(minimum, int)
            or minimum < 150000
        ):
            raise ValueError("Invalid width-rerouting budget or minimum")
        self.project = project
        self.uid = uid
        self.minimum = minimum
        self.seconds = seconds
        self.relocate = relocate
        self.target_layer = target_layer
        self.same_layer_series = same_layer_series
        self.old_style = None
        self.rejected_shapes = set()

    @classmethod
    def plan(
        cls,
        project: Path,
        uid: str,
        minimum: int,
        seconds: float,
        *,
        relocate: bool = False,
        target_layer: str | None = None,
        same_layer_series: bool = False,
    ) -> bytes | None:
        """Propose a rule-aware detour; independent native checks must accept it.

        Inputs:
            project: Folder of the KiCad project.
            uid: Uuid of the thin track.
            minimum: Required width, in nm; at least 150000.
            seconds: Search budget, in seconds.
            relocate: Allow a track already at the minimum width.
            target_layer: Move the run to this layer, or None.
            same_layer_series: Rebuild a pad or via run on its own layer.
        Outputs:
            The candidate board bytes, or None when the track is not eligible or no
            sampled detour passes. Raises ValueError for a bad budget or minimum and
            RuntimeError when the board changed during planning.
        """
        return cls(
            project,
            uid,
            minimum,
            seconds,
            relocate=relocate,
            target_layer=target_layer,
            same_layer_series=same_layer_series,
        ).run()

    def load(self) -> bool:
        """Read the board and find the run to replace.

        Outputs:
            True when the track is an ordinary, unlocked, ungrouped segment no wider
            than the minimum (equal only when relocating), not on a high-speed net, and
            has an eligible series run and layers; False otherwise.
        """
        import pcbnew
        from pcb.net_routing.reference import project_high_speed_nets
        from pcb.route_native import _configured_copper_thicknesses

        self.source = native_path(self.project, ".kicad_pcb")
        self.original = self.source.read_bytes()
        self.board = pcbnew.LoadBoard(str(self.source))
        board, uid = self.board, self.uid
        self.track = track = next(
            (x for x in board.GetTracks() if x.m_Uuid.AsString() == uid), None
        )
        grouped = {
            x.m_Uuid.AsString() for group in board.Groups() for x in group.GetItems()
        }
        if (
            track is None
            or isinstance(track, (pcbnew.PCB_ARC, pcbnew.PCB_VIA))
            or track.IsLocked()
            or uid in grouped
            or track.GetWidth() > self.minimum
            or (track.GetWidth() == self.minimum and not self.relocate)
        ):
            return False
        self.net = net = str(track.GetNetname())
        names = {str(name) for name in board.GetNetsByName() if str(name)}
        if net in project_high_speed_nets(self.source.with_suffix(".kicad_pro"), names):
            return False
        if self.same_layer_series:
            series = SeriesRuns.anchored(board, track, allow_pads=True)
        elif self.target_layer is not None:
            series = SeriesRuns.anchored(board, track)
        else:
            series = SeriesRuns.chain(board, track)
        if series is None:
            return False
        self.chain, self.a, self.b = series
        self.copper = dict(_configured_copper_thicknesses(self.original))
        self.source_layer = str(board.GetStandardLayerName(track.GetLayer()))
        eligible_layers = (
            (self.source_layer,)
            if self.same_layer_series
            else SeriesRuns.layers(board, self.chain, self.a, self.b, self.copper)
        )
        if self.target_layer is not None:
            if self.target_layer not in (
                eligible_layers if self.same_layer_series else eligible_layers[1:]
            ):
                return False
            self.layers = (self.target_layer,)
            self.minimum = max(self.minimum, *(item.GetWidth() for item in self.chain))
        else:
            self.layers = (self.source_layer,) if self.relocate else eligible_layers
        return True

    def prepare(self) -> bool:
        """Read the obstacles and rules and bound the search window.

        Outputs:
            True when the window around the run, inside the board edge clearance, is not
            empty.
        """
        from pcb.net_routing.rules import RoutingRules
        from pcb.route_native import read_native_obstacles
        from pcb.grid.points import Point
        from pcb.grid.units import mm

        board, minimum, a, b = self.board, self.minimum, self.a, self.b
        self.removed_ids = frozenset(item.m_Uuid.AsString() for item in self.chain)
        self.remove = [
            {"kind": "segment", "uuid": key} for key in sorted(self.removed_ids)
        ]
        self.native = read_native_obstacles(
            self.source, self.net, assume_refill=True, removals=self.remove
        )
        rules = RoutingRules.from_board(board, self.source.with_suffix(".kicad_dru"))
        width_floor = (
            minimum if self.target_layer is not None else self.track.GetWidth()
        )
        self.profile = rules.profile(
            self.net, minimum, mm(0.2), width_floor=width_floor
        )
        margin = max(mm(5 if self.target_layer is not None else 2), minimum)
        outline = board.GetBoardEdgesBoundingBox()
        edge = max(
            0,
            int(board.GetDesignSettings().m_CopperEdgeClearance)
            - self.profile.minimum_clearance,
        )
        self.lower = Point(
            max(outline.GetX() + edge, min(a.x, b.x) - margin),
            max(outline.GetY() + edge, min(a.y, b.y) - margin),
        )
        self.upper = Point(
            min(outline.GetRight() - edge, max(a.x, b.x) + margin),
            min(outline.GetBottom() - edge, max(a.y, b.y) + margin),
        )
        return self.lower.x < self.upper.x and self.lower.y < self.upper.y

    def check_budget(self, work: int = 0) -> None:
        """Raise SearchBudgetExceeded once the search budget or the layer's share is spent."""
        from pcb.grid.route import SearchBudgetExceeded

        if time.monotonic() >= min(self.deadline, self.attempt_deadline):
            raise SearchBudgetExceeded("Width-rerouting search budget exhausted")

    def materialize(self, route) -> bytes:
        """Build the board bytes that replace the run by a route.

        Inputs:
            route: A grid route from the search.
        Outputs:
            The board bytes with the run removed and the route inserted.
        """
        from pcb.route_junctions import junction_changes
        from pcb.grid.units import mm

        changes, _ = junction_changes(
            self.board,
            self.original,
            route,
            self.net,
            self.minimum,
            mm(0.6),
            mm(0.3),
            removed_copper_ids=self.removed_ids,
            prune_dangling_tails=False,
            segment_dimensions=self.profile.pieces,
        )
        changes[:0] = [
            {"document": "pcb", "op": "remove", "target": target, "path": []}
            for target in self.remove
        ]
        return self.planner.plan("pcb", changes).after

    def legal_style(self, route) -> bool:
        """Accept a route whose board introduces no routing-style defect.

        A shape that already failed, or any shape once eight have failed, is refused
        without a check.

        Inputs:
            route: A grid route from the search.
        Outputs:
            True when the style audit of the candidate shows nothing new.
        """
        import pcbnew
        from pcb.net_routing.style import audit_style

        if route.segments in self.rejected_shapes or len(self.rejected_shapes) >= 8:
            return False
        if self.old_style is None:
            self.old_style = audit_style(self.board)
        with tempfile.TemporaryDirectory(prefix="autopcb-width-style-") as folder:
            candidate = Path(folder) / "candidate.kicad_pcb"
            candidate.write_bytes(self.materialize(route))
            try:
                EditProofs.routing_style(
                    self.old_style, audit_style(pcbnew.LoadBoard(str(candidate)))
                )
            except ConnectivityRegression:
                self.rejected_shapes.add(route.segments)
                return False
        return True

    def acceptable(self, route) -> bool:
        # Equal or lower series resistance; layer moves also shorten the
        # two previously used through-via barrel spans.
        """Accept a route with no via, equal or lower series resistance and a legal style.

        Layer moves also shorten the two previously used through-via barrel spans.

        Inputs:
            route: A grid route from the search.
        Outputs:
            True when the route is accepted.
        """
        resistance = sum(
            math.hypot(piece.end.x - piece.start.x, piece.end.y - piece.start.y) / width
            for segment in route.segments
            for piece, width in self.profile.pieces(segment)
        )
        return (
            not (route.vias or route.reused_vias)
            and resistance / self.thickness <= self.prior + 1e-9
            and self.legal_style(route)
        )

    def contacts_retained(self, candidate: bytes) -> bool:
        """Check that a candidate keeps the run's boundary contacts and removes only the run.

        Inputs:
            candidate: Board bytes of the candidate.
        Outputs:
            True when exactly the run's tracks are gone and the added copper touches the
            same boundary items.
        """
        import pcbnew

        with tempfile.TemporaryDirectory(prefix="autopcb-width-contacts-") as folder:
            path = Path(folder) / "candidate.kicad_pcb"
            path.write_bytes(candidate)
            trial = pcbnew.LoadBoard(str(path))
            current = {t.m_Uuid.AsString(): t for t in trial.GetTracks()}
            if self.original_ids - current.keys() != self.removed_ids:
                return False
            added = tuple(current[key] for key in current.keys() - self.original_ids)
            return set(copper_boundary(trial, added)) == self.boundary_ids

    def run(self) -> bytes | None:
        """Search each allowed layer for an accepted route.

        Outputs:
            The candidate board bytes, or None when the track is not eligible or no
            sampled detour passes. Raises RuntimeError when the board changed during
            planning.
        """
        from pcb.grid.route import NoGridRoute, SearchBudgetExceeded, SearchLimitReached
        from pcb.grid.units import mm

        if not self.load() or not self.prepare():
            return None
        lower, upper, layers = self.lower, self.upper, self.layers
        self.deadline = time.monotonic() + self.seconds
        self.attempt_deadline = self.deadline
        initial, final = (
            (None, None)
            if self.target_layer is not None
            else RouteEnds.headings(
                self.board,
                self.track,
                removed_ids=self.removed_ids,
                endpoints=(self.a, self.b),
            )
        )
        step = mm(0.1 if self.target_layer is not None else 0.05)
        while ((upper.x - lower.x + step - 1) // step + 1) * (
            (upper.y - lower.y + step - 1) // step + 1
        ) > 1500000:
            step *= 2
        alternatives = self._end_pairs()
        self.prior = sum(
            item.GetLength() / item.GetWidth() for item in self.chain
        ) / self.copper.get(self.source_layer, 1)
        self.planner = CampaignPlanner(self.project)
        for index, layer in enumerate(layers):
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                break
            self.attempt_deadline = time.monotonic() + remaining / (len(layers) - index)
            headings = (initial, final) if layer == self.source_layer else (None, None)
            try:
                router = self._router(layer, step, *headings)
            except (NoGridRoute, SearchBudgetExceeded, SearchLimitReached):
                continue
            self.thickness = self.copper.get(layer, 1)
            choices = alternatives if layer == self.source_layer else [self._own_ends()]
            candidate = self._try_layer(router, layer, choices)
            if candidate is not None:
                return candidate
        return None

    def _own_ends(self) -> tuple:
        """The run's own end points."""
        from pcb.grid.points import Point

        return Point(self.a.x, self.a.y), Point(self.b.x, self.b.y)

    def _end_pairs(self) -> list:
        """Keep the run's boundary contacts, and list the end points to try.

        Outputs:
            (first, last) points: nearby landings on the same pads first changed least,
            the run's own ends among them; only its own ends for another layer.
        """
        board, chain, a, b = self.board, self.chain, self.a, self.b
        self.original_ids = {t.m_Uuid.AsString() for t in board.GetTracks()}
        self.boundary_ids = set(copper_boundary(board, chain))
        start, end = self._own_ends()
        if self.target_layer is not None:
            return [(start, end)]
        return sorted(
            product(
                RouteEnds.pad_landings(board, chain, chain[0], a),
                RouteEnds.pad_landings(board, chain, chain[-1], b),
            ),
            key=lambda pair: (pair[0] != start) + (pair[1] != end),
        )

    def _router(self, layer: str, step: int, initial, final):
        """A router that reroutes the run on one layer at the required width.

        Inputs:
            layer: Layer of the new run.
            step: Grid pitch in nm.
            initial, final: Allowed headings at the ends, or None.
        """
        from pcb.grid.router import GridRouter
        from pcb.grid.units import mm

        return GridRouter(
            self.lower,
            self.upper,
            step,
            (layer,),
            self.net,
            self.minimum,
            mm(0.2),
            mm(0.6),
            mm(0.3),
            self.native.obstacles,
            max_expansions=80000,
            max_cells=1500000,
            allow_new_vias=False,
            allowed_reused_vias=set(),
            forbid_staircase=True,
            gentle_turns=True,
            first_feasible=True,
            heuristic_weight=4,
            profile=self.profile,
            check_budget=self.check_budget,
            initial_directions=initial,
            final_directions=final,
        )

    def _try_layer(self, router, layer: str, choices: list) -> bytes | None:
        """Route between each pair of end points on a layer within its time.

        Outputs:
            The board bytes of the first accepted route that keeps the run's contacts,
            or None.
        """
        from pcb.grid.route import NoGridRoute, SearchBudgetExceeded, SearchLimitReached

        start, end = self._own_ends()
        layer_deadline = self.attempt_deadline
        for index_site, (first, last) in enumerate(choices):
            remaining = layer_deadline - time.monotonic()
            if remaining <= 0:
                break
            # Keep a failed search at an original anchor from consuming the
            # whole budget before its alternate pad landings are tried.
            fraction = (
                1
                if index_site == len(choices) - 1
                else 0.55
                if index_site == 0
                else 0.6
            )
            self.attempt_deadline = time.monotonic() + remaining * fraction
            try:
                route = router.route(
                    first, layer, last, layer, candidate_check=self.acceptable
                )
            except (NoGridRoute, SearchBudgetExceeded, SearchLimitReached):
                continue
            candidate = self.materialize(route)
            if (
                self.relocate
                or self.same_layer_series
                or layer != self.source_layer
                or (first, last) != (start, end)
            ) and not self.contacts_retained(candidate):
                continue
            if self.source.read_bytes() != self.original:
                raise RuntimeError("Width-rerouting source changed during planning")
            return candidate
        return None
