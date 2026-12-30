#!/usr/bin/env python3
"""compare.py: run every planner on the same problems and compare answers and times.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
import os
from pathlib import Path
import subprocess
import sys
import time

FOLDER = Path(__file__).resolve().parent


@dataclass(frozen=True)
class PlannerRun:
    """One run of a planner on a problem.

    Inputs:
        answer: what the program wrote; empty when it failed.
        read_s, plan_s: time for reading the problem and for planning that the program
            reports, in seconds.
        wall_s, cpu_s: time of the whole program, with reading and writing.
        peak_mb: most memory that it used. On Linux this is at least the memory of this
            command, about 15 MB, because a program starts as a copy of it.
    """

    answer: bytes
    read_s: float
    plan_s: float
    wall_s: float
    cpu_s: float
    peak_mb: float

    @classmethod
    def of(cls, command: list) -> PlannerRun:
        """Run a command and measure it."""
        begin = time.perf_counter()
        with subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        ) as process:
            answer, note = process.stdout.read(), process.stderr.read().decode()
            _, status, usage = os.wait4(process.pid, 0)
            wall_s = time.perf_counter() - begin
            process.returncode = os.waitstatus_to_exitcode(status)
        if process.returncode:
            print(note, file=sys.stderr)
            answer = b""
        spent = [line.split() for line in note.splitlines()]
        read_s, plan_s = next(
            (map(float, line[1:3]) for line in spent if line[:1] == ["seconds"]), (0, 0)
        )
        # Linux counts the memory in KiB, macOS in bytes.
        unit = 2**20 if sys.platform == "darwin" else 2**10
        cpu_s = usage.ru_utime + usage.ru_stime
        return cls(answer, read_s, plan_s, wall_s, cpu_s, usage.ru_maxrss / unit)

    @property
    def connections(self) -> int:
        """Planned connections."""
        return self.answer.count(b"\nconnection ")


class PlannerComparison:
    """Command-line entry: print a table with a row for each problem and planner."""

    HEAD = (
        "problem",
        "planner",
        "answer",
        "joined",
        "of",
        "read s",
        "plan s",
        "CPU s",
        "wall s",
        "MB",
    )

    def planners(self) -> dict[str, list]:
        """The command of each planner by its name.

        Outputs:
            Python and every ``native/NAME/build/planner``.
        """
        built = sorted(FOLDER.glob("*/build/planner"))
        return {
            "python": [sys.executable, FOLDER / "planner.py"],
            **{path.parents[1].name: [path] for path in built},
        }

    def __call__(self) -> int:
        """Run the planners in turn, one program at a time.

        Outputs:
            Exit status 1 when a planner failed, or gave another answer although no
            time limit was set. Answers are compared with the kept one, or with that
            of the first planner when none is kept or the work is limited.
        """
        planners, wrong = self.planners(), False
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("problem", type=Path, nargs="+")
        parser.add_argument("--seconds", type=float, help="time limit of each run")
        parser.add_argument("--looks", type=int, help="limit of the work of each run")
        parser.add_argument("--runs", type=int, default=1, help="show the fastest of N")
        parser.add_argument(
            "--planner", action="append", choices=planners, help="run only this one"
        )
        args = parser.parse_args()
        timed, limits = args.seconds is not None, []
        for option in ("seconds", "looks"):
            if (most := getattr(args, option)) is not None:
                limits += (f"--{option}", str(most))
        print(f"fastest of {args.runs} by CPU time, load {os.getloadavg()[0]:.1f}")
        self.row(self.HEAD)
        for problem in args.problem:
            kept = problem.with_suffix(".answer")
            expected = kept.read_bytes() if kept.exists() and not limits else None
            wanted = self.wanted(problem)
            for name in args.planner or planners:
                runs = [
                    PlannerRun.of([*planners[name], problem, *limits])
                    for _ in range(args.runs)
                ]
                expected = expected or runs[0].answer
                same = all(run.answer == expected for run in runs)
                best = min(runs, key=lambda run: run.cpu_s)
                wrong |= not (same or timed and best.answer)
                verdict = "same" if same else "differs" if best.answer else "failed"
                spent = best.read_s, best.plan_s, best.cpu_s, best.wall_s
                times = (f"{seconds:.3f}" for seconds in spent)
                row = problem.stem, name, verdict, best.connections, wanted, *times
                self.row((*row, f"{best.peak_mb:.0f}"))
        print(f"load {os.getloadavg()[0]:.1f}")
        return int(wrong)

    @staticmethod
    def wanted(problem: Path) -> int:
        """The connections that would join all islands of every net in a problem.

        Reading the file line by line keeps this command small, and the system then has
        the file in memory for every planner alike.
        """
        with problem.open("rb") as lines:
            words = Counter(line[:7] for line in lines)
        return words[b"island "] - words[b"islands"]

    @staticmethod
    def row(cells: tuple) -> None:
        """Print a row of the table."""
        widths = (22, 8, 8, 7, 5, 9, 9, 9, 9, 6)
        texts = (f"{cell:<{w}}" for cell, w in zip(cells[:3], widths))
        numbers = (f"{cell:>{w}}" for cell, w in zip(cells[3:], widths[3:]))
        print(*texts, *numbers, flush=True)


main = PlannerComparison()

if __name__ == "__main__":
    raise SystemExit(main())
