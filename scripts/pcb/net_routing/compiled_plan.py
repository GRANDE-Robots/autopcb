"""compiled_plan.py: let a compiled program plan the nets instead of ``negotiation.py``.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import subprocess
import time

from pcb.net_routing.congestion import GridShape
from pcb.net_routing.negotiation import Negotiation
from pcb.net_routing.plan_files import PlanningAnswer, PlanningProblem
from pcb.net_routing.tree_growth import PlanningNet


class CompiledPlan:
    """Plans every net together with a program that ``native/README.md`` describes."""

    # The environment variable that names the program.
    VARIABLE = "AUTOPCB_PLANNER"

    def __init__(self, program: str, shape: GridShape):
        """Choose the program and the grid.

        Inputs:
            program: path of the program.
            shape: size and spacing of the grid.
        """
        self.program, self.shape = program, shape

    def __call__(
        self, nets: tuple[PlanningNet, ...], deadline: float, *, leave_out: bool
    ) -> Negotiation:
        """Plan like ``NegotiatedPlan`` until a deadline of the monotonic clock.

        Outputs:
            The negotiation. Raises CalledProcessError when the program fails.
        """
        problem = PlanningProblem(self.shape, nets, leave_out).encode()
        left = max(deadline - time.monotonic(), 0.0)
        answer = subprocess.run(
            [self.program, "--seconds", f"{left:.3f}"],
            input=problem,
            stdout=subprocess.PIPE,
            check=True,
        )
        return PlanningAnswer(nets).decode(answer.stdout)
