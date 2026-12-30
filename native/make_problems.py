#!/usr/bin/env python3
"""make_problems.py: write the planning problems of recorded routing requests.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import argparse
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from pcb.net_routing import joint_plan  # noqa: E402
from pcb.net_routing.plan_files import PlanningProblem  # noqa: E402
from pcb.net_routing.workflow import plan_nets  # noqa: E402


class ProblemCaught(BaseException):
    """Ends a request once its planning problem is known."""


class ProblemTrap:
    """Stands in for ``NegotiatedPlan`` and gives away what it is asked to plan."""

    def __init__(self, shape):
        """Take the grid like ``NegotiatedPlan``."""
        self.shape = shape

    def __call__(self, nets, expired, *, leave_out=False):
        """Raise ProblemCaught with the problem."""
        raise ProblemCaught(PlanningProblem(self.shape, nets, leave_out))


class ProblemMaker:
    """Command-line entry: write one problem for each recorded request."""

    # Enough to draw the masks of any board: the time of a request covers them too.
    SECONDS = 1e6

    def __call__(self) -> None:
        """Write the problems of the requests in some folders."""
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("output", type=Path, help="folder for the problems")
        parser.add_argument(
            "recorded",
            type=Path,
            nargs="+",
            help="folder with requests.json and the KiCad project in project/",
        )
        args = parser.parse_args()
        args.output.mkdir(parents=True, exist_ok=True)
        joint_plan.NegotiatedPlan = ProblemTrap
        for folder in args.recorded:
            for number, request in enumerate(
                json.loads((folder / "requests.json").read_text(encoding="utf-8")), 1
            ):
                path = args.output / f"{folder.name}-{number}.problem"
                request["search"] = {**request["search"], "seconds": self.SECONDS}
                try:
                    plan_nets(request, folder / "project", include_changes=True)
                    print(f"{folder}: request {number} plans no nets together")
                except ProblemCaught as caught:
                    (problem,) = caught.args
                    path.write_bytes(problem.encode())
                    print(f"{path}: {len(problem.nets)} nets")


main = ProblemMaker()

if __name__ == "__main__":
    main()
