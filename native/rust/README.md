# rust

The planner in Rust. [The guide above](../README.md) says what the program does, which files it reads and writes and which rules make its plan the same as Python's. `bash native/rust/build.sh` builds `build/planner` here. It needs `rustc` and `cargo` 1.97 with the standard library alone.

`cargo fmt` formats the sources and `cargo clippy --target-dir build/cargo` checks them.

## Where the time goes

Nearly all of it goes into the searches in `search.rs`: a large board closes millions of places and puts about two into the queue for each. The method is that of Python. These parts are laid out for speed:

- The grid has a frame, so wide that no step and no disc around a cell leaves it. Nothing asks for the edge of the grid.
- A place takes 17 bytes in the arrays that a step reads. A small table turns the number of claims into a price, so that a new price does not go through the grid.
- The costs of all eight steps are worked out before the first branch, because the processor cannot foresee which of them are cheaper.
- The queue sorts only the entries that come up next (`queue.rs`). Most dear places are never sorted.
- A cell tries its vias again only when a cheaper way leads to it.
- The arrays stay from search to search. Only the places that a search reached are set back.

## File Structure

| File | Relevance | Dependencies | Used by |
| --- | --- | --- | --- |
| [`Cargo.lock`](Cargo.lock) | Says that the program uses no other package. | `Cargo.toml` | `cargo` |
| [`Cargo.toml`](Cargo.toml) | The name of the program and how it is compiled. | None | `build.sh` |
| [`answer.rs`](answer.rs) | Write the outcome of a negotiation. | `grid.rs`, `tree_growth.rs` | `main.rs`, `negotiation.rs` |
| [`approach.rs`](approach.rs) | Estimate the way to the nearest waiting island. | `grid.rs`, `problem.rs` | `search.rs`, `tree_growth.rs` |
| [`build.sh`](build.sh) | Build `build/planner`. | `cargo`, `Cargo.toml` | Command line |
| [`clock.rs`](clock.rs) | Tell when the time or the work for planning is up. | None | `main.rs`, `negotiation.rs`, `tree_growth.rs` |
| [`congestion.rs`](congestion.rs) | The places that nets claim and what they cost. | `grid.rs`, `tree_growth.rs` | `negotiation.rs`, `search.rs`, `tree_growth.rs` |
| [`grid.rs`](grid.rs) | The grid with its frame, and the discs that copper claims. | None | All but `clock.rs`, `main.rs` and `queue.rs` |
| [`main.rs`](main.rs) | The command line. | The other sources | `build.sh` |
| [`mask.rs`](mask.rs) | A set of places, one bit for each. | `grid.rs` | `pockets.rs`, `problem.rs`, `search.rs` |
| [`negotiation.rs`](negotiation.rs) | Plan the nets in rounds, cut those that do not fit and order the rest. | `answer.rs`, `clock.rs`, `congestion.rs`, `pockets.rs`, `problem.rs`, `tree_growth.rs` | `main.rs` |
| [`pockets.rs`](pockets.rs) | Find islands that are walled in. | `grid.rs`, `mask.rs`, `problem.rs` | `negotiation.rs` |
| [`problem.rs`](problem.rs) | Read a problem. | `grid.rs`, `mask.rs` | `approach.rs`, `main.rs`, `negotiation.rs`, `pockets.rs`, `search.rs`, `tree_growth.rs` |
| [`queue.rs`](queue.rs) | The places that wait in a search, the most promising first. | None | `search.rs` |
| [`search.rs`](search.rs) | Search the cheapest ways from the tree of a net. | `approach.rs`, `congestion.rs`, `grid.rs`, `mask.rs`, `problem.rs`, `queue.rs` | `tree_growth.rs` |
| [`tree_growth.rs`](tree_growth.rs) | Join the islands of a net one by one. | `approach.rs`, `clock.rs`, `congestion.rs`, `grid.rs`, `problem.rs`, `search.rs` | `answer.rs`, `congestion.rs`, `negotiation.rs` |
