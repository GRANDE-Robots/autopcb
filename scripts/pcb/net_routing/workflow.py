"""workflow.py: compose native snapshots, placement sampling, net search and checks.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from core.project import native_path

from dataclasses import dataclass, replace
from contextlib import nullcontext
import math
from pathlib import Path
from typing import ClassVar

from pcb.route_batch import SHARED_FIELDS
from pcb.route_cli import _fields
from core.kicad_campaign import CampaignPlanner
from pcb.route_junctions import junction_changes
from pcb.route_native import validate_removals
from pcb.grid.copper import COPPER_LAYERS
from pcb.grid.points import Point
from pcb.grid.units import mm
from pcb.move_scope import MoveScope
from pcb.routability import GridModel
from pcb.route_validation import CandidateRejected, RouteContract, validate_routes
from pcb.net_routing.cut_pours import cut_pours
from pcb.net_routing.checkpoint import (
    CheckpointWindowUnavailable,
    route_access_inset,
    track_pitch,
    search_window,
    CheckpointChooser,
    choose_checkpoint,
)
from pcb.net_routing.backend import (
    NativeBackend,
    Settings,
    plan_dimensions,
    route_payload,
)
from pcb.net_routing.joint_plan import JointPlan
from pcb.net_routing.net_parts import NetParts
from pcb.net_routing.model import Budget, BudgetExhausted, Limits, Net
from pcb.net_routing.native import (
    Snapshot,
    contracts,
    discover,
    joined_contracts,
    load_board,
    obstacles,
    placements,
)
from pcb.net_routing.schedule import BoardPlan, search_orders
from pcb.net_routing.topology import whole_net
from pcb.net_routing.rework import (
    RemovedCopper,
    ReworkWeights,
    capture_removals,
    include_repair_contacts,
    junction_tail_cost,
    placement_cost,
)
from pcb.net_routing.rules import RoutingRules


@dataclass
class Candidate:
    """One sampled placement and net-plan combination awaiting junction cleanup and
    validation.

    Inputs:
        board: The planned nets.
        poses: Footprint poses sampled for this candidate.
        moves: Campaign changes that move footprints or remove ripped-up copper.
        settings: Routing settings by net name.
        contracts: Endpoint contracts the routes must satisfy.
        placement_cost: Cost of the footprint moves.
        junction_rework_cost: Cost of copper pruned during junction cleanup.
    """

    board: BoardPlan
    poses: dict
    moves: tuple[dict, ...]
    settings: dict[str, Settings]
    contracts: tuple[RouteContract, ...]
    placement_cost: float = 0.0
    junction_rework_cost: float = 0.0

    @property
    def cost(self) -> float:
        """Total of the routing, placement and junction rework costs."""
        return self.board.cost + self.placement_cost + self.junction_rework_cost

    @property
    def rank(self) -> tuple:
        """Sort key: the fewest islands left open, then the lowest cost."""
        return self.board.left_open, self.cost, self.board.signature


class TerminalRefinement:
    """Plans one net with exact restoration and terminal refinement."""

    def __call__(
        self,
        net,
        prior,
        backend,
        budget,
        removed=None,
        weights=None,
        *,
        source_unchanged=False,
        joint=None,
    ):
        """Keep a greedy tree when local cleanup cannot improve or validate it.

        With a joint plan the net follows it; only a net whose planned tree joins every
        island and fails is searched freely. What the plan joined of it is kept when
        that fails too. A plan for the whole board keeps one candidate of each net and
        searches none freely, so that the time goes to the nets after it.
        """
        variants = []
        setting = backend.settings[net.name]
        copper = removed or RemovedCopper()
        weights = weights or ReworkWeights()

        def rework_cost(route):
            """Return the rework cost of a route against the removed copper."""
            return copper.score(
                route,
                width=setting.width,
                size=setting.size,
                drill=setting.drill,
                weights=weights,
                segment_dimensions=setting.profile.pieces if setting.profile else None,
            ).cost

        restored = backend.restored_plan(
            net, prior, removed, source_unchanged=source_unchanged
        )
        if restored is not None:
            if restored.source_modified:
                score = copper.score(
                    restored.route,
                    width=setting.width,
                    size=setting.size,
                    drill=setting.drill,
                    weights=weights,
                    segment_dimensions=plan_dimensions(restored, setting),
                )
                restored = replace(restored, rework_cost=score.cost)
            variants.append(restored)

        def collect(candidate_net, engine, search=whole_net):
            """Add each whole-net candidate from an engine to the variants, with its
            refined form when that is cheaper and accepted."""
            for candidate in search(
                candidate_net, prior, engine, budget, rework_cost=rework_cost
            ):
                refined = engine.refine_complete(candidate_net, prior, candidate.route)
                if (
                    refined.segments != candidate.route.segments
                    and refined.cost + rework_cost(refined) + 1e-9 < candidate.cost
                    and engine.accept(candidate_net, refined)
                ):
                    straight = replace(
                        candidate, route=refined, rework_cost=rework_cost(refined)
                    )
                    if straight.left_open:
                        # A straightened track may pass over more pads of the net.
                        parts = NetParts.planned(candidate_net, straight)
                        straight = replace(straight, parts=parts.islands)
                    variants.append(straight)
                variants.append(candidate)

        if joint is not None:
            collect(net, joint.backend, joint.search)
            if (
                joint.search.partial
                or len(joint.search.connections[net.name]) < len(net.islands) - 1
                or any(not plan.left_open for plan in variants)
            ):
                return self._kept(variants, joint)
        # After earlier nets have been placed, try a tighter window around this
        # net's islands. Use a separate cache and retain the wider search as a
        # fallback; neither bounded search establishes infeasibility.
        if restored is None and prior and len(net.islands) > 1:
            try:
                anchors = choose_checkpoint(net, maximum=len(net.islands)).anchors
                bounds = (
                    setting.lower.x / 1e6,
                    setting.lower.y / 1e6,
                    setting.upper.x / 1e6,
                    setting.upper.y / 1e6,
                )
                window, step = search_window(
                    anchors,
                    bounds,
                    1.5,
                    setting.step / 1e6,
                    len(setting.layers),
                    setting.raw.get("max_cells", 250000),
                    pitch=track_pitch(setting.raw),
                    access_inset=route_access_inset(setting.raw),
                )
            except CheckpointWindowUnavailable as error:
                budget.failure("local_window", f"{net.name}: {error}")
            else:
                if tuple(window) != tuple(bounds):
                    islands = tuple(
                        replace(
                            island,
                            sites=tuple(
                                site
                                for site in island.sites
                                if window[0] <= site.point.x / 1e6 <= window[2]
                                and window[1] <= site.point.y / 1e6 <= window[3]
                            ),
                        )
                        for island in net.islands
                    )
                    if all(island.sites for island in islands):
                        local_net = replace(net, islands=islands)
                        local = Settings(
                            {**setting.raw, "bounds_mm": list(window), "step_mm": step},
                            setting.native,
                            setting.copper,
                            setting.board_bounds,
                            setting.edge_clearance,
                            setting.saved_rules,
                        )
                        engine = NativeBackend(
                            {**backend.settings, net.name: local},
                            backend.obstacles,
                            budget,
                        )
                        try:
                            with budget.net_slice(2):
                                collect(local_net, engine)
                        except BudgetExhausted:
                            pass
        # Once an exact restoration is available, reserve most of this net's
        # slice for the other nets in the transaction. If the restored path is
        # blocked by an earlier proposal, normal full-slice search still applies.
        limit = (
            budget.net_slice(4)
            if restored is not None and budget.slice_deadline is not None
            else nullcontext()
        )
        try:
            with limit:
                collect(net, backend)
        except BudgetExhausted:
            if not variants:
                raise
        return self._kept(variants, joint)

    @staticmethod
    def _kept(variants: list, joint) -> tuple:
        """The candidates of a net that go on to the nets after it.

        Inputs:
            variants: its candidates.
            joint: the joint plan, or None.
        Outputs:
            Those that join every island, or all when none does. With a plan for the
            whole board only the cheapest of those that join the most islands.
        """
        if variants and joint is not None and joint.search.partial:
            return (min(variants, key=lambda plan: (plan.left_open, plan.cost)),)
        return tuple(plan for plan in variants if not plan.left_open) or tuple(variants)


_solve_with_terminal_refinement = TerminalRefinement()


class Configurations:
    """Validates a net-planner request and merges shared settings into each net.

    A round that plans the whole board gets the search time and path searches of one
    batch for every ``NETS_PER_BATCH`` nets.
    """

    NETS_PER_BATCH: ClassVar = 15

    def __call__(self, data: object) -> tuple[dict, dict[str, dict], Limits]:
        """Validate a net-planner request.

        Inputs:
            data: Request with nets, optional shared settings, rip-up entries and
                recovery fields.
        Outputs:
            The checked request, a map of net name to its merged settings and the search
            limits. Raises ValueError for unknown fields, malformed nets, rip-up of nets
            that are not requested, mixed zone-refill assumptions or out-of-range
            values.
        """
        data = _fields(
            data,
            {
                "board_snapshot",
                "shared",
                "nets",
                "orders",
                "movable",
                "placement",
                "search",
                "rip_up",
                "rework",
                "max_islands",
                "repair_max_islands",
                "checkpoint_offset",
                "checkpoint_margin_mm",
                "recovery_stage",
                "recovery_bounds_mm",
                "joint",
                "leave_open",
                "mend",
            },
            "net planner",
        )
        shared = _fields(
            data.get("shared", {}),
            SHARED_FIELDS | {"obstacles", "current_model"},
            "shared settings",
        )
        raw = data.get("nets")
        if not isinstance(raw, list) or not raw:
            raise ValueError("nets must list the complete nets to route")
        nets = {}
        for request in raw:
            request = _fields(
                request,
                SHARED_FIELDS | {"name", "obstacles", "current_model", "mate"},
                "net request",
            )
            name = request.get("name")
            if not isinstance(name, str) or not name or name in nets:
                raise ValueError("Every net needs a distinct nonempty name")
            nets[name] = {**shared, **{k: v for k, v in request.items() if k != "name"}}
            refill = nets[name].get("assume_zone_refill", False)
            if not isinstance(refill, bool):
                raise ValueError("assume_zone_refill must be boolean")
        if len({n.get("assume_zone_refill", False) for n in nets.values()}) != 1:
            raise ValueError("All nets must use the same zone-refill assumption")
        rip_up = data.get("rip_up", {})
        if not isinstance(rip_up, dict) or any(name not in nets for name in rip_up):
            raise ValueError("Rip-up is allowed only for requested nets")
        if any(not isinstance(items, list) for items in rip_up.values()):
            raise ValueError("Each rip-up entry must be a list of copper items")
        maximum = data.get("max_islands")
        offset = data.get("checkpoint_offset", 0)
        if maximum is not None and (
            isinstance(maximum, bool)
            or not isinstance(maximum, int)
            or not 2 <= maximum <= 20
        ):
            raise ValueError("max_islands must be an integer between 2 and 20")
        repair_maximum = data.get("repair_max_islands", maximum)
        if repair_maximum is not None and (
            isinstance(repair_maximum, bool)
            or not isinstance(repair_maximum, int)
            or not 2 <= repair_maximum <= 20
        ):
            raise ValueError("repair_max_islands must be an integer between 2 and 20")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise ValueError("checkpoint_offset must be a nonnegative integer")
        stage = data.get("recovery_stage", 0)
        if isinstance(stage, bool) or not isinstance(stage, int) or not 0 <= stage <= 4:
            raise ValueError("recovery_stage must be an integer between 0 and 4")
        if not isinstance(data.get("joint", False), bool):
            raise ValueError("joint must be boolean")
        ReworkWeights.from_config(data.get("rework"))
        MoveScope.from_config(data.get("placement"))
        margin = data.get("checkpoint_margin_mm", 4.0)
        if (
            isinstance(margin, bool)
            or not isinstance(margin, (int, float))
            or not math.isfinite(margin)
            or margin <= 0
        ):
            raise ValueError("checkpoint_margin_mm must be finite and positive")
        limits = Limits.from_config(data.get("search", {}))
        if data.get("joint"):
            batches = max(1, len(nets) / self.NETS_PER_BATCH)
            limits = replace(
                limits,
                seconds=limits.seconds * batches,
                path_calls=math.ceil(limits.path_calls * batches),
            )
        return data, nets, limits


configurations = Configurations()


class NetPlanner:
    """Plans nets on a saved snapshot and validates the chosen candidate."""

    @staticmethod
    def cut_off(
        data: dict, source: Path, requests: dict, islands: dict, orders
    ) -> list[str]:
        """The nets a first search failed on that no search of any size can join.

        Inputs:
            data: Net-planner request.
            source: Board file that was searched.
            requests: Effective settings by net name.
            islands: Every copper island by net name.
            orders: Order trials of the search.
        Outputs:
            Sorted names. Empty for a joint plan, a wider search or a repair: the
            queue only asks after a net's first search.
        """
        if any(data.get(k) for k in ("joint", "recovery_stage", "movable", "rip_up")):
            return []
        failed = {
            search["net"]
            for order in orders
            for search in order["searches"]
            if not search["candidates"]
        }
        board = load_board(source) if failed else None
        return sorted(
            name
            for name in failed
            if GridModel(
                board, policy={"route": requests[name]}, saved_copper=True
            ).apart(name, islands[name])
        )

    @staticmethod
    def _left_open(board, net: Net, parts: list[str]) -> Net:
        """A net without access to the islands that only have pads of some parts.

        Inputs:
            parts: references of the parts.
        """
        pads = {
            pad.m_Uuid.AsString()
            for pad in board.GetPads()
            if pad.GetParentFootprint().GetReference() in parts
        }
        return replace(
            net,
            islands=tuple(
                replace(island, sites=())
                if island.pad_ids and pads.issuperset(island.pad_ids)
                else island
                for island in net.islands
            ),
        )

    def __call__(
        self,
        data: dict,
        project: Path,
        *,
        validate: bool = False,
        details: bool = False,
        include_changes: bool = False,
        cut_by: Path | None = None,
    ) -> dict:
        """Plan the requested nets without changing the saved design.

        Inputs:
            data: Net-planner request.
            project: Project folder; also the base of a board_snapshot path.
            validate: Validate the best candidates with native checks.
            details: Keep route segments and vias in the net payloads.
            include_changes: Return the unvalidated campaign changes and route
                contracts.
            cut_by: The board with the copper of an earlier plan. The pieces that it
                leaves of a pour are islands of their own then.
        Outputs:
            A result dict with the status, search report, trials, checkpoints and, when
            a
            candidate is chosen, its routes, costs and validation evidence.
        """
        import pcbnew

        data, requests, limits = configurations(data)
        move_scope = MoveScope.from_config(data.get("placement"))
        source_name = data.get("board_snapshot", "pcb")
        if not isinstance(source_name, str) or not source_name:
            raise ValueError("board_snapshot must be a saved PCB path or 'pcb'")
        source = (
            native_path(project, ".kicad_pcb")
            if source_name == "pcb"
            else project / source_name
        )
        budget = Budget(limits)
        candidates: list[Candidate] = []
        trials = []
        checkpoint_records = []
        seen = set()
        refill_zones = next(iter(requests.values())).get("assume_zone_refill", False)
        with Snapshot(source) as snapshot:
            original_board = load_board(snapshot.board_path, refill_zones=refill_zones)
            original_contracts = contracts(original_board, tuple(requests))
            selected_ids: set[str] = set()
            removal_changes = []
            for name, removals in data.get("rip_up", {}).items():
                identifiers = validate_removals(original_board, removals, name)
                if identifiers.intersection(selected_ids):
                    raise ValueError("Copper may not be removed more than once")
                selected_ids.update(identifiers)
                index = next(
                    i
                    for i, contract in enumerate(original_contracts)
                    if contract.net == name
                )
                original_contracts[index] = replace(
                    original_contracts[index], removals=tuple(removals)
                )
                removal_changes.extend(
                    {"document": "pcb", "target": item, "op": "remove", "path": []}
                    for item in removals
                )
            original_pad_count = {
                name: sum(p.GetNetname() == name for p in original_board.GetPads())
                for name in requests
            }
            removed_copper = capture_removals(original_board, selected_ids)
            rework_weights = ReworkWeights.from_config(data.get("rework"))
            try:
                for poses, moves in placements(
                    snapshot, data.get("movable", []), set(requests), budget, move_scope
                ):
                    if removal_changes:
                        snapshot.board_path.write_bytes(
                            CampaignPlanner(snapshot.directory)
                            .plan("pcb", removal_changes)
                            .after
                        )
                    board = load_board(snapshot.board_path, refill_zones=refill_zones)
                    edge_box = board.GetBoardEdgesBoundingBox()
                    board_bounds = (
                        Point(int(edge_box.GetX()), int(edge_box.GetY())),
                        Point(int(edge_box.GetRight()), int(edge_box.GetBottom())),
                    )
                    edge_clearance = int(
                        board.GetDesignSettings().m_CopperEdgeClearance
                    )
                    zone_count = sum(not zone.GetIsRuleArea() for zone in board.Zones())
                    native, islands = {}, {}
                    parted = cut_by and cut_pours.between(snapshot.board_path, cut_by)
                    effective_requests = {
                        name: dict(settings) for name, settings in requests.items()
                    }
                    checkpoint_contracts = []
                    for name, settings in effective_requests.items():
                        layers = settings.get(
                            "layers",
                            [
                                board.GetStandardLayerName(layer)
                                for layer in board.GetEnabledLayers().CuStack()
                            ],
                        )
                        if (
                            not isinstance(layers, list)
                            or not layers
                            or any(layer not in COPPER_LAYERS for layer in layers)
                        ):
                            raise ValueError("layers must list known copper layers")
                        zone_via_margin = 0
                        if refill_zones:
                            via = _fields(
                                settings.get("via", {}), {"size_mm", "drill_mm"}, "via"
                            )
                            via_size = mm(via.get("size_mm", 0.6))
                            clearance = mm(settings.get("clearance_mm", 0.2))
                            if via_size <= 0 or clearance < 0:
                                raise ValueError(
                                    "Via size must be positive and clearance nonnegative"
                                )
                            zone_via_margin = (via_size + 1) // 2 + clearance
                        native[name] = discover(
                            board,
                            name,
                            tuple(layers),
                            budget,
                            include_zone_access=refill_zones,
                            zone_via_margin=zone_via_margin,
                        )
                        if parted:
                            # The new plan may cut the pieces elsewhere, so they are
                            # reached at their pads and tracks only.
                            pieces = discover(
                                parted,
                                name,
                                tuple(layers),
                                budget,
                                zone_via_margin=zone_via_margin,
                                lone_pads=refill_zones,
                            )
                            if len(pieces.net.islands) > len(native[name].net.islands):
                                native[name] = pieces
                        if data.get("leave_open"):
                            native[name] = replace(
                                native[name],
                                net=self._left_open(
                                    board, native[name].net, data["leave_open"]
                                ),
                            )
                        islands[name] = native[name].net.islands
                        if name in removed_copper:
                            native[name] = replace(
                                native[name],
                                net=include_repair_contacts(
                                    board,
                                    native[name].net,
                                    removed_copper[name],
                                    budget=budget,
                                ),
                            )
                        if data.get("max_islands") is not None:
                            if (
                                len(native[name].net.islands) >= 2
                                or poses
                                or data.get("rip_up", {}).get(name)
                            ):
                                if poses or data.get("rip_up", {}).get(name):
                                    selection = CheckpointChooser.choose_transaction(
                                        original_board,
                                        native[name].net,
                                        target=name == next(iter(requests)),
                                        maximum=data["max_islands"],
                                        repair_maximum=data.get(
                                            "repair_max_islands", data["max_islands"]
                                        ),
                                        offset=data.get("checkpoint_offset", 0),
                                    )
                                else:
                                    selection = choose_checkpoint(
                                        native[name].net,
                                        maximum=data["max_islands"],
                                        offset=data.get("checkpoint_offset", 0),
                                    )
                                partial, anchors = selection.net, selection.anchors
                                window, step = search_window(
                                    anchors,
                                    tuple(settings["bounds_mm"]),
                                    data.get("checkpoint_margin_mm", 4.0),
                                    settings.get("step_mm", 0.25),
                                    len(layers),
                                    settings.get("max_cells", 250000),
                                    pitch=track_pitch(settings),
                                    access_inset=route_access_inset(settings),
                                )
                                settings["bounds_mm"] = list(window)
                                settings["step_mm"] = step
                                checkpoint_records.append(
                                    {
                                        "net": name,
                                        "index": selection.index,
                                        "count": selection.count,
                                        "islands": sorted(
                                            island.identifier
                                            for island in partial.islands
                                        ),
                                        "bounds_mm": list(window),
                                        "step_mm": step,
                                        "stage": data.get("recovery_stage", 0),
                                    }
                                )
                                local_islands = tuple(
                                    replace(
                                        island,
                                        sites=tuple(
                                            site
                                            for site in island.sites
                                            if window[0]
                                            <= site.point.x / 1e6
                                            <= window[2]
                                            and window[1]
                                            <= site.point.y / 1e6
                                            <= window[3]
                                        ),
                                    )
                                    for island in partial.islands
                                )
                                native[name] = replace(
                                    native[name],
                                    net=replace(partial, islands=local_islands),
                                )
                                physical_sites = {
                                    virtual: physical
                                    for island in partial.islands
                                    for virtual, physical in island.zone_anchors
                                }
                                bound_anchors = tuple(
                                    physical_sites.get(site, site) for site in anchors
                                )
                                if poses:
                                    bound_anchors = tuple(
                                        CheckpointChooser.original_anchor(
                                            original_board, board, name, site
                                        )
                                        for site in bound_anchors
                                    )
                                first = bound_anchors[0]
                                checkpoint_contracts.extend(
                                    RouteContract(
                                        name,
                                        first.point,
                                        first.layer,
                                        site.point,
                                        site.layer,
                                    )
                                    for site in (bound_anchors[1:] or bound_anchors)
                                )
                            else:
                                checkpoint_contracts.extend(
                                    c for c in original_contracts if c.net == name
                                )
                    for name, removals in data.get("rip_up", {}).items():
                        if data.get("max_islands") is not None and removals:
                            index = next(
                                i
                                for i, contract in enumerate(checkpoint_contracts)
                                if contract.net == name
                            )
                            checkpoint_contracts[index] = replace(
                                checkpoint_contracts[index], removals=tuple(removals)
                            )
                    saved_rules = RoutingRules.from_board(
                        board, snapshot.board_path.with_suffix(".kicad_dru")
                    )
                    del board
                    baseline = obstacles(
                        snapshot.board_path,
                        next(iter(requests)),
                        next(iter(requests.values())).get("assume_zone_refill", False),
                    )
                    settings = {
                        name: Settings(
                            raw,
                            native[name],
                            dict(baseline.copper_thicknesses),
                            board_bounds,
                            edge_clearance,
                            saved_rules,
                        )
                        for name, raw in effective_requests.items()
                    }
                    # Validate settings even for nets that are already connected.
                    for setting in settings.values():
                        setting.router(())
                    backend = NativeBackend(settings, baseline.obstacles, budget)
                    nets = tuple(item.net for item in native.values())

                    def solve(net, prior, joint=None):
                        """Plan one net around the nets already planned."""
                        return _solve_with_terminal_refinement(
                            net,
                            prior,
                            backend,
                            budget,
                            removed_copper.get(net.name),
                            rework_weights,
                            source_unchanged=not poses,
                            joint=joint,
                        )

                    solved, order_trials, joint_report = (), (), None
                    # A requested order or a rip-up already says how to proceed.
                    if data.get("orders") is None and not removed_copper:
                        joint = JointPlan(
                            nets, backend, budget, alone=data.get("joint", False)
                        )
                        joint_report = joint.report
                        if joint.order:
                            joint_nets = tuple(n for n in nets if n.name in joint.order)
                            open_nets = {n.name for n in nets if len(n.islands) > 1}
                            # An alone plan leaves the rest of the time to a last pass.
                            with budget.order_slice(reserve_alternative=True):
                                solved, order_trials = search_orders(
                                    joint_nets,
                                    budget,
                                    lambda net, prior: solve(net, prior, joint),
                                    [list(joint.order)],
                                    skip_failed=joint.search.partial,
                                )
                            if joint.search.partial:
                                boards = (
                                    joint.search.completed(
                                        joint_nets, board, joint.backend, budget
                                    )
                                    for board in solved
                                )
                                solved = tuple(
                                    board
                                    for board in boards
                                    if any(
                                        plan.net in open_nets for plan in board.plans
                                    )
                                )
                            joint_report["routed_all_nets"] = any(
                                len(board.plans) == len(nets) and not board.left_open
                                for board in solved
                            )
                    if not solved and not data.get("joint"):
                        solved, free_trials = search_orders(
                            nets,
                            budget,
                            solve,
                            data.get("orders"),
                            preferred_first=frozenset(removed_copper)
                            - {next(iter(requests))},
                        )
                        order_trials = (*order_trials, *free_trials)
                    trials.append(
                        {
                            "placement": poses,
                            "joint_plan": joint_report,
                            "orders": list(order_trials),
                            "island_counts": {
                                n: len(v.net.islands) for n, v in native.items()
                            },
                            "ignored_zone_count": baseline.ignored_zones,
                            "zone_count": zone_count,
                            "zone_connectivity": "refilled"
                            if refill_zones
                            else "unfilled",
                            "cut_off": []
                            if solved
                            else self.cut_off(
                                data,
                                snapshot.board_path,
                                effective_requests,
                                islands,
                                order_trials,
                            ),
                        }
                    )
                    for result in solved:
                        key = tuple(sorted(poses.items())), result.signature
                        if key not in seen:
                            seen.add(key)
                            candidates.append(
                                Candidate(
                                    result,
                                    poses,
                                    (*moves, *removal_changes),
                                    settings,
                                    tuple(
                                        contract
                                        for plan in result.plans
                                        for contract in (
                                            joined_contracts(
                                                native[plan.net].net, plan.parts
                                            )
                                            if plan.left_open
                                            else checkpoint_contracts
                                            if data.get("max_islands") is not None
                                            else original_contracts
                                        )
                                        if contract.net == plan.net
                                    ),
                                    placement_cost(
                                        original_board, poses, rework_weights
                                    ),
                                )
                            )
                    candidates.sort(key=lambda c: c.rank)
                    budget.pruned += max(0, len(candidates) - limits.board_beam)
                    candidates = candidates[: limits.board_beam]
                    snapshot.check()
                    if budget.limits_hit.intersection({"seconds", "path_calls"}):
                        break
            except BudgetExhausted:
                pass
            budget.finish_search()
            snapshot.check()
            result = {
                "status": "no_complete_candidate_found",
                "source_sha256": snapshot.fingerprints[snapshot.source],
                "search": budget.report(),
                "trials": trials,
                "checkpoints": checkpoint_records,
                "complete_candidates": len(candidates),
                "optimality": "not_proven",
                "source_mode": "saved_disk_snapshot",
                "scope": "partial_net_checkpoint"
                if data.get("max_islands") is not None
                else "whole_net",
                "applied": False,
                "planner_sha256": snapshot.tool_hashes,
                "limitations": [
                    "Finite grids, access sites, detour alternatives, placements and beams are sampled.",
                    "Failure or a search limit leaves feasibility unknown; no global optimum is claimed.",
                    (
                        "Search uses freshly refilled temporary zones; native closing checks refill again."
                        if refill_zones
                        else "Zones are not credited for connectivity during search; native closing checks refill them."
                    ),
                    "Supplied electrical ratings are not independently established by this planner.",
                    "Signal integrity, reference copper, component ratings and manufacturing readiness require review.",
                    "Search keeps the saved edge clearance to the outline and cut-outs; custom rules are checked by native DRC.",
                ],
            }
            rejected = []
            selected = None
            junction_path = snapshot.directory / "junction-source.kicad_pcb"
            junction_path.write_bytes(snapshot.original)
            materialized = []
            for candidate in candidates:
                junction_board = load_board(junction_path)
                for reference, (x, y, angle) in candidate.poses.items():
                    footprint = junction_board.FindFootprintByReference(reference)
                    footprint.SetPosition(pcbnew.VECTOR2I(mm(x), mm(y)))
                    footprint.SetOrientationDegrees(angle)
                changes = list(candidate.moves)
                candidate_contracts = list(candidate.contracts)
                pruned_tails = []
                try:
                    for plan in candidate.board.plans:
                        s = candidate.settings[plan.net]
                        additions, removals = junction_changes(
                            junction_board,
                            snapshot.original,
                            plan.route,
                            plan.net,
                            s.width,
                            s.size,
                            s.drill,
                            removed_copper_ids=frozenset(selected_ids),
                            segment_dimensions=plan_dimensions(plan, s),
                            prune_dangling_tails=not bool(candidate.poses),
                            merge_collinear=not bool(candidate.poses),
                            pruned_tails=pruned_tails,
                            protected_sites=tuple(
                                site
                                for contract in candidate_contracts
                                if contract.net == plan.net
                                for site in (
                                    (contract.start, contract.start_layer),
                                    (contract.end, contract.end_layer),
                                )
                            ),
                        )
                        changes.extend(additions)
                        if removals:
                            index = next(
                                (
                                    i
                                    for i, contract in enumerate(candidate_contracts)
                                    if contract.net == plan.net
                                ),
                                None,
                            )
                            if index is None:
                                raise ValueError(
                                    "A split track needs a matching net contract"
                                )
                            candidate_contracts[index] = replace(
                                candidate_contracts[index],
                                removals=(
                                    *candidate_contracts[index].removals,
                                    *removals,
                                ),
                            )
                except ValueError as error:
                    rejected.append({"cost": candidate.cost, "reason": str(error)})
                    continue
                junction_rework_cost = junction_tail_cost(pruned_tails, rework_weights)
                candidate = replace(
                    candidate, junction_rework_cost=junction_rework_cost
                )
                materialized.append((candidate, changes, candidate_contracts))
            materialized.sort(key=lambda entry: entry[0].rank)
            for candidate, changes, candidate_contracts in materialized[
                : limits.validation_candidates if validate else 1
            ]:
                evidence = None
                whole = (
                    data.get("max_islands") is None and not candidate.board.left_open
                )
                if validate and changes:
                    snapshot.check()
                    try:
                        evidence = validate_routes(
                            snapshot.source,
                            result["source_sha256"],
                            changes,
                            candidate_contracts,
                            footprint_moves=tuple(candidate.poses),
                            move_scope=move_scope,
                            require_full_nets=whole,
                        )
                    except CandidateRejected as error:
                        snapshot.check()
                        rejected.append({"cost": candidate.cost, "reason": str(error)})
                        continue
                    if evidence["status"] != "no_new_drc_violations":
                        rejected.append(
                            {
                                "cost": candidate.cost,
                                "validation": {
                                    k: v
                                    for k, v in evidence.items()
                                    if not k.startswith("_")
                                },
                            }
                        )
                        continue
                    changes.extend(evidence.pop("_zone_refill_changes", []))
                    if whole:
                        evidence["whole_net_pad_counts"] = original_pad_count
                        evidence["whole_net_connectivity"] = (
                            "all_requested_pads_connected"
                        )
                    else:
                        evidence["checkpoint_connectivity"] = (
                            "selected_copper_islands_connected"
                        )
                selected = candidate
                result.update(
                    {
                        "status": "validated_sampled_candidate"
                        if evidence
                        else "already_connected"
                        if not changes
                        else "geometric_candidate_only",
                        "scope": "whole_net" if whole else "partial_net_checkpoint",
                        "cost": candidate.cost,
                        "routing_cost": sum(
                            p.route.cost for p in candidate.board.plans
                        ),
                        "rework_cost": sum(p.rework_cost for p in candidate.board.plans)
                        + candidate.junction_rework_cost,
                        "placement_cost": candidate.placement_cost,
                        "placement": candidate.poses,
                        "order": [p.net for p in candidate.board.plans],
                        "order_selection": {
                            "method": "score_complete_trial_routings",
                            "selected": [p.net for p in candidate.board.plans],
                            "reuses_trial_routing": True,
                            "optimality": "best_validated_sampled_candidate"
                            if evidence
                            else "best_sampled_candidate",
                        },
                        "total_length_mm": sum(
                            p.route.length_mm for p in candidate.board.plans
                        ),
                        "new_via_count": sum(
                            len(p.route.vias) for p in candidate.board.plans
                        ),
                        "bend_count": sum(p.route.bends for p in candidate.board.plans),
                        "nets": [],
                    }
                )
                for plan in candidate.board.plans:
                    s = candidate.settings[plan.net]
                    payload = route_payload(
                        plan.route,
                        plan.net,
                        s.width,
                        s.size,
                        s.drill,
                        plan_dimensions(plan, s),
                    )
                    if not details:
                        payload.pop("segments")
                        payload.pop("vias")
                    payload.update(
                        pad_count=original_pad_count[plan.net],
                        electrical=s.assessment(plan.route),
                    )
                    result["nets"].append(payload)
                if evidence:
                    evidence["electrical_assessments"] = [
                        {"net": item["net"], **item["electrical"]}
                        for item in result["nets"]
                    ]
                    result["validation"] = evidence
                if include_changes:
                    result["unvalidated_campaign_changes"] = changes
                    result["route_contracts"] = [
                        {
                            "net": c.net,
                            "start": [c.start.x, c.start.y],
                            "start_layer": c.start_layer,
                            "end": [c.end.x, c.end.y],
                            "end_layer": c.end_layer,
                        }
                        for c in candidate_contracts
                    ]
                break
            if selected is None and candidates and validate:
                result["status"] = "no_validated_candidate_found"
            if rejected:
                result["rejected_candidates"] = rejected
            result["search"] = budget.report()
            snapshot.check()
        return result


plan_nets = NetPlanner()
