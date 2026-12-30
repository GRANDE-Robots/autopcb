#!/usr/bin/env python3
"""planner.py: the Python planner as a program like those in the other languages.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import time

STARTED = time.monotonic()

import argparse  # noqa: E402
import math  # noqa: E402
from pathlib import Path  # noqa: E402
import sys  # noqa: E402

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from pcb.net_routing.negotiation import NegotiatedPlan  # noqa: E402
from pcb.net_routing.plan_files import PlanningAnswer, PlanningProblem  # noqa: E402


class PlanningClock:
    """Tells whether the time for planning is up."""

    def __init__(self, seconds: float, looks: float):
        """Set the limits.

        Inputs:
            seconds: time from the start of the program.
            looks: how often the time may be looked at before it is up.
        """
        self.seconds, self.looks = seconds, looks

    def __call__(self) -> bool:
        """Look at the time."""
        self.looks -= 1
        return self.looks < 0 or time.monotonic() - STARTED >= self.seconds


class PlannerProgram:
    """Command-line entry: read a problem, plan it and write the answer."""

    def __call__(self) -> None:
        """Answer the problem in a file or on standard input.

        Standard error gets the seconds that reading, planning and writing took.
        """
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("problem", type=Path, nargs="?")
        parser.add_argument("--seconds", type=float, default=math.inf)
        parser.add_argument("--looks", type=int, default=math.inf)
        args = parser.parse_args()
        data = args.problem.read_bytes() if args.problem else sys.stdin.buffer.read()
        problem = PlanningProblem.decode(data)
        read = time.monotonic()
        result = NegotiatedPlan(problem.shape)(
            problem.nets,
            PlanningClock(args.seconds, args.looks),
            leave_out=problem.leave_out,
        )
        planned = time.monotonic()
        sys.stdout.buffer.write(PlanningAnswer(problem.nets).encode(result))
        sys.stdout.buffer.flush()
        marks = (STARTED, read, planned, time.monotonic())
        spent = (after - before for before, after in zip(marks, marks[1:]))
        print("seconds", *(f"{seconds:.3f}" for seconds in spent), file=sys.stderr)


main = PlannerProgram()

if __name__ == "__main__":
    main()
