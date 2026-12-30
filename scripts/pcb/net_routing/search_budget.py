"""search_budget.py: apply runtime search limits to routing requests.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import math


class SearchBudget:
    """Applies runtime search limits to routing requests."""

    def __call__(
        self, requests: list[dict], limits: dict, seconds: float | None = None
    ) -> None:
        """Override bounded search controls without changing physical rules or costs.

        A request that plans its nets together keeps its grid, which was fitted to the
        limits when it was made.

        Inputs:
            requests: requests to change in place, with the searches that join their
                cut pours.
            limits: grid cells, expansions, grid step or heuristic weight.
            seconds: time for each search; None keeps the time it has.
        """
        ceilings = {"max_cells": 8_000_000, "max_expansions": 2_000_000}
        ranges = {"step_mm": (0.025, 0.5), "heuristic_weight": (1.0, 20.0)}
        if not isinstance(limits, dict) or set(limits) - (set(ceilings) | set(ranges)):
            raise ValueError("Invalid runtime search budget")
        for key, value in limits.items():
            if key in ceilings:
                valid = (
                    not isinstance(value, bool)
                    and isinstance(value, int)
                    and 1 <= value <= ceilings[key]
                )
            else:
                valid = (
                    not isinstance(value, bool)
                    and isinstance(value, (int, float))
                    and math.isfinite(value)
                    and ranges[key][0] <= value <= ranges[key][1]
                )
            if not valid:
                raise ValueError("Invalid runtime search budget")
        mends = [request["mend"] for request in requests if "mend" in request]
        for request in (*requests, *mends):
            if seconds is not None:
                request.setdefault("search", {})["seconds"] = seconds
            fitted = {"max_cells", "step_mm"} if "joint" in request else set()
            for options in (request.setdefault("shared", {}), *request.get("nets", [])):
                updated = {k: v for k, v in limits.items() if k not in fitted}
                if "step_mm" in updated and "step_mm" in options:
                    current = options["step_mm"]
                    if (
                        isinstance(current, bool)
                        or not isinstance(current, (int, float))
                        or not math.isfinite(current)
                        or current <= 0
                    ):
                        raise ValueError("Invalid existing search grid")
                    # A runtime grid ceiling must not undo stage-two refinement or
                    # a deliberately finer maintained per-net escape grid.
                    updated["step_mm"] = min(current, limits["step_mm"])
                options.update(updated)


apply_search_budget = SearchBudget()
