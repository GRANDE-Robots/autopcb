# blood

The planner in Blood. [The guide above](../README.md) says what the program does, which files it reads and writes and which rules make its plan the same as Python's. `bash native/blood/build.sh` builds `build/planner` here. It needs Blood 0.0.27 with its standard library alone.

The queue and the arrays of a search are laid out like those of [the planner in Rust](../rust/README.md#where-the-time-goes), so that the two compare the languages and not two methods. One thing differs: Blood estimates the way to four islands at once (`approach.blood`). The same in Rust saved no time.

## File Structure

| File | Relevance | Dependencies | Used by |
| --- | --- | --- | --- |
| [`answer.blood`](answer.blood) | Write the outcome of planning as an answer file. | `negotiation.blood`, `grid.blood` | `main.blood` |
| [`approach.blood`](approach.blood) | Estimate the cost of the way from a cell to the nearest waiting island. | `problem.blood`, `grid.blood` | `growth.blood` |
| [`bits.blood`](bits.blood) | Sets of states that are quick to look into or to empty. | None | `problem.blood`, `congestion.blood`, `growth.blood`, `pockets.blood` |
| [`build.sh`](build.sh) | Build `build/planner`. | Blood 0.0.27 | Command line |
| [`congestion.blood`](congestion.blood) | Which places the nets claim, and what they cost while contested. | `problem.blood`, `grid.blood`, `bits.blood` | `growth.blood`, `negotiation.blood`, `cutting.blood` |
| [`cutting.blood`](cutting.blood) | Keep the largest part of a tree that is cut at its contested connections. | `congestion.blood`, `problem.blood` | `negotiation.blood` |
| [`deadline.blood`](deadline.blood) | Tell whether the time for planning is up. | None | `growth.blood`, `negotiation.blood`, `main.blood` |
| [`grid.blood`](grid.blood) | The planning grid with a border around every layer, and the discs on it. | None | All other files but `bits.blood` and `deadline.blood` |
| [`growth.blood`](growth.blood) | Plan the connections that join the islands of one net. | `approach.blood`, `queue.blood`, `bits.blood`, `congestion.blood`, `deadline.blood` | `negotiation.blood` |
| [`main.blood`](main.blood) | Read a problem, plan it and write the answer. | `problem.blood`, `negotiation.blood`, `answer.blood` | `build.sh` |
| [`negotiation.blood`](negotiation.blood) | Plan every net together by negotiated congestion. | `growth.blood`, `congestion.blood`, `cutting.blood`, `pockets.blood` | `main.blood` |
| [`package.blood`](package.blood) | The package: its name, entry and what it may use of the host. | None | `build.sh` |
| [`pockets.blood`](pockets.blood) | Find the islands of a net that have no way to most of the others. | `bits.blood`, `congestion.blood`, `problem.blood` | `negotiation.blood` |
| [`problem.blood`](problem.blood) | The nets to plan, and how to read them from a problem file. | `bits.blood`, `grid.blood` | All files that plan |
| [`queue.blood`](queue.blood) | The states that a search has yet to look at, cheapest first. | None | `growth.blood` |
