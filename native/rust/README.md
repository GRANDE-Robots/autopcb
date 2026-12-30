# rust

The planner in Rust. [The guide above](../README.md) says what the program does, which files it reads and writes and which rules make its plan the same as Python's. `bash native/rust/build.sh` builds `build/planner` here. It needs `rustc` and `cargo` 1.97 with the standard library alone.

`cargo fmt` formats the sources and `cargo clippy --target-dir build/cargo` checks them.

## File Structure

| File | Relevance | Dependencies | Used by |
| --- | --- | --- | --- |
| [`Cargo.lock`](Cargo.lock) | Says that the program uses no other package. | `Cargo.toml` | `cargo` |
| [`Cargo.toml`](Cargo.toml) | The name of the program and how it is compiled. | None | `build.sh` |
| [`answer.rs`](answer.rs) | Write the outcome of a negotiation. | `tree_growth.rs` | `main.rs`, `negotiation.rs` |
| [`build.sh`](build.sh) | Build `build/planner`. | `cargo`, `Cargo.toml` | Command line |
| [`clock.rs`](clock.rs) | Tell when the time or the work for planning is up. | None | `main.rs`, `negotiation.rs`, `tree_growth.rs` |
| [`congestion.rs`](congestion.rs) | The places that nets claim and what they cost. | `grid.rs` | `negotiation.rs`, `tree_growth.rs` |
| [`grid.rs`](grid.rs) | The size and spacing of the grid. | None | `congestion.rs`, `problem.rs`, `tree_growth.rs` |
| [`main.rs`](main.rs) | The command line. | The other sources | `build.sh` |
| [`negotiation.rs`](negotiation.rs) | Plan the nets in rounds, cut those that do not fit and order the rest. | `answer.rs`, `clock.rs`, `congestion.rs`, `problem.rs`, `tree_growth.rs` | `main.rs` |
| [`problem.rs`](problem.rs) | Read a problem. | `grid.rs` | `main.rs`, `negotiation.rs`, `tree_growth.rs` |
| [`tree_growth.rs`](tree_growth.rs) | Search the connections of one net, and find walled-in islands. | `clock.rs`, `congestion.rs`, `grid.rs`, `problem.rs` | `answer.rs`, `negotiation.rs` |
