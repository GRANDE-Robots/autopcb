#!/usr/bin/env bash
# build.sh: build the planner in Blood as build/planner beside this file.
#
# Copyright: GRANDE Robots and Aaron John Sabu
set -euo pipefail
cd "$(dirname "$0")"
export PATH="$HOME/.blood/bin:$PATH"
mkdir -p build
blood --db build/store build planner.main -o build/planner
