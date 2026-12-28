"""controller.py: turn a full-board inventory into bounded automated search requests.

This controller prepares search work only. It does not certify an electrical
model or authorize publication of a candidate PCB.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import base64
import hashlib
import math
import zlib
from collections.abc import Collection
from copy import deepcopy
from statistics import mode

from core.compat import strict_zip
from pcb.net_routing.checkpoint import track_pitch
from pcb.net_routing.recovery import RecoveryPolicy
from pcb.net_routing.scheduler import WorkItem, schedule


class StepBound:
    """Chooses the grid step of a bounded search."""

    def __call__(
        self,
        window: tuple[float, float, float, float],
        step: float,
        layers: int,
        max_cells: int,
        pitch: float,
    ) -> float:
        """Coarsen a step until parallel tracks pack tightly and the grid is affordable.

        Tracks on a grid lie a whole number of steps apart. A step that is a whole
        fraction of their pitch wastes no room between them.

        Inputs:
            window: search bounds in mm.
            step: finest step allowed, in mm.
            layers: copper layers searched.
            max_cells: most grid cells the search may hold.
            pitch: track width plus clearance, in mm.
        Outputs:
            The step in mm: the finest fraction of the pitch that is allowed, or a step
            wider than the pitch when no fraction is.
        """
        if (
            len(window) != 4
            or any(not math.isfinite(value) for value in window)
            or window[0] >= window[2]
            or window[1] >= window[3]
            or not math.isfinite(step)
            or step <= 0
            or layers < 1
            or max_cells < layers * 4
        ):
            raise ValueError("Invalid grid bounds or cell budget")
        dx, dy = window[2] - window[0], window[3] - window[1]

        def fits(size: float) -> bool:
            """Whether a grid of this step stays within the cell limit."""
            cells = (math.floor(dx / size) + 1) * (math.floor(dy / size) + 1) * layers
            return cells <= max_cells

        # A step that was fitted and then halved may miss its fraction by rounding.
        for parts in range(math.floor(pitch / step + 0.001), 0, -1):
            result = math.ceil(pitch / parts * 1e6 - 1e-6) / 1e6
            if fits(result):
                return result
        result = step
        if not fits(result):
            # Round upward in micrometres; the finite grid remains a search heuristic.
            result = max(
                step, math.ceil(math.sqrt(dx * dy * layers / max_cells) * 1000) / 1000
            )
            while not fits(result):
                result = round(result + 0.001, 6)
        return result


bounded_step = StepBound()


class ConflictPolicy:
    """Keeps the ordinary searches of a run off the nets that they must not route.

    These are the nets on which the board contradicts its schematic and those of pairs
    that need two tracks side by side.
    """

    def __call__(
        self, policy: dict, checks: dict, pairs: Collection[dict] = ()
    ) -> dict:
        """Exclude the nets of known conflicts from a run and say why pairs stay open.

        Inputs:
            policy: routing policy.
            checks: native checks of the board, with ``parity_blocked_nets``.
            pairs: records of ``CoupledPairs``.
        Outputs:
            The policy with the nets in ``exclude_nets``, and in ``conflict_nets`` for
            the reason that the work plan gives. ``open_pairs`` has that reason for each
            net of a pair.
        """
        nets = checks.get("parity_blocked_nets")
        if nets:
            policy = {
                **policy,
                "exclude_nets": sorted({*policy.get("exclude_nets", ()), *nets}),
                "conflict_nets": nets,
            }
        if pairs:
            policy = {
                **policy,
                "open_pairs": {
                    net: f"differential pair {' / '.join(pair['nets'])}: "
                    + self._state(pair)
                    for pair in pairs
                    for net in pair["nets"]
                },
            }
        return policy

    @staticmethod
    def _state(pair: dict) -> str:
        """Why an open net of a pair is not routed now."""
        if pair["unreached"]:
            missed = {}
            for part, reason in pair["unreached"].items():
                missed.setdefault(reason, []).append(part)
            return "its tracks do not reach " + "; ".join(
                f"{', '.join(parts)}: {reason}" for reason, parts in missed.items()
            )
        if pair["legs"]:
            return "its tracks are drawn; a pad is still open"
        return pair["reason"] or "waits for its turn as a coupled pair"


conflict_policy = ConflictPolicy()


class WorkPlan:
    """Builds search requests from a board preparation and a routing policy."""

    LAYERS = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
    # The grid on which the open pads of a coupled pair are joined, where it fits.
    PAIR_STEP_MM = 0.1

    def __call__(
        self,
        preparation: dict,
        policy: dict,
        *,
        workers: int = 2,
        max_batch_nets: int = 3,
        checkpoint_offset: int = 0,
        together: Collection[str] | None = None,
    ) -> dict:
        """Schedule all ordinary unfinished nets; expose every deferred high-speed
        net.

        Inputs:
            together: the nets that the ``opening`` rounds plan. None for all, when
                there are at least two.
        Outputs:
            ``rounds`` of requests for nearby nets, ``opening`` rounds that
            each plan every net together over the whole board, the nets left out with
            the reason, and island counts by net. Each request carries as ``mend`` a
            search for the nets whose pours its tracks may cut apart.
        """
        if not isinstance(preparation, dict) or not isinstance(policy, dict):
            raise ValueError("A board preparation and routing policy are required")
        if (
            isinstance(checkpoint_offset, bool)
            or not isinstance(checkpoint_offset, int)
            or checkpoint_offset < 0
        ):
            raise ValueError("Checkpoint offset must be a nonnegative integer")
        board_work = preparation.get("work", {})
        work = board_work.get("items", [])
        maximum = policy.get("max_pins", 3)
        if (
            isinstance(maximum, bool)
            or not isinstance(maximum, int)
            or not 2 <= maximum <= 20
        ):
            raise ValueError(
                "Routing checkpoints require a maximum of at least two islands"
            )
        reasons = self._reasons(preparation, policy)
        items = []
        blocked = {}
        for raw in work:
            item = WorkItem(
                raw["name"], raw["priority"], tuple(raw["window"]), raw["island_count"]
            )
            if item.name in reasons:
                blocked[item.name] = reasons[item.name]
            else:
                items.append(item)
        if len({item.name for item in items}) + len(blocked) != len(work):
            raise ValueError("Board work contains duplicate net names")
        for name, parts in board_work.get("unplaced", {}).items():
            blocked[name] = "place these parts on the board first: " + ", ".join(parts)
        rounds = []
        # Preserve subsystem priority even when unrelated windows happen to overlap.
        for priority in sorted({item.priority for item in items}):
            for round_ in schedule(
                tuple(item for item in items if item.priority == priority),
                workers=workers,
                max_batch_nets=max_batch_nets,
            ):
                requests = []
                for batch in round_.batches:
                    request = self._request(
                        [item.name for item in batch.items], batch.window, policy
                    )
                    requests.append(
                        {
                            **request,
                            "max_islands": maximum,
                            "checkpoint_offset": checkpoint_offset,
                            "recovery_stage": 0,
                            "recovery_bounds_mm": list(
                                preparation.get(
                                    "board_bounds_mm", request["shared"]["bounds_mm"]
                                )
                            ),
                        }
                    )
                rounds.append(requests)
        opening = []
        bounds = preparation.get("board_bounds_mm")
        most = RecoveryPolicy.from_config(policy.get("recovery")).max_cells
        names = [i.name for i in items if together is None or i.name in together]
        if bounds and max_batch_nets > 1 and len(names) >= (1 if together else 2):
            opening = self._opening(self._request(names, bounds, policy), most)
        if bounds:
            mend = self._mend(preparation, policy, reasons)
            for request in (r for round_ in (*opening, *rounds) for r in round_):
                request.update(mend)
        return {
            "opening": opening,
            "rounds": rounds,
            "blocked_nets": blocked,
            "island_counts": {item.name: item.island_count for item in items},
            "legacy_include_list_ignored": bool(policy.get("include_nets")),
        }

    def pair(self, preparation: dict, policy: dict, pair: dict) -> dict:
        """Build the request that draws a coupled pair, or that joins the pads which its
        legs leave open.

        Inputs:
            preparation, policy: as for the other requests.
            pair: record of ``CoupledPairs``.
        Outputs:
            A request for both nets over the whole board. With legs it plans the nets
            that are still open together, as wide as the pair and around their pads. It
            leaves the parts open that the legs miss by far.
        """
        mend = self._mend(preparation, policy, self._reasons(preparation, policy))
        if not pair["legs"]:
            request = self._request(
                pair["nets"], preparation["board_bounds_mm"], policy
            )
            return {**request, **mend}
        left = [i for i in preparation["work"]["items"] if i["name"] in pair["nets"]]
        lefts, tops, rights, bottoms = zip(*(item["window"] for item in left))
        window = min(lefts), min(tops), max(rights), max(bottoms)
        request = self._request([item["name"] for item in left], window, policy)
        layers = request["shared"].get("layers", self.LAYERS)
        most = RecoveryPolicy.from_config(policy.get("recovery")).max_cells
        width = pair["width_nm"] / 1e6
        pitch = width + pair["clearance_nm"] / 1e6
        step = bounded_step(window, self.PAIR_STEP_MM, len(layers), most, pitch)
        mates = dict(zip(pair["nets"], reversed(pair["nets"])))
        for net in request["nets"]:
            mate = {
                "net": mates[net["name"]],
                "clearance_mm": pair["mate_nm"] / 1e6,
            }
            net.update(mate=mate, width_mm=width, step_mm=step, max_cells=most)
        missed = [name for part in pair["unreached"] for name in part.split(" and ")]
        return {**request, "joint": True, "leave_open": missed, **mend}

    @staticmethod
    def _reasons(preparation: dict, policy: dict) -> dict[str, str]:
        """The nets that the ordinary searches leave out, with the reason."""
        unqualified = preparation.get("unqualified_nets")
        if not isinstance(unqualified, list) or any(
            not isinstance(name, str) or not name for name in unqualified
        ):
            raise ValueError(
                "Net qualification classification is required before scheduling"
            )
        return {
            **dict.fromkeys(
                unqualified,
                "protected: its net class is not in the policy's working_scope",
            ),
            **dict.fromkeys(
                preparation.get("reference_copper", {}).get("high_speed_nets", ()),
                "belongs to a differential pair; declare the pair in "
                "autopcb.project.json, with high_speed_reviewed set to true, and let "
                "route use both nets",
            ),
            **dict.fromkeys(
                policy.get("exclude_nets", ()), "excluded by routing policy"
            ),
            **dict.fromkeys(
                policy.get("conflict_nets", ()),
                "the schematic gives one of its pads another net; "
                "update the board from the schematic first",
            ),
            **policy.get("open_pairs", {}),
        }

    def _mend(self, preparation: dict, policy: dict, reasons: Collection[str]) -> dict:
        """The search for the nets whose pours new tracks may cut apart.

        Inputs:
            reasons: nets that no search may route.
        Outputs:
            The field ``mend`` of a request; empty when there is no such net.
        """
        work = preparation["work"]
        refused = {*reasons, *work.get("unplaced", ()), *work.get("blocked_nets", ())}
        poured = [name for name in work.get("poured_nets", ()) if name not in refused]
        if not poured:
            return {}
        most = RecoveryPolicy.from_config(policy.get("recovery")).max_cells
        request = self._request(poured, preparation["board_bounds_mm"], policy)
        rounds = self._opening(request, most)
        return {"mend": rounds[-1][0]} if rounds else {}

    @staticmethod
    def _opening(request: dict, most: int) -> list[list[dict]]:
        """Plan all nets of a request together, on a coarse grid before a fine one.

        Planning them together needs one grid for all. It is fitted to the track pitch
        that most of the nets have. Two steps to a pitch are enough for most gaps and
        take a fraction of the time of the policy's step.

        Inputs:
            request: the nets and their settings.
            most: cells that one grid may have when none fits the nets' own limits.
        Outputs:
            One round per grid. None when two tracks one pitch apart would need more
            cells than that.
        """
        nets = [{**request["shared"], **net} for net in request["nets"]]
        pitch = mode(track_pitch(net) for net in nets)
        finest = max(net["step_mm"] for net in nets)
        layers = max(len(net.get("layers", WorkPlan.LAYERS)) for net in nets)
        window = tuple(request["shared"]["bounds_mm"])

        def grids(cells: int) -> list[float]:
            """Steps of the grids within a cell limit, the coarsest first."""
            steps = {
                bounded_step(window, step, layers, cells, pitch)
                for step in (finest, max(finest, pitch / 2))
            }
            # A fitted step is rounded up to a whole nanometre.
            widest = max(finest, pitch + 1e-6)
            return sorted((step for step in steps if step <= widest), reverse=True)

        changes = [
            {"step_mm": step}
            for step in grids(min(net.get("max_cells", 250000) for net in nets))
        ] or [{"step_mm": step, "max_cells": most} for step in grids(most)[:1]]
        return [
            [
                {
                    **request,
                    "nets": [{**net, **change} for net in request["nets"]],
                    "joint": True,
                }
            ]
            for change in changes
        ]

    def _request(self, names: list[str], window, policy: dict) -> dict:
        """Build the settings that every search request carries.

        Inputs:
            names: nets to search.
            window: search bounds in mm.
            policy: routing policy.
        """
        shared = deepcopy(policy.get("route", {}))
        # KiCad stores coordinates as integer nanometres; remove only binary
        # floating-point noise introduced by window arithmetic.
        shared["bounds_mm"] = [round(value, 6) for value in window]
        nets = []
        for name in names:
            fields = deepcopy(policy.get("net_overrides", {}).get(name, {}))
            if "bounds_mm" in fields:
                raise ValueError(
                    f"Per-net bounds override the scheduled window: {name}"
                )
            layers = fields.get(
                "layers",
                shared.get("layers", list(self.LAYERS)),
            )
            cells = fields.get("max_cells", shared.get("max_cells", 250000))
            if (
                not isinstance(layers, list)
                or not layers
                or not isinstance(cells, int)
                or cells < 1
            ):
                raise ValueError(f"Invalid layer or grid settings for {name}")
            # The checkpoint engine adapts grid size after shrinking to selected
            # islands, retaining fine resolution where possible.
            fields["step_mm"] = fields.get("step_mm", shared.get("step_mm", 0.25))
            nets.append({"name": name, **fields})
        return {
            "shared": shared,
            "nets": nets,
            "search": deepcopy(policy.get("search", {})),
            "rework": deepcopy(policy.get("rework", {})),
            "placement": deepcopy(policy.get("placement", {})),
        }


make_work_plan = WorkPlan()


class NewStyleIssues:
    """Finds the routing-style defects a candidate adds to a board."""

    def __call__(self, before, after) -> tuple[str, ...]:
        """Do not introduce new geometry/editability defects into a candidate."""
        names = (
            "non_octilinear",
            "arcs",
            "invalid_bends",
            "redundant_joints",
            "staircases",
            "locked_items",
            "grouped_items",
            "ambiguous",
        )
        return tuple(
            name
            for name in names
            if set(getattr(after, name)) - set(getattr(before, name))
        )

    @staticmethod
    def tracks(before, after, audit) -> list[list[str]]:
        """The tracks of each new bend, joint or staircase against the style rules.

        Inputs:
            before, after: the reports on both boards with stable identities.
            audit: the report that ``after`` was made from, with the tracks' UUIDs.
        """
        return [
            list(found.item_ids)
            for name in ("invalid_bends", "redundant_joints", "staircases")
            for item, found in strict_zip(getattr(after, name), getattr(audit, name))
            if item not in getattr(before, name)
        ]


new_style_issues = NewStyleIssues()


class CheckpointEncoder:
    """Packs a candidate board with its input identity into a resumable checkpoint."""

    def __call__(
        self, board: bytes, inputs: dict[str, str], tools: dict[str, str], policy: str
    ) -> dict:
        """Keep a resumable candidate and its immutable input identity together."""
        if not isinstance(board, bytes) or len(board) > 128 * 1024 * 1024:
            raise ValueError("Invalid checkpoint board")
        return {
            "candidate_sha256": hashlib.sha256(board).hexdigest(),
            "candidate_zlib_base64": base64.b64encode(zlib.compress(board)).decode(
                "ascii"
            ),
            "inputs": dict(inputs),
            "tools": dict(tools),
            "policy": policy,
        }


encode_checkpoint = CheckpointEncoder()


class CheckpointDecoder:
    """Unpacks a saved checkpoint after checking its input identity and hash."""

    CHANGED = "changed since this preview was made. Route the board again."

    @classmethod
    def changed_files(cls, before: dict[str, str], after: dict[str, str]) -> str:
        """Name up to three files whose hash differs, and count the others.

        Inputs:
            before, after: SHA-256 of each input file by its name.
        """
        names = sorted(
            name for name in {*before, *after} if before.get(name) != after.get(name)
        )
        more = f" and {len(names) - 3} more" if len(names) > 3 else ""
        verb = "has" if len(names) == 1 else "have"
        return f"{', '.join(names[:3])}{more} {verb} {cls.CHANGED}"

    def __call__(
        self,
        checkpoint: dict,
        inputs: dict[str, str],
        tools: dict[str, str],
        policy: str,
        *,
        allow_tool_changes: bool = False,
    ) -> bytes:
        """Decode an untrusted candidate; renewal still requires native verification.

        Source and policy changes always reject reuse. Only explicit renewal may
        cross a code revision; callers must revalidate and build a new work queue.
        """
        if (before := checkpoint.get("inputs") or {}) != inputs:
            raise RuntimeError(self.changed_files(before, inputs))
        if checkpoint.get("policy") != policy:
            raise RuntimeError(f"The routing settings have {self.CHANGED}")
        if checkpoint.get("tools") != tools and not allow_tool_changes:
            raise RuntimeError(
                "Routing tools changed; use run --renew RUN_ID to revalidate the preview with current code"
            )
        try:
            encoded = checkpoint["candidate_zlib_base64"]
            if not isinstance(encoded, str) or len(encoded) > 180 * 1024 * 1024:
                raise ValueError("Invalid compressed board")
            compressed = base64.b64decode(encoded, validate=True)
            decoder = zlib.decompressobj()
            board = decoder.decompress(compressed, 128 * 1024 * 1024 + 1)
            if len(board) > 128 * 1024 * 1024 or not decoder.eof or decoder.unused_data:
                raise ValueError("Invalid compressed board")
        except (KeyError, TypeError, ValueError, zlib.error) as error:
            raise RuntimeError("Routing candidate checkpoint is invalid") from error
        if hashlib.sha256(board).hexdigest() != checkpoint.get("candidate_sha256"):
            raise RuntimeError("Routing candidate checkpoint hash does not match")
        return board


decode_checkpoint = CheckpointDecoder()


class CheckpointRebinder:
    """Moves a checkpoint to new inputs when the saved board is the retained
    candidate."""

    def __call__(
        self,
        checkpoint: dict,
        board: bytes,
        inputs: dict[str, str],
        tools: dict[str, str],
        policy: str,
        board_key: str | None = None,
        *,
        allow_rule_changes: bool = False,
    ) -> dict:
        """Continue only when the saved board is exactly the retained candidate."""
        if not isinstance(allow_rule_changes, bool):
            raise ValueError("Rule adoption must be explicitly boolean")
        if board_key is None:
            boards = [
                key for key in inputs if key.endswith(".kicad_pcb") and "/" not in key
            ]
            if len(boards) != 1:
                raise ValueError("Checkpoint must identify one PCB source")
            board_key = boards[0]
        allowed = {board_key}
        if allow_rule_changes:
            allowed.add(board_key.removesuffix(".kicad_pcb") + ".kicad_dru")
        old = checkpoint.get("inputs")
        if (
            not isinstance(old, dict)
            or old.keys() != inputs.keys()
            or any(old[key] != inputs[key] for key in inputs if key not in allowed)
            or inputs.get(board_key) != hashlib.sha256(board).hexdigest()
        ):
            raise RuntimeError("Saved-preview adoption changed another input")
        candidate = decode_checkpoint(
            checkpoint, old, tools, policy, allow_tool_changes=True
        )
        if board != candidate:
            raise RuntimeError("Saved board is not the exact retained preview")
        return {**checkpoint, "inputs": dict(inputs), "tools": dict(tools)}


rebind_exact_saved_checkpoint = CheckpointRebinder()
