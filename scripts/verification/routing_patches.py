"""routing_patches.py: replace a name in every module of a routing run for tests.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from unittest import mock

from pcb.net_routing import (
    attempt_summary,
    branch_checks,
    lookahead,
    native_preview,
    pair_round,
    preview_judge,
    report_check,
    resume_check,
    round_queue,
    round_result,
    run_progress,
    run_restore,
    run_sources,
    run_status,
    run_store,
    runner,
    search_budget,
    search_round,
    take_back_round,
)


class RoutingPatch:
    """Patches one name, such as ``run_native``, wherever a routing run looks it up."""

    MODULES = (
        attempt_summary,
        branch_checks,
        lookahead,
        native_preview,
        pair_round,
        preview_judge,
        report_check,
        resume_check,
        round_queue,
        round_result,
        run_progress,
        run_restore,
        run_sources,
        run_status,
        run_store,
        runner,
        search_budget,
        search_round,
        take_back_round,
    )

    @contextmanager
    def __call__(self, name: str, new=None, **settings):
        """Replace the name by one object in every module that holds it.

        Inputs:
            name: Module-level name that the run uses.
            new: Replacement; a mock when None.
            settings: Arguments of the mock, such as side_effect or return_value.
        Outputs:
            A context manager that gives the replacement. Raises ValueError when no
            module holds the name.
        """
        replacement = mock.MagicMock(**settings) if new is None else new
        holders = [module for module in self.MODULES if name in vars(module)]
        if not holders:
            raise ValueError(f"No module of a routing run holds {name}")
        with ExitStack() as stack:
            for module in holders:
                stack.enter_context(mock.patch.object(module, name, replacement))
            yield replacement


patch_routing = RoutingPatch()
