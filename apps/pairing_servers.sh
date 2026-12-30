#!/usr/bin/env bash
# pairing_servers.sh: starts two `autopcb serve` TLS servers for the app pairing tests.
#
# Usage: bash apps/pairing_servers.sh FOLDER
# Servers A and B listen on every address on free ports, each with its own home and so
# its own certificate, and both serve a workspace with the empty project PinnedBoard.
# They stay after this script ends; stop them with
# pkill -f "autopcb --workspace FOLDER/workspace serve", as they ignore an interrupt.
# Each writes its pairing link to a private file in the workspace. Standard output:
# AUTOPCB_PORT_A, AUTOPCB_TOKEN_A, AUTOPCB_PIN_A, AUTOPCB_PORT_B and AUTOPCB_PIN_B.
# Needs Python with the `cryptography` package; set PYTHON to choose the interpreter.
#
# Copyright: GRANDE Robots and Aaron John Sabu

set -euo pipefail

folder=$(mkdir -p "$1" && cd "$1" && pwd)
scripts=$(cd "$(dirname "$0")/../scripts" && pwd)
board="$folder/workspace/results/projects/PinnedBoard"
mkdir -p "$board"
touch "$board/PinnedBoard.kicad_pro" "$board/PinnedBoard.kicad_pcb" "$board/PinnedBoard.kicad_sch"

for name in a b; do
  mkdir -p "$folder/$name"
  (
    cd "$scripts"
    unset XDG_DATA_HOME
    HOME="$folder/$name" nohup "${PYTHON:-python3}" -m autopcb --workspace "$folder/workspace" \
      serve --host 0.0.0.0 --port 0 </dev/null >"$folder/$name.out" 2>"$folder/$name.err" &
  )
done

for name in a b; do
  for _ in $(seq 60); do
    grep -q 'pairing-link-[0-9]*\.txt$' "$folder/$name.out" 2>/dev/null && break
    sleep 0.5
  done
  file=$(grep -m1 'pairing-link-[0-9]*\.txt$' "$folder/$name.out") &&
    link=$(grep -m1 '^https://[^ ]*#token=' "$file") || {
    echo "Server $name wrote no https pairing link:" >&2
    cat "$folder/$name.out" "$folder/$name.err" >&2
    exit 1
  }
  upper=$(echo "$name" | tr a-z A-Z)
  echo "AUTOPCB_PORT_$upper=$(echo "$link" | sed -E 's|https://[^:]+:([0-9]+)/.*|\1|')"
  [ "$name" = a ] && echo "AUTOPCB_TOKEN_A=$(echo "$link" | sed -E 's|.*#token=([^&]+)&.*|\1|')"
  echo "AUTOPCB_PIN_$upper=$(echo "$link" | sed -E 's|.*&pin=([0-9a-f]{64}).*|\1|')"
done
