# problems

Small planning problems and the answers of the Python planner, in the format that [the guide above](../README.md#the-files) describes. `verification/test_compiled_plan.py` checks that Python still gives them. After a change of the planner, make an answer again with `python native/planner.py NAME.problem > NAME.answer`.

## File Structure

| File | Relevance | Dependencies | Used by |
| --- | --- | --- | --- |
| [`crowded-gap-cut.answer`](crowded-gap-cut.answer) | The answer to `crowded-gap-cut.problem`. | `planner.py` | `compare.py`, `test_compiled_plan.py` |
| [`crowded-gap-cut.problem`](crowded-gap-cut.problem) | The same gap with a third pad on one net. What does not fit is left out. | None | `compare.py`, `test_compiled_plan.py` |
| [`crowded-gap.answer`](crowded-gap.answer) | The answer to `crowded-gap.problem`. | `planner.py` | `compare.py`, `test_compiled_plan.py` |
| [`crowded-gap.problem`](crowded-gap.problem) | Three nets want a gap that holds two. No connection may be left out, so the rounds end without a plan. | None | `compare.py`, `test_compiled_plan.py` |
| [`pockets.answer`](pockets.answer) | The answer to `pockets.problem`. | `planner.py` | `compare.py`, `test_compiled_plan.py` |
| [`pockets.problem`](pockets.problem) | Pads in closed pockets of equal and different size beside an open field of more than 1024 cells. | None | `compare.py`, `test_compiled_plan.py` |
| [`random-106.answer`](random-106.answer) | The answer to `random-106.problem`. | `planner.py` | `compare.py`, `test_compiled_plan.py` |
| [`random-106.problem`](random-106.problem) | Random walls and nets, seed 106 of `RandomProblem` in `test_compiled_plan.py`. | None | `compare.py`, `test_compiled_plan.py` |
| [`random-129.answer`](random-129.answer) | The answer to `random-129.problem`. | `planner.py` | `compare.py`, `test_compiled_plan.py` |
| [`random-129.problem`](random-129.problem) | Random walls and nets, seed 129 of `RandomProblem` in `test_compiled_plan.py`. | None | `compare.py`, `test_compiled_plan.py` |
| [`random-133.answer`](random-133.answer) | The answer to `random-133.problem`. | `planner.py` | `compare.py`, `test_compiled_plan.py` |
| [`random-133.problem`](random-133.problem) | Random walls and nets, seed 133 of `RandomProblem` in `test_compiled_plan.py`. | None | `compare.py`, `test_compiled_plan.py` |
| [`random-44.answer`](random-44.answer) | The answer to `random-44.problem`. | `planner.py` | `compare.py`, `test_compiled_plan.py` |
| [`random-44.problem`](random-44.problem) | Random walls and nets, seed 44 of `RandomProblem` in `test_compiled_plan.py`. | None | `compare.py`, `test_compiled_plan.py` |
| [`random-50.answer`](random-50.answer) | The answer to `random-50.problem`. | `planner.py` | `compare.py`, `test_compiled_plan.py` |
| [`random-50.problem`](random-50.problem) | Random walls and nets, seed 50 of `RandomProblem` in `test_compiled_plan.py`. | None | `compare.py`, `test_compiled_plan.py` |
| [`random-66.answer`](random-66.answer) | The answer to `random-66.problem`. | `planner.py` | `compare.py`, `test_compiled_plan.py` |
| [`random-66.problem`](random-66.problem) | Random walls and nets, seed 66 of `RandomProblem` in `test_compiled_plan.py`. | None | `compare.py`, `test_compiled_plan.py` |
| [`stale-goal.answer`](stale-goal.answer) | The answer to `stale-goal.problem`. | `planner.py` | `compare.py`, `test_compiled_plan.py` |
| [`stale-goal.problem`](stale-goal.problem) | A net cannot reach all its islands. A later net crosses one of those that stay open, which must not count as a goal any longer. | None | `compare.py`, `test_compiled_plan.py` |
| [`two-columns.answer`](two-columns.answer) | The answer to `two-columns.problem`. | `planner.py` | `compare.py`, `test_compiled_plan.py` |
| [`two-columns.problem`](two-columns.problem) | A grid of two columns, where Python counts one of the two diagonals as a straight step when it orders the nets. | None | `compare.py`, `test_compiled_plan.py` |
| [`two-gaps.answer`](two-gaps.answer) | The answer to `two-gaps.problem`. | `planner.py` | `compare.py`, `test_compiled_plan.py` |
| [`two-gaps.problem`](two-gaps.problem) | Two nets want one gap in a wall until the price of it sends one to the other gap. | None | `compare.py`, `test_compiled_plan.py` |
| [`walled-in.answer`](walled-in.answer) | The answer to `walled-in.problem`. | `planner.py` | `compare.py`, `test_compiled_plan.py` |
| [`walled-in.problem`](walled-in.problem) | A net has no path between its pads, and none may be left out. | None | `compare.py`, `test_compiled_plan.py` |
