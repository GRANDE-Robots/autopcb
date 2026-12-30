#!/usr/bin/env bash
# build.sh: build the planner in Rust as build/planner.
# Copyright: GRANDE Robots and Aaron John Sabu
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
cargo build --release --offline --quiet --target-dir build/cargo
cp build/cargo/release/planner build/planner
