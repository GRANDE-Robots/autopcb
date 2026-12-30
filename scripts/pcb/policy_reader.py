"""policy_reader.py: read and check the routing policy file of a project.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any

from pcb.move_scope import MoveScope
from pcb.net_routing.model import Limits
from pcb.net_routing.native import sha
from pcb.net_routing.recovery import RecoveryPolicy
from pcb.net_routing.rework import ReworkWeights
from pcb.route_batch import SHARED_FIELDS
from pcb.route_optimizer import COPPER_LAYERS

SCHEMA = 1


class PolicyReader:
    """Reads and validates an explicit AutoPCB routing policy file.

    FORMER_KEYS are settings of older policies that nothing reads any more. A file may
    still hold them; they are left out of the policy. include_nets has no effect either,
    but is passed on so that a run can say so.
    """

    FORMER_KEYS = frozenset({"max_nets", "max_checkpoints"})

    def __call__(self, path: Path) -> tuple[dict[str, Any], str]:
        """Read an explicit policy without inventing electrical ratings.

        Outputs:
            The policy and the SHA-256 of its file. Raises ValueError with the path and
            the reason when the file cannot be used.
        """
        try:
            return PolicyReader._read(path)
        except ValueError as error:
            raise ValueError(
                f"Cannot use the routing policy {path}: {error}"
            ) from error

    @staticmethod
    def _read(path: Path) -> tuple[dict[str, Any], str]:
        """Read and check the policy; a ValueError here does not name the file yet."""
        raw = path.read_bytes()
        config = PolicyReader.fields(
            json.loads(
                raw.decode("utf-8-sig"),
                parse_constant=lambda value: (_ for _ in ()).throw(
                    ValueError(f"Non-finite JSON number: {value}")
                ),
            ),
            {
                "schema",
                "max_pins",
                "search_margin_mm",
                "include_nets",
                "exclude_nets",
                "priorities",
                "route",
                "net_overrides",
                "search",
                "recovery",
                "rework",
                "placement",
                "working_scope",
            }
            | PolicyReader.FORMER_KEYS,
            "AutoPCB configuration",
        )
        for name in PolicyReader.FORMER_KEYS:
            config.pop(name, None)
        if config.get("schema") != SCHEMA:
            raise ValueError("Unsupported AutoPCB configuration schema")
        scope = PolicyReader.fields(
            config.get("working_scope", {}),
            {"kind", "classes", "manufacturing_approved"},
            "working routing scope",
        )
        if scope:
            if (
                scope.get("kind") != "connectivity"
                or scope.get("manufacturing_approved") is not False
                or not isinstance(scope.get("classes"), list)
                or not scope["classes"]
                or any(
                    not isinstance(value, str) or not value
                    for value in scope["classes"]
                )
                or len(scope["classes"]) != len(set(scope["classes"]))
            ):
                raise ValueError(
                    "Connectivity scope requires named classes and an explicit manufacturing hold"
                )
        maximum = config.get("max_pins")
        if (
            isinstance(maximum, bool)
            or not isinstance(maximum, int)
            or not 1 <= maximum <= 20
        ):
            raise ValueError("max_pins must be an integer from 1 to 20")
        excluded = config.get("exclude_nets", [])
        if not isinstance(excluded, list) or any(
            not isinstance(n, str) or not n for n in excluded
        ):
            raise ValueError("exclude_nets must be a list of net names")
        if len(excluded) != len(set(excluded)):
            raise ValueError("exclude_nets cannot contain duplicates")
        priorities = config.get("priorities", {})
        if not isinstance(priorities, dict) or any(
            not isinstance(k, str) or isinstance(v, bool) or not isinstance(v, int)
            for k, v in priorities.items()
        ):
            raise ValueError("priorities must map net names to integer ranks")
        route = PolicyReader.fields(
            config.get("route", {}), SHARED_FIELDS | {"current_model"}, "route settings"
        )
        overrides = config.get("net_overrides", {})
        if not isinstance(overrides, dict):
            raise ValueError("net_overrides must be an object")
        for name, settings in overrides.items():
            if not isinstance(name, str) or not name:
                raise ValueError("Net override names must be nonempty strings")
            PolicyReader.fields(
                settings, SHARED_FIELDS | {"current_model"}, "net override"
            )
        layers = route.get("layers", list(COPPER_LAYERS))
        if (
            not isinstance(layers, list)
            or not layers
            or any(x not in COPPER_LAYERS for x in layers)
        ):
            raise ValueError("Route layers must list known copper layers")
        margin = config.get("search_margin_mm")
        if margin is not None and (
            isinstance(margin, bool)
            or not isinstance(margin, (int, float))
            or not math.isfinite(margin)
            or margin <= 0
        ):
            raise ValueError("search_margin_mm must be a positive finite number")
        Limits.from_config(config.get("search", {}))
        RecoveryPolicy.from_config(config.get("recovery"))
        ReworkWeights.from_config(config.get("rework"))
        MoveScope.from_config(config.get("placement"))
        if sha(path) != hashlib.sha256(raw).hexdigest():
            raise RuntimeError("AutoPCB configuration changed while being read")
        return config, hashlib.sha256(raw).hexdigest()

    @staticmethod
    def fields(value: object, allowed: set[str], label: str) -> dict[str, Any]:
        """Return the value when it is a dict with only allowed keys; otherwise raise
        ValueError naming the label and the other keys.
        """
        if not isinstance(value, dict):
            raise ValueError(f"{label} must be an object")
        if unexpected := sorted(set(value) - allowed):
            raise ValueError(f"unexpected fields in {label}: {', '.join(unexpected)}")
        return value


read_config = PolicyReader()
