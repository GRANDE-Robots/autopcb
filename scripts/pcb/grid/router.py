"""router.py: plan octilinear track and via candidates on a conservative grid.

This is a geometric optimizer, not an electrical or manufacturing verifier.
Native KiCad DRC and connectivity checks are required before using a result.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import math
from collections import OrderedDict
from collections.abc import Set
from copy import copy
from typing import Callable
from typing import ClassVar
from typing import Iterable
from pcb.grid.chains import ChainRules
from pcb.grid.clearance import EdgeClearance
from pcb.grid.copper import COPPER_LAYERS
from pcb.grid.copper import PadCopper
from pcb.grid.direct import DirectRoutes
from pcb.grid.escapes import GridEscapes
from pcb.grid.headings import DIRECTIONS
from pcb.grid.joins import OffGridJoins
from pcb.grid.obstacle import Obstacle
from pcb.grid.off_grid import OffGridRoutes
from pcb.grid.points import Point
from pcb.grid.raster import CellRaster
from pcb.grid.raster import Coverage
from pcb.grid.route import Route
from pcb.grid.route import Weights
from pcb.grid.search import CellSearch
from pcb.grid.two_via import TwoViaRoutes
from pcb.grid.units import mm


class GridRouter(
    CellRaster,
    EdgeClearance,
    ChainRules,
    GridEscapes,
    DirectRoutes,
    TwoViaRoutes,
    OffGridJoins,
    OffGridRoutes,
    CellSearch,
):
    """Search one net over a bounded grid; every layer transition is a through via."""

    # Eight bytes each, 320 MB together.
    AIMED_CELLS: ClassVar = 4 * 10**7

    # Expanding a search state takes about as long as settling this many cells of a
    # relaxed map: 30 against 2.6 microseconds at 2.1 GHz.
    STATE_WORK: ClassVar = 12

    def __init__(
        self,
        lower: Point,
        upper: Point,
        step: int,
        layers: tuple[str, ...],
        net: str,
        width: int,
        clearance: int,
        via_size: int,
        via_drill: int,
        obstacles: Iterable[Obstacle] = (),
        weights: Weights = Weights(),
        guide: tuple[Point, ...] = (),
        max_expansions: int = 200_000,
        max_cells: int = 1_000_000,
        allow_new_vias: bool = True,
        allowed_reused_vias: set[Point] | None = None,
        layer_penalties: dict[str, float] | None = None,
        forbid_staircase: bool = False,
        min_segment_length: int = 0,
        gentle_turns: bool = False,
        initial_directions: frozenset[int] | None = None,
        final_directions: frozenset[int] | None = None,
        enforce_endpoint_spacing: bool = False,
        topology_heuristic: bool = False,
        heuristic_weight: float = 1.0,
        check_budget: Callable[..., None] | None = None,
        profile=None,
        first_feasible: bool = False,
        pad_copper: PadCopper = PadCopper(),
        coverage: Coverage | None = None,
        straight_vias: bool = False,
        slack: int = 0,
    ) -> None:
        """Build the grid and mark the cells the obstacles block.

        Inputs:
            lower, upper: Corners of the routing bounds in nanometres.
            step: Grid pitch in nanometres.
            layers: Distinct copper layers the search may use.
            net: Net being routed; same-net copper is not an obstacle.
            width: Track width in nanometres.
            clearance: Copper clearance in nanometres.
            via_size, via_drill: Via diameter and drill in nanometres.
            obstacles: Copper and keepouts to avoid.
            weights: Cost weights of the search.
            guide: Symmetry guide polyline, required when the symmetry weight is set.
            max_expansions: Limit on search states expanded by one search.
            max_cells: Limit on grid cells over all layers.
            allow_new_vias: Whether the search may add vias.
            allowed_reused_vias: Positions of existing same-net vias that may be
                reused, or None to allow every one.
            layer_penalties: Extra cost per millimetre of track by layer.
            forbid_staircase: Reject diagonal, cardinal, diagonal staircases away from
                same-net pad copper.
            min_segment_length: Shortest segment between bends in nanometres.
            gentle_turns: Also refuse 135-degree turns outside pad copper; 90-degree
                turns and reversals are always refused there.
            initial_directions, final_directions: Headings (indices into DIRECTIONS)
                allowed for the first and last segment, or None for any.
            enforce_endpoint_spacing: Apply min_segment_length to the first and last
                segment too.
            topology_heuristic: Use a relaxed multilayer cost bound to guide the
                search, also instead of guessing a detour over two vias first.
            heuristic_weight: Factor of at least 1 applied to the search estimate.
            check_budget: Called periodically, with the work of the search since the
                last call in cells of a relaxed map; raising SearchBudgetExceeded ends
                the search.
            profile: Optional rule profile that supplies per-segment widths and
                clearances.
            first_feasible: Prefer a feasible route found quickly, by direct paths
                and without cost refinement off the grid, over the cheapest one.
            pad_copper: Same-net pad copper boxes.
            coverage: Cells found by earlier routers with the same bounds and step.
            straight_vias: Go on in the same heading behind a new via.
            slack: Distance in nanometres by which the cells may be nearer to other
                copper and to the bounds than the rules allow. With one step of it the
                free cells of a proof hold a path wherever there is a legal one.
        Outputs:
            Raises ValueError for an invalid dimension, option, layer or bounds, or a
            grid larger than max_cells.
        """
        penalties = layer_penalties or {}
        self._check_search(
            (lower, upper, step, width, clearance, via_size, via_drill),
            layers,
            net,
            (max_expansions, max_cells),
            weights,
            guide,
            penalties,
        )
        self.lower, self.upper, self.step = lower, upper, step
        self.layers, self.net = layers, net
        self.width, self.clearance, self.slack = width, clearance, slack
        self.profile = profile
        self.via_size, self.via_drill = via_size, via_drill
        self.allow_new_vias = allow_new_vias
        self._set_turn_rules(
            forbid_staircase,
            min_segment_length,
            gentle_turns,
            straight_vias,
            initial_directions,
            final_directions,
        )
        self._set_search_options(
            enforce_endpoint_spacing,
            first_feasible,
            topology_heuristic,
            heuristic_weight,
        )
        self.pad_copper = pad_copper
        self.check_budget = check_budget or (lambda work=0: None)
        self.layer_penalties = dict(penalties)
        self.weights, self.guide, self.max_expansions = weights, guide, max_expansions
        self.max_cells = max_cells
        self._start_grid(pad_copper, coverage)
        self._add(tuple(obstacles), allowed_reused_vias)

    @staticmethod
    def _check_search(
        dimensions: tuple,
        layers: tuple[str, ...],
        net: str,
        limits: tuple[int, int],
        weights: Weights,
        guide: tuple[Point, ...],
        penalties: dict[str, float],
    ) -> None:
        """Refuse an invalid dimension, layer, net, bound, limit, weight or penalty.

        Inputs:
            dimensions: (lower, upper, step, width, clearance, via_size, via_drill).
            limits: (max_expansions, max_cells).
            The other arguments are those of the router.
        """
        lower, upper, step, width, clearance, via_size, via_drill = dimensions
        max_expansions, max_cells = limits
        if step <= 0 or width <= 0 or clearance < 0:
            raise ValueError(
                "Grid step and width must be positive and clearance nonnegative"
            )
        if via_drill <= 0 or via_size <= via_drill:
            raise ValueError("Via size must exceed its positive drill diameter")
        if not net or not layers or len(set(layers)) != len(layers):
            raise ValueError("A net and distinct copper layers are required")
        if any(layer not in COPPER_LAYERS for layer in layers):
            raise ValueError("Unknown copper layer")
        if (
            lower.x >= upper.x
            or lower.y >= upper.y
            or max_expansions < 1
            or max_cells < 1
        ):
            raise ValueError("Invalid routing bounds or search limits")
        if weights.symmetry and not guide:
            raise ValueError("A symmetry weight requires a guide")
        if any(layer not in COPPER_LAYERS for layer in penalties) or any(
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or value < 0
            for value in penalties.values()
        ):
            raise ValueError(
                "Layer penalties must be nonnegative finite costs per millimetre"
            )

    def _set_turn_rules(
        self,
        forbid_staircase: bool,
        min_segment_length: int,
        gentle_turns: bool,
        straight_vias: bool,
        initial_directions: frozenset[int] | None,
        final_directions: frozenset[int] | None,
    ) -> None:
        """Check and keep the rules on turns, segment lengths and endpoint headings."""
        if not isinstance(forbid_staircase, bool):
            raise ValueError("forbid_staircase must be true or false")
        self.forbid_staircase = forbid_staircase
        if (
            isinstance(min_segment_length, bool)
            or not isinstance(min_segment_length, int)
            or min_segment_length < 0
        ):
            raise ValueError("min_segment_length must be a nonnegative distance")
        self.min_segment_length = min_segment_length
        if not isinstance(gentle_turns, bool):
            raise ValueError("gentle_turns must be true or false")
        self.gentle_turns = gentle_turns
        self.straight_vias = straight_vias
        for allowed in (initial_directions, final_directions):
            if allowed is not None and (
                not allowed
                or any(
                    isinstance(item, bool)
                    or not isinstance(item, int)
                    or item not in range(8)
                    for item in allowed
                )
            ):
                raise ValueError(
                    "Endpoint directions must be nonempty sets of headings 0 to 7"
                )
        self.initial_directions = initial_directions
        self.final_directions = final_directions
        # Memory and heading of the chain that reaches the start, when it is known.
        self.initial_chain: tuple[int, int] | None = None

    def _set_search_options(
        self,
        enforce_endpoint_spacing: bool,
        first_feasible: bool,
        topology_heuristic: bool,
        heuristic_weight: float,
    ) -> None:
        """Check and keep the options that change how a search goes on."""
        if not isinstance(enforce_endpoint_spacing, bool):
            raise ValueError("enforce_endpoint_spacing must be true or false")
        self.enforce_endpoint_spacing = enforce_endpoint_spacing
        if not isinstance(first_feasible, bool):
            raise ValueError("first_feasible must be true or false")
        self.first_feasible = first_feasible
        if not isinstance(topology_heuristic, bool):
            raise ValueError("topology_heuristic must be true or false")
        if (
            isinstance(heuristic_weight, bool)
            or not isinstance(heuristic_weight, (int, float))
            or not math.isfinite(heuristic_weight)
            or heuristic_weight < 1
        ):
            raise ValueError("heuristic_weight must be finite and at least 1")
        self.topology_heuristic, self.heuristic_weight = (
            topology_heuristic,
            heuristic_weight,
        )

    def _start_grid(self, pad_copper: PadCopper, coverage: Coverage | None) -> None:
        """Lay out the grid with no copper but the pads of the net, and empty
        caches."""
        lower, upper, step = self.lower, self.upper, self.step
        layers = self.layers
        self.nx = (upper.x - lower.x) // step + 1
        self.ny = (upper.y - lower.y) // step + 1
        if self.nx * self.ny * len(layers) > self.max_cells:
            raise ValueError(
                "Grid exceeds max_cells; increase the step or reduce the bounds"
            )
        self.blocked: dict[str, set[tuple[int, int]]] = {
            layer: set() for layer in layers
        }
        self._pad_cells = {
            (layers.index(shape.layer), x, y)
            for shape in pad_copper.shapes
            if shape.layer in layers
            for x, y in shape.cells(lower, step, self.nx, self.ny)
        }
        # Cells on this net's tracks and vias, where a chain may go on unseen.
        self._net_copper_cells: set[tuple[int, int, int]] = set()
        self.via_blocked: set[tuple[int, int]] = set()
        self.existing_vias: dict[tuple[int, int], set[str]] = {}
        self.foreign_obstacles: dict[str, list[Obstacle]] = {
            layer: [] for layer in layers
        }
        self._topology_cache = OrderedDict()
        # Grid accesses of the off-grid endpoint now being searched; one
        # relaxed map from all of them bounds the cost to each.
        self._goal_seeds: frozenset[tuple[int, int, int]] = frozenset()
        self._edge_cache = OrderedDict()
        # Dense searches revisit the same physical edge with many headings.
        # Scale this cache with the actual grid, while bounding memory per router.
        self._edge_cache_limit = max(
            8192, min(65536, self.nx * self.ny * len(layers) // 16)
        )
        self._spatial = {layer: {} for layer in layers}
        self._spatial_step = mm(2)
        self._obstacles: tuple[Obstacle, ...] = ()
        self._coverage = Coverage() if coverage is None else coverage

    @property
    def track_edge(self) -> int:
        """Least distance, in nm, from a cell of a track to the bounds."""
        return self.clearance + math.ceil(self.width / 2) - self.slack

    @property
    def via_edge(self) -> int:
        """Least distance, in nm, from a cell of a via to the bounds."""
        return self.clearance + math.ceil(self.via_size / 2) - self.slack

    def with_own_copper(
        self, copper: tuple[Obstacle, ...], reused_vias: Set[Point] | None
    ) -> GridRouter:
        """The same router with more copper of its own net.

        It shares the masks and checks of other nets' copper, which take most of the
        time to set up.

        Inputs:
            copper: Copper of the net. Raises ValueError for that of another net or a
                keepout.
            reused_vias: Positions of vias among them that a track may change layers
                at; None for all.
        """
        if any(o.net != self.net or o.kind == "keepout" for o in copper):
            raise ValueError("Only copper of the router's own net can be added")
        router = copy(self)
        router.__dict__.pop("islands", None)
        router._topology_cache = OrderedDict()
        router._net_copper_cells = set(self._net_copper_cells)
        router.via_blocked = set(self.via_blocked)
        router.existing_vias = {
            cell: set(layers) for cell, layers in self.existing_vias.items()
        }
        router._add(copper, reused_vias)
        return router

    def aim_at(self, goals: Iterable[tuple[Point, str]]) -> None:
        """Estimate the cost from every cell to the nearest of several goals.

        The complete map then guides the searches that end at one of them, from any
        start. It is kept for the next time, with others of up to ``AIMED_CELLS``
        together. ``goals`` are grid points with their layers.
        """
        from pcb.topology_bound import relaxed_costs

        cells = sorted(
            (*self._index(place), self.layers.index(layer)) for place, layer in goals
        )
        self._goal_seeds = frozenset(cells)
        if self._goal_seeds not in self._topology_cache:
            self._topology_cache[self._goal_seeds] = relaxed_costs(
                self, cells[0], more_goals=tuple(cells[1:])
            )
            size = self.nx * self.ny * len(self.layers)
            while len(self._topology_cache) > max(1, self.AIMED_CELLS // size):
                self._topology_cache.popitem(last=False)
        self._topology_cache.move_to_end(self._goal_seeds)

    def least_cost(self, start: Point, layer: str) -> float:
        """A lower bound of the cost from a grid point to the goals last aimed at."""
        x, y = self._index(start)
        area = self.nx * self.ny
        cell = self.layers.index(layer) * area + y * self.nx + x
        return self._topology_cache[self._goal_seeds][cell]

    def _index(self, point: Point) -> tuple[int, int]:
        """Grid cell (x, y) of an on-grid point.

        Raises ValueError when the point is off the grid or outside the bounds.
        """
        dx, dy = point.x - self.lower.x, point.y - self.lower.y
        if dx % self.step or dy % self.step:
            raise ValueError("Endpoint is not on the specified grid")
        x, y = dx // self.step, dy // self.step
        if not (0 <= x < self.nx and 0 <= y < self.ny):
            raise ValueError("Endpoint is outside routing bounds")
        return x, y

    def _point(self, x: int, y: int) -> Point:
        """Board position of grid cell (x, y)."""
        return Point(self.lower.x + x * self.step, self.lower.y + y * self.step)

    def _inside(self, x: int, y: int, margin: int) -> bool:
        # Relative integer coordinates are exactly equivalent to creating a
        # Point and checking the absolute bounds, without a per-cell allocation.
        """Whether a grid cell lies inside the routing bounds.

        Inputs:
            x, y: Grid cell indices.
            margin: Least distance in nanometres from the cell to the bounds.
        """
        return (
            margin <= x * self.step <= self.upper.x - self.lower.x - margin
            and margin <= y * self.step <= self.upper.y - self.lower.y - margin
        )

    def _inside_point(self, p: Point, margin: int) -> bool:
        """Whether a point lies inside the routing bounds.

        Inputs:
            p: Position in nanometres.
            margin: Least distance in nanometres from the point to the bounds.
        """
        return (
            self.lower.x + margin <= p.x <= self.upper.x - margin
            and self.lower.y + margin <= p.y <= self.upper.y - margin
        )

    @staticmethod
    def _direction(a: Point, b: Point) -> int:
        """Heading of a straight segment.

        Outputs:
            The index into DIRECTIONS of the direction from a to b. Raises ValueError
            for a zero-length segment or one that is neither axis-parallel nor at
            45 degrees.
        """
        dx, dy = b.x - a.x, b.y - a.y
        if not dx and not dy:
            raise ValueError("Zero-length route segment")
        if dx and dy and abs(dx) != abs(dy):
            raise ValueError("Route segment is not an axis or 45-degree line")
        return DIRECTIONS.index(((dx > 0) - (dx < 0), (dy > 0) - (dy < 0)))

    def route(
        self,
        start: Point,
        start_layer: str,
        end: Point,
        end_layer: str,
        *,
        _expansion_budget: int | None = None,
        candidate_check: Callable[[Route], bool] | None = None,
    ) -> Route:
        """Find a route between two points whose straight runs keep every clearance.

        The search looks at one step at a time, but a rule for a region holds for the
        whole run that touches it. When a run needs more clearance than its steps, the
        search is repeated with the clearances of all regions.

        Inputs:
            start, start_layer, end, end_layer: Endpoints in nanometres and their layers.
            _expansion_budget: Cap on the states a search may expand, or None for
                max_expansions.
            candidate_check: Optional test that accepts or rejects a complete route.
        Outputs:
            The route found. Raises like ``_route``.
        """
        ends = start, start_layer, end, end_layer
        options = {
            "_expansion_budget": _expansion_budget,
            "candidate_check": candidate_check,
        }
        found = self._route(*ends, **options)
        profile = self.profile
        if (
            profile is None
            or profile.anywhere is None
            or all(
                self.edge_clear(run.start, run.end, run.layer)
                for run in self._runs(found.segments)
            )
        ):
            return found
        try:
            self.profile = profile.anywhere
            self._edge_cache.clear()
            return self._route(*ends, **options)
        finally:
            self.profile = profile
            self._edge_cache.clear()
