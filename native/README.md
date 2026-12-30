# native

An experiment on the branch `blood`: the planner that plans all nets of a board together, `NegotiatedPlan` in [`negotiation.py`](../scripts/pcb/net_routing/negotiation.py) with [`congestion.py`](../scripts/pcb/net_routing/congestion.py) and [`tree_growth.py`](../scripts/pcb/net_routing/tree_growth.py), as a compiled program in Rust and in Blood. This folder holds what both have in common: the files a program reads and writes, the rules that make its plan the same as Python's to the last cell, a set of problems and the command that compares the programs.

## Use

```bash
bash native/rust/build.sh                    # makes native/rust/build/planner
python native/compare.py native/problems/*.problem
python native/make_problems.py FOLDER RECORDED...
python native/compare.py FOLDER/*.problem --looks 10000
python native/compare.py FOLDER/*.problem --seconds 30 --runs 5 --planner rust --planner blood
AUTOPCB_PLANNER=$PWD/native/rust/build/planner autopcb route ...
```

`compare.py` runs Python and every program `native/NAME/build/planner`, one at a time, and prints a row for each problem and program: whether the answer is the kept one, the planned connections, and the seconds and memory of the run with the least CPU time. `read s` and `plan s` are the times for reading the problem and for the planning alone, as the program reports them. `CPU s` and `wall s` are the whole program with reading and writing. It ends with status 1 when a program fails, or gives another answer without `--seconds`. With a time limit the answers usually differ. `--looks` limits the work instead: every program does the same work and the answers must be the same, also on large boards whose plan takes too long without a limit. The kept answer of `NAME.problem` is `NAME.answer` beside it; `python native/planner.py NAME.problem > NAME.answer` makes it. Without one, and with a limit, the answers are compared with that of the first program.

`python -m unittest verification.test_compiled_plan` in `scripts/` runs every built program on the kept problems and on 200 random ones and compares the answers with Python's.

`make_problems.py` writes the problems of real boards into a folder, which belongs outside Git: a large board makes a file of several hundred MB. A recorded request is a folder with `requests.json`, a list of the requests that `plan_nets` in [`workflow.py`](../scripts/pcb/net_routing/workflow.py) got, and the KiCad project in `project/`. This needs KiCad's Python.

`AUTOPCB_PLANNER` names a program that the router uses instead of the Python planner, through [`compiled_plan.py`](../scripts/pcb/net_routing/compiled_plan.py). Without it nothing changes. A program does not say which net it is at, so the router's progress line stands still while it plans. A program that fails ends the search with an error.

## What a program does

- `planner [PROBLEM] [--seconds S] [--looks N]` reads the problem from the file, or from standard input when no file is named, and writes the answer to standard output. The options may stand before or after the file.
- The time is up S seconds after the program started. With `--looks N` it is up when it is looked at for the time N + 1, which rule 10 fixes, so that every program stops at the same place of its plan. Without either option it never is.
- Standard error gets the line `seconds READ PLAN WRITE`, the time each part took.
- The exit status is 0 when there is an answer, also one without a plan.
- `native/NAME/build.sh` builds `native/NAME/build/planner` with full optimization for any 64-bit processor of the kind (`BLOOD_CPU=generic` for Blood, whose own default needs AVX2; what `cargo` does anyway for Rust). Git ignores `build/`.

## The files

Both are UTF-8 text. A line is a word and the values that belong to it, separated by single spaces, and ends with a line feed. The lines always come in this order. A state is a cell on a layer: `layer * COLUMNS * ROWS + row * COLUMNS + column`. Whole numbers fit 32 bits. Other numbers are decimal and must be read as the nearest 64-bit floating-point number.

A problem:

| Line | Values |
| --- | --- |
| `problem 1` | The version of the format. |
| `grid COLUMNS ROWS LAYERS` | The size. |
| `reach TRACK VIA_TRACK VIA` | The distances in cells that copper of different nets must exceed: two tracks, a via and a track, two vias. |
| `leave_out 0` or `1` | Whether connections that do not fit may be left out. |
| `nets N` | The number of nets. The other lines follow for each net. |
| `net NAME` | The name is the rest of the line and may contain spaces. |
| `via_cost X` | The cost of a via. |
| `layer_cost X...` | The cost of a cell of travel, for each layer. |
| `islands N` | The number of islands, whose lines follow. |
| `island STATE...` | The states of an island, rising. An island may have none. |
| `blocked MARKS` | One mark for each state, `#` where the net's tracks may not go and `.` elsewhere. |
| `via_blocked MARKS` | One mark for each cell of a layer, `#` where the net may have no via. |

An answer names a net by its place in the problem, from 0:

| Line | Values |
| --- | --- |
| `answer 1` | The version of the format. |
| `converged 0` or `1` | Whether the nets that are not left out agree. |
| `out_of_time 0` or `1` | Whether the time ended the rounds. |
| `rounds N...` | The contested places after each round. |
| `unreachable [NET]` | The net without a path that ended the planning. |
| `order NET...` | The planned nets in the order for the router. |
| `left_out NET...` | The nets without a tree, rising. |
| `left_open NET...` | The planned nets that miss an island, rising. |
| `net NET` | A planned net. Its connections follow in the order they were made. |
| `connection ISLAND STATE...` | The island that is joined, counted from 0, and the path from the tree to it. |
| `contested NET STATE...` | When the rounds ended without agreement: the contested track states and via cells of a net as one rising list without repeats. |

An answer that has not converged has no `net` lines and an empty order. The planned nets stand in the order that rule 8 gives.

## The rules for the same plan

A program that follows these rules writes the same answer as Python, byte for byte, when `--seconds` does not end it. The method in between is free. The sums in floating point are part of the rules: ties between them decide which path is taken.

1. **Arithmetic.** 64-bit floating point, each operation rounded once, in the order that the formulas below show with their brackets, products from left to right. No fused multiply-add and no option that lets the compiler reorder. `SQRT2` is 1.4142135623730951 and `DIAGONAL` is `SQRT2 - 1`, which is 0.41421356237309515.

2. **Masks.** The own states of a net are those of all its islands. A track may enter a state that is not blocked or an own state. A via leads from any cell without `#` in `via_blocked` to the state of every other layer that is not `blocked`; being an own state does not help there. With one layer there are no vias. A step goes to one of the eight neighbours on the grid.

3. **Pockets, once before the first round.** Go through the islands in order and skip those that are in a group already. Find all states that can be reached from the island's own by the steps and vias of rule 2, but here a via may also lead to an own state that is blocked. If these are at most 1024 more than the island has, the island and every other one that shares a state with them form a group. An island without states forms a group of its own. The group of all islands that are in none comes first, then the others as they were found. The largest is kept, the first of equals, and all other islands are given up. Without `leave_out`, the first net that gives up an island is the answer `unreachable`, with no rounds.

4. **Rounds.** In the first round all nets wait, later those that were contested. They have their turn in the order of the problem. A turn drops the net's claims, searches a tree (rule 5), and claims the surroundings of the new one (rule 7). If the search gives no tree, the net loses its old one; without `leave_out` it is `unreachable`, and the answer has the rounds before this one. After the round, the contested places are counted and the prices rise (rule 7). Nothing contested ends the rounds.

5. **Tree of a net.** The islands that are not given up wait, by index. The first is the root of a search. Islands are joined to it one at a time until none waits. If the search ends before that: without `leave_out` there is no tree. With it, if there is a connection, the islands that still wait are given up. If there is none, the root is given up and a new search starts from the next island. An island stays given up in all later rounds. A tree without any connection counts as none.

   - *Costs.* The cost of every state starts at infinity and has no state before it. A step of length 1 or `SQRT2` into state `s` costs `value + (((length * layer_cost) * (1 + history[s])) * (1 + price * claimed[s]))`, with the layer of the step. A via at cell `c` costs `value + ((via_cost * (1 + via_history[c])) * (1 + price * via_claimed[c]))`, whatever the number of layers. A state takes a new cost, and the state before it, only if the cost is less than its own.
   - *Estimate.* With more than 12 waiting islands it is 0 everywhere. Otherwise each waiting island that has a state gets the box of its columns and rows over all layers. For a cell, `across` and `down` are the whole numbers of columns and rows to a box, 0 inside. The estimate is `nearest * travel`, where `nearest` is the least `max(across, down) + DIAGONAL * min(across, down)` of all boxes, infinity without a box, and `travel` the least layer cost.
   - *Queue.* An entry is the cost with the estimate added, `cost + estimate`, then the cost, then the state. The least entry comes first, compared in this order. Entries stay in the queue when a cheaper one for the same state joins them.
   - *Start.* The states of the root, and after each joined island those of its path and of the island, get cost 0 and no state before them and go into the queue, unless their cost is 0 already.
   - *Taking an entry.* Pass over it if the state is closed or its cost is more than the state's. If its first number is less than `cost + estimate` now, as islands have been joined since, put it back with the new one. If the state belongs to a waiting island, that island is joined. Otherwise close the state and take the steps, then the vias. A step goes to states that are not closed. A via goes to any state that rule 2 allows, closed or not.
   - *Joining.* The path is found (rule 6). The cost of the state that was reached becomes infinity again, so that it goes back into the queue as a start. Every waiting island with this state is joined, in rising order: the first gets the path, the others a path of this state alone. If islands still wait, the estimates are made anew and no state is closed any longer. Costs, states before and queue stay as they are.

6. **Path back.** From the state that was reached, go to the state before it until there is none. At each state after the first, let the last step be the one between the state that you came from and this one. If neither it nor the step to the state before is a via, look at the state that lies one more such step on, `straight`. Go there instead if it is on the grid and `(cost[state] - cost[straight]) / length` of the last step is close to `(cost[state] - cost[before]) / length` of the step to `before`. Two numbers are close if they are equal, or if both are finite and their difference is at most 1e-9 times the larger of their absolute values. After a via there is no last step.

7. **Claims and prices.**
   - A disc of a reach holds the offsets with `sqrt(dx * dx + dy * dy) <= reach + 1e-9`, clipped to the grid. Each track state of a tree claims the disc of `TRACK` for tracks on its layer and that of `VIA_TRACK` for vias. Each via claims the disc of `VIA_TRACK` for tracks on all layers and that of `VIA` for vias. A net claims a place once, however often it comes up. `claimed` and `via_claimed` count the nets.
   - The track states of a tree are all states of its paths, at vias too. Its vias are the cells where a path changes the layer. A track state or via is contested when another net claims it; how many do is its count.
   - `price` is 0 in the first round. After every round it is multiplied by 1.6, or becomes 1 if it is 0. Then `history` and `via_history` grow by `0.5 * count` for every contested net and place.
   - The number of a round is the sum of the contested states and vias over the nets. The pressure of a net grows by its own. A round is stale if its number is not less than the least one before it in this row of rounds. After 8 stale rounds in a row the rounds are settled.

8. **When the rounds are settled and places are contested.** Without `leave_out` this is the answer: not converged, with the contested places. With it, one net is cut: the one with the most `pressure / connections` in floating point, the first in the problem of equals. Then a new row of rounds starts, with a price of 1 and all histories, pressures and stale rounds at 0. The nets that are contested after the cut wait.
   - *Cutting.* Every island is a part of its own. Each state of an island belongs to it. Where islands share a state, it belongs to the one that no connection joins, the last of these if there are more, and otherwise to the one whose connection is first in the tree. Go through the connections in order. Pass over one that has a contested state or via, or whose first state belongs to no island. Otherwise the whole part of the island that it joins is added to the part of the island that owns its first state, and all its states now belong to that owner. The largest part, by number of islands, is kept, the one with the lowest island of equals. The islands outside it are given up. The connections that were not passed over and lead to an island of this part are the new tree, in their old order. If there are none, the net is left out for good.
   - *Order of the `net` and `contested` lines.* A net joins the end of the list when it gets a tree and has none, and keeps its place when a new tree replaces the old. Losing the tree takes it off the list. A net that is cut and keeps a tree goes to the end.

9. **Order of the nets.** Sort by the number of islands given up, then by `growth`, then by the first length, longest first, then by the name, compared by its UTF-8 bytes. The length of a tree adds up in order, from 0, `via_cost` for each via and `layer_cost * 1` or `layer_cost * SQRT2` for each step. A step counts as `1` when the numbers of its two states differ by 1 or by `COLUMNS`. On a grid of two columns that is also one of the two diagonals. The first length is that of the first tree the net ever had. `growth` is the length of the last tree divided by the first, 1 if that is 0, and rounded to 9 decimals as Python's `round` does it: to the decimal number nearest to the exact value of the 64-bit number, to the even digit when two are equally near. Multiplying by 1e9 and rounding that is not the same. `{:.9}` in Rust and `std.text.push_f64_ties_even` in Blood give that decimal number.

10. **Time.** It is looked at before a search closes its 1st, 1025th, 2049th state and so on. With `leave_out` it is also looked at when a search ends while islands wait, and in either case once more when a turn ends without a tree. When it is up at one of these looks, the turn brings no tree and no island is given up: the net keeps the tree of the round before, the round ends there and its places are counted. Without `leave_out` the answer is not converged and out of time, with the contested places. With it, nets are cut by rule 8 until nothing is contested, but prices and pressures stay, and no further round follows. This takes longer than the limit.

Nothing else depends on an order: states in sets, nets in the claims, the eight steps and the discs may be taken in any.

## Results

Measured on 30 December 2026 on one Linux computer with four processor cores, KiCad 10.0.9, Python 3.13, Rust 1.97 and Blood 0.0.27, one timed program at a time. Both programs were built for any 64-bit x86 processor. No other system was tried. Python here is the planner as this branch has it, without the changes for boards with many open connections that `master` got on the same day.

**Same plans.** On 700 further random problems with 6 settings each, 4,200 runs for each program, Rust and Blood gave the same answer every time. The tests compare both with Python, on 200 random problems and on the kept ones.

**The plan alone.** Every program does the same work here. Median of two runs, in seconds with reading and writing:

| Board | Open connections | Python | Rust | Blood |
| --- | ---: | ---: | ---: | ---: |
| complex_hierarchy | 87 | 0.76 | 0.03 | 0.03 |
| pic_programmer | 70 | 1.3 | 0.04 | 0.05 |
| interf_u | 164 | 71 | 1.6 | 2.1 |
| coldfire, `--looks 20000` | 478 | 111 | 2.8 | 3.0 |
| video, `--looks 20000` | 1,345 | 130 | 2.6 | 3.6 |

So a compiled planner is about 25 to 50 times as fast. Blood takes 7 to 38 % longer than Rust on the three larger boards. On video, Python needs 1,136 MB of memory, Blood 146 MB and Rust 120 MB.

**The plan in the time that the router gives.** Planned connections in two runs. Small boards are planned completely by all three. The number jumps when a plan is cut off just after a new start, so single low values say little.

| Board | Time | Python | Rust | Blood |
| --- | ---: | ---: | ---: | ---: |
| coldfire, 478 open | 189 s | 340, 394 | 359, 458 | 452, 457 |
| video, 1,345 open | 300 s | 767, 839 | 951, 1,306 | 1,286, 1,303 |

**Whole routing runs of one round.** This is what a user would notice.

| Board | Planner | Runs | Left open | Seconds |
| --- | --- | ---: | ---: | ---: |
| pic_programmer, 70 open | Python | 2 | 0, 0 | 37, 41 |
| | Rust | 2 | 0, 0 | 45, 42 |
| | Blood | 2 | 0, 0 | 37, 38 |
| coldfire, 478 open | Python | 1 | 200 | 384 |
| | Rust | 1 | 72 | 474 |
| | Blood | 2 | 62, 102 | 1,080, 941 |

A small board gains nothing, because its plan is a small part of the run. A large board ends with far fewer open connections, but not sooner: a good plan leaves more tracks to draw and check. KiCad's rule check found no other errors on any of these boards.

**The work.** The planner is 1,896 lines in Rust and 1,773 in Blood. The program is 574 kB in Rust and 810 kB in Blood. A build from nothing took 12 s in Rust and 9 s in Blood, and after a one-line change 12 s and 3 s, measured once while the computer was busy.

**Which one.** For AutoPCB as a product: neither in version 1.0, and Rust if large boards become important. The gain comes from compiling, not from Blood. Rust was as fast or faster, and is built for all four systems that AutoPCB ships for. Blood was pleasant to build with and as good on small boards, but version 0.0.27 is an early one, its guide calls the Windows version experimental, and programs for Intel Macs can only be built on another computer. This branch stays an experiment and does not go into `master`.

Not measured: interf_u as a whole run, the second runs of coldfire with Python and Rust, and Windows, macOS and other processors.

## File Structure

| File | Relevance | Dependencies | Used by |
| --- | --- | --- | --- |
| [`blood/`](blood/README.md) | The planner in Blood. | Blood 0.0.27 | `compare.py`, `scripts/verification/test_compiled_plan.py`, the router when `AUTOPCB_PLANNER` names it |
| [`compare.py`](compare.py) | Run every planner on the same problems and compare answers and times. | `planner.py`, `blood/`, `rust/`, Linux or macOS | Command line |
| [`make_problems.py`](make_problems.py) | Write the planning problems of recorded routing requests. | `scripts/pcb/net_routing/joint_plan`, `plan_files` and `workflow`, `pcbnew` | Command line |
| [`planner.py`](planner.py) | The Python planner as a program like those in the other languages. | `scripts/pcb/net_routing/negotiation` and `plan_files` | `compare.py`, `scripts/verification/test_compiled_plan.py` |
| [`problems/`](problems/README.md) | Small problems with their answers. | None | `compare.py`, `scripts/verification/test_compiled_plan.py` |
| [`rust/`](rust/README.md) | The planner in Rust. | Rust 1.97 | `compare.py`, `scripts/verification/test_compiled_plan.py`, the router when `AUTOPCB_PLANNER` names it |
