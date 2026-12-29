#!/usr/bin/env python3
"""repair_no_connects.py: repair no-connect markers displaced one grid cell from a pin.

Moving or redrawing a symbol can leave a no-connect cross one grid cell away
from its pin.  This utility derives every live pin endpoint from the symbols
embedded in the schematic and moves only such unambiguous one-grid stale markers
onto their pins.  Markers on a pin, a wire end or a sheet pin stay, as KiCad
accepts them there.  It never deletes no-connect markers or changes a net, pin,
symbol, page setting, PCB, or library.

Run ``--check`` before ``--apply``.  Writes are atomic.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import argparse
import math
import re
import sys
from collections import Counter
from pathlib import Path

from sch.deduplicate_labels import PhysicalWires
from sch.schematic_io import AtomicTextWriter, ExactText
from sch.schematic_reader import (
    SheetPoints,
    fmt,
    point_key,
    schematic_root,
    top_level,
    top_level_points,
)

EPSILON = 1e-6
NATIVE_GRID = 1.27
TEMP_SUFFIX = ".no-connect-repair.tmp"


class PinEndpoints:
    """Maps pin endpoints to the pins that end there."""

    def __call__(self, root: str) -> dict[tuple[float, float], list[tuple[str, str]]]:
        """Map each current embedded-symbol pin endpoint to reference/pin IDs."""
        result: dict[tuple[float, float], list[tuple[str, str]]] = {}
        for instance, pin, point in SheetPoints.placed_pins(root):
            result.setdefault(point, []).append((instance.reference, pin.number))
        return result


pin_endpoints = PinEndpoints()


class NoConnectRepair:
    """Finds no-connect markers one grid cell from their pin and moves them."""

    @staticmethod
    def joined_pins(
        root: str, endpoints: dict[tuple[float, float], list[tuple[str, str]]]
    ) -> set[tuple[float, float]]:
        """Return the pin endpoints that wires or contact join to another pin.

        KiCad renames the net of such a pin when it gets a no-connect marker. Pins of
        one symbol that end at the same point count as one pin.

        Inputs:
            root: Text of the ``(kicad_sch ...)`` root.
            endpoints: The symbol pins of the sheet by endpoint, in mm.
        """
        conductors = PhysicalWires.physical_components(root, set())
        attached = list(SheetPoints.sheet_pins(root))
        for endpoint, pins in endpoints.items():
            attached += [endpoint] * len({reference for reference, _number in pins})
        pin_counts = Counter(conductors.find(point) for point in attached)
        return {
            endpoint
            for endpoint in endpoints
            if pin_counts[conductors.find(endpoint)] > 1
        }

    @staticmethod
    def stale_no_connects(
        root: str,
    ) -> tuple[
        list[
            tuple[
                int,
                int,
                str,
                tuple[float, float],
                tuple[float, float],
                list[tuple[str, str]],
            ]
        ],
        int,
    ]:
        """Return only markers exactly one native grid step from one live pin.

        Inputs:
            root: Text of the ``(kicad_sch ...)`` root.
        Outputs:
            For each stale marker its start, end, text, current point, pin
            endpoint and the pins there; and the number of markers already on a
            pin, a wire end or a sheet pin. Raises ValueError for a marker without
            exactly one coordinate, one near several pins, one near a pin that is
            joined to another pin, or one that is neither on such a point nor one
            grid cell from a pin.
        """
        endpoints = pin_endpoints(root)
        anchors = (
            endpoints.keys()
            | SheetPoints.wire_ends(root)
            | SheetPoints.sheet_pins(root)
        )
        joined = NoConnectRepair.joined_pins(root, endpoints)
        stale = []
        valid = 0
        for start, end, block in top_level(root, "no_connect"):
            points = top_level_points(block, "no_connect")
            if len(points) != 1:
                raise ValueError("no-connect marker lacks exactly one coordinate")
            point = point_key(*points[0])
            if point in anchors:
                valid += 1
                continue
            candidates = []
            for endpoint, pins in endpoints.items():
                distance = math.dist(point, endpoint)
                if abs(distance - NATIVE_GRID) <= EPSILON:
                    candidates.append((endpoint, pins))
            if len(candidates) == 1:
                endpoint, pins = candidates[0]
                if endpoint in joined:
                    raise ValueError(
                        f"the pin next to the no-connect at {point} is connected "
                        "to another pin; leave it for manual electrical review"
                    )
                stale.append((start, end, block, point, endpoint, pins))
                continue
            if candidates:
                raise ValueError(f"ambiguous stale no-connect at {point}: {candidates}")
            raise ValueError(
                f"no-connect at {point} is not on a pin, wire end or sheet pin, "
                "or exactly one grid cell from a pin; "
                "leave it for manual electrical review"
            )
        return stale, valid

    @staticmethod
    def moved_block(
        block: str, old: tuple[float, float], new: tuple[float, float]
    ) -> str:
        """Replace only the marker's top-level coordinate; preserve its UUID.

        Raises ValueError when the marker's coordinate cannot be rewritten.
        """
        pattern = re.compile(
            rf"\(at\s+{re.escape(fmt(old[0]))}\s+{re.escape(fmt(old[1]))}(?:\s+[-\d.]+)?\)"
        )
        replacement = f"(at {fmt(new[0])} {fmt(new[1])})"
        updated, count = pattern.subn(replacement, block, count=1)
        if count != 1:
            raise ValueError(f"cannot rewrite no-connect at {old}")
        return updated


class NoConnectRepairCommand:
    """Command-line entry: check or apply the repair of stale no-connect markers."""

    def __call__(self, argv: list[str] | None = None) -> int:
        """Move stale no-connect markers of one schematic onto their pins.

        Inputs:
            argv: Command-line arguments; the process arguments when None.
        Outputs:
            Exit status 0 after printing the marker counts and each move, or 2
            after one message, with the file untouched, when a marker needs a
            person. ``--apply`` replaces the schematic atomically and prints the
            move count. Exactly one of ``--check`` and ``--apply`` is required.
        """
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("schematic", type=Path)
        parser.add_argument("--check", action="store_true")
        parser.add_argument("--apply", action="store_true")
        args = parser.parse_args(argv)
        if args.check == args.apply:
            parser.error("choose exactly one of --check or --apply")

        source = ExactText.read(args.schematic)
        try:
            stale, valid = NoConnectRepair.stale_no_connects(schematic_root(source))
            replacements = [
                (start, end, NoConnectRepair.moved_block(block, old, new))
                for start, end, block, old, new, _pins in stale
            ]
        except ValueError as error:
            print(f"no file changed: {error}", file=sys.stderr)
            return 2
        print(f"valid_no_connects={valid}")
        print(f"stale_no_connects={len(stale)}")
        for _start, _end, _block, old, new, pins in stale:
            pin_text = ", ".join(f"{reference}.{number}" for reference, number in pins)
            print(
                f"{fmt(old[0])},{fmt(old[1])} -> {fmt(new[0])},{fmt(new[1])} [{pin_text}]"
            )
        if args.check:
            return 0

        result = source
        for start, end, replacement in reversed(replacements):
            result = result[:start] + replacement + result[end:]
        AtomicTextWriter(TEMP_SUFFIX).write(args.schematic, result)
        print(f"applied_moves={len(replacements)}")
        return 0


main = NoConnectRepairCommand()


if __name__ == "__main__":
    raise SystemExit(main())
