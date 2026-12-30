"""test_compiled_plan.py: check the files and the programs of planners in other languages.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import itertools
import os
from pathlib import Path
import random
import subprocess
import sys
import time
import unittest

from pcb.net_routing.compiled_plan import CompiledPlan
from pcb.net_routing.congestion import GridShape
from pcb.net_routing.negotiation import NegotiatedPlan
from pcb.net_routing.plan_files import PlanningAnswer, PlanningProblem
from pcb.net_routing.tree_growth import PlanningNet
from verification.test_negotiation import PlanningCase

NATIVE = Path(__file__).resolve().parents[2] / "native"


class RandomProblem:
    """Makes small planning problems with walls, shared places and too many nets."""

    NAMES = ("b", "B 2", "~{RST}", "a", "Net-(U1-é)", "Z", "é", "+3V3", "a1", "Ω")

    def __call__(self, seed: int) -> PlanningProblem:
        """Make the problem of a seed."""
        pick = random.Random(seed)
        columns, rows = pick.randint(5, 14), pick.randint(4, 11)
        if seed % 20 == 0:
            # Large enough for places that belong to no pocket.
            columns, rows = 36, 32
        layers = pick.choice((1, 2, 2, 3))
        shape = GridShape(
            columns,
            rows,
            layers,
            # Every other reach lies just below the distance of two cells.
            *sorted(
                pick.choice((pick.uniform(0.9, 2.6), pick.randint(1, 7) ** 0.5 - 1e-10))
                for _ in range(3)
            ),
        )
        area, states = shape.area, range(shape.area * layers)
        wall = [pick.random() < 0.12 for _ in states]
        shut = [pick.random() < 0.3 for _ in range(area)]
        nets = []
        for name in pick.sample(self.NAMES, pick.randint(1, 7)):
            islands = []
            for _ in range(pick.choice((2, 2, 2, 3, 5, 14))):
                state = pick.choice(states)
                island = {state, *pick.choices(states, k=pick.randint(0, 1))}
                if islands and pick.random() < 0.1:
                    island |= {*pick.sample(sorted(islands[-1]), len(islands[-1]) // 2)}
                islands.append(frozenset(island if pick.random() < 0.97 else ()))
            nets.append(
                PlanningNet(
                    name,
                    bytearray(cell or pick.random() < 0.05 for cell in wall),
                    bytearray(cell or pick.random() < 0.05 for cell in shut),
                    tuple(islands),
                    tuple(pick.choice((1.0, 1.0, 1.3)) for _ in range(layers)),
                    pick.uniform(2, 9),
                )
            )
        return PlanningProblem(shape, tuple(nets), pick.random() < 0.7)


class PlanFileTests(unittest.TestCase):
    """The files hold everything, and the kept answers are those of the planner."""

    def test_a_problem_that_is_read_back_is_the_same(self):
        for seed in range(20):
            problem = RandomProblem()(seed)
            self.assertEqual(PlanningProblem.decode(problem.encode()), problem)

    def test_an_answer_that_is_read_back_is_the_same(self):
        results = []
        for seed in range(60):
            problem = RandomProblem()(seed)
            result = NegotiatedPlan(problem.shape)(
                problem.nets, lambda: False, leave_out=problem.leave_out
            )
            files = PlanningAnswer(problem.nets)
            again = files.decode(files.encode(result))
            self.assertEqual(again, result)
            self.assertEqual(list(again.connections), list(result.connections))
            results.append(result)
        for kind in ("contested", "left_out", "left_open", "order", "unreachable"):
            self.assertTrue(any(getattr(result, kind) for result in results), kind)

    def test_a_problem_that_is_read_back_has_the_same_plan(self):
        for path in (NATIVE / "problems").glob("*.problem"):
            with self.subTest(problem=path.stem):
                problem = PlanningProblem.decode(path.read_bytes())
                result = NegotiatedPlan(problem.shape)(
                    problem.nets, lambda: False, leave_out=problem.leave_out
                )
                self.assertEqual(
                    PlanningAnswer(problem.nets).encode(result),
                    path.with_suffix(".answer").read_bytes(),
                )


class PlannerProgramTests(unittest.TestCase):
    """Every planner that is built plans like the one in Python."""

    PROGRAMS = {path.parents[1].name: path for path in NATIVE.glob("*/build/planner")}

    def test_the_program_in_python_reads_a_file_and_standard_input(self):
        path = NATIVE / "problems" / "two-gaps.problem"
        program = [sys.executable, str(NATIVE / "planner.py")]
        named = subprocess.run([*program, path], capture_output=True, check=True)
        piped = subprocess.run(
            program, input=path.read_bytes(), capture_output=True, check=True
        )
        self.assertEqual(named.stdout, path.with_suffix(".answer").read_bytes())
        self.assertEqual(piped.stdout, named.stdout)
        cut = subprocess.run(
            [*program, path, "--looks", "3"], capture_output=True, check=True
        )
        self.assertIn(b"\nout_of_time 1\n", cut.stdout)

    @unittest.skipUnless(PROGRAMS, "no planner in another language is built")
    def test_built_programs_give_the_kept_answers(self):
        for name, program in self.PROGRAMS.items():
            for path in (NATIVE / "problems").glob("*.problem"):
                with self.subTest(program=name, problem=path.stem):
                    answer = subprocess.run([program, path], capture_output=True)
                    self.assertEqual(
                        answer.stdout, path.with_suffix(".answer").read_bytes()
                    )

    @unittest.skipUnless(PROGRAMS, "no planner in another language is built")
    def test_built_programs_plan_random_problems_like_python(self):
        for seed, looks in itertools.product(range(200), (None, 0, 7, 40)):
            problem = RandomProblem()(seed)
            answers = itertools.repeat(False, *() if looks is None else (looks,))
            result = NegotiatedPlan(problem.shape)(
                problem.nets, lambda: next(answers, True), leave_out=problem.leave_out
            )
            limit = [] if looks is None else ["--looks", str(looks)]
            for name, program in self.PROGRAMS.items():
                with self.subTest(program=name, seed=seed, looks=looks):
                    answer = subprocess.run(
                        [program, *limit], input=problem.encode(), capture_output=True
                    )
                    self.assertEqual(
                        answer.stdout, PlanningAnswer(problem.nets).encode(result)
                    )

    @unittest.skipUnless(PROGRAMS, "no planner in another language is built")
    def test_built_programs_end_with_a_plan_when_the_time_is_up(self):
        case = PlanningCase(("A.....#.....A", "B...........B", "C.....#.....C"))
        for name, program in self.PROGRAMS.items():
            with self.subTest(program=name):
                result = CompiledPlan(str(program), case.shape)(
                    case.nets, time.monotonic(), leave_out=True
                )
                self.assertEqual((result.converged, result.out_of_time), (True, True))


@unittest.skipIf(os.name == "nt", "Windows runs no Python file as a program")
class PlannerSwitchTests(unittest.TestCase):
    """The router uses the program that ``AUTOPCB_PLANNER`` names."""

    def test_a_program_plans_like_the_planner_it_stands_for(self):
        case = PlanningCase(("A..A.....A", "..........", "B#...B...B"))
        planner = CompiledPlan(str(NATIVE / "planner.py"), case.shape)
        late = time.monotonic() + 1000
        self.assertEqual(planner(case.nets, late, leave_out=False), case())

    def test_a_program_is_told_how_much_time_is_left(self):
        case = PlanningCase(("A..A", "....", "B..B"))
        planner = CompiledPlan(str(NATIVE / "planner.py"), case.shape)
        result = planner(case.nets, time.monotonic(), leave_out=True)
        self.assertTrue(result.out_of_time)

    def test_a_program_that_fails_is_an_error(self):
        case = PlanningCase(("A..A",))
        with self.assertRaises(subprocess.CalledProcessError):
            CompiledPlan("/bin/false", case.shape)(case.nets, 0.0, leave_out=True)


if __name__ == "__main__":
    unittest.main()
