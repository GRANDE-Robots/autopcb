#!/usr/bin/env python3
"""deduplicate_labels.py: remove redundant same-net labels, keeping connectivity.

A label is removed only when another label of the same kind and net name is
on the *same physical wire/pin component*.  Thus the retained label still
names that entire conductor; labels on separate, global-net-connected islands
are never merged.  Labels that join wires which meet nowhere else, sit on a pin
inside a wire, hold a wire end that is bare without them or assign a net class
stay.  On a conductor without such a label, the one a grid step left of a
connector or IC pin wins when present, then the upper-left one.  Global labels
with 0.01 mm text are invisible tags: all labels on a conductor with such a tag
stay.  The write is atomic.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import argparse
import re
from collections import Counter, defaultdict
from pathlib import Path

from sch.schematic_io import AtomicTextWriter, ExactText
from sch.schematic_reader import (
    SheetPoints,
    point_key,
    schematic_root,
    top_level,
    top_level_points,
)

EPSILON = 1e-6
STUB_LENGTH = 1.27
LABEL_TOKENS = ("label", "global_label", "hierarchical_label")
AUXILIARY_TEXT_SIZE = 0.01
NET_CLASS_FIELD = '(property "Netclass"'
TEMP_SUFFIX = ".labels.tmp"


class DisjointSet:
    """Groups points into connected components by union and find."""

    def __init__(self) -> None:
        """Start with no points."""
        self.parent: dict[tuple[float, float], tuple[float, float]] = {}

    def add(self, item: tuple[float, float]) -> None:
        """Register ``item`` as its own component if it is new."""
        self.parent.setdefault(item, item)

    def find(self, item: tuple[float, float]) -> tuple[float, float]:
        """Return the representative of ``item``'s component, registering ``item``."""
        self.add(item)
        root = self.parent[item]
        if root != item:
            root = self.find(root)
            self.parent[item] = root
        return root

    def union(self, first: tuple[float, float], second: tuple[float, float]) -> None:
        """Merge the components of two points."""
        first_root, second_root = self.find(first), self.find(second)
        if first_root != second_root:
            self.parent[second_root] = first_root


class PhysicalWires:
    """Derives which points of a sheet share one physical conductor."""

    @staticmethod
    def on_segment(
        point: tuple[float, float],
        first: tuple[float, float],
        second: tuple[float, float],
    ) -> bool:
        """Whether a point lies on the wire segment from ``first`` to ``second``.

        The test allows 1e-6 mm of slack and covers horizontal, vertical and
        diagonal segments.
        """
        cross = (point[0] - first[0]) * (second[1] - first[1]) - (
            point[1] - first[1]
        ) * (second[0] - first[0])
        return (
            abs(cross) <= EPSILON
            and min(first[0], second[0]) - EPSILON
            <= point[0]
            <= max(first[0], second[0]) + EPSILON
            and min(first[1], second[1]) - EPSILON
            <= point[1]
            <= max(first[1], second[1]) + EPSILON
        )

    @staticmethod
    def segments(root: str) -> list[tuple[tuple[float, float], tuple[float, float]]]:
        """Return the two ends of each wire segment of a schematic root, in mm."""
        wires: list[tuple[tuple[float, float], tuple[float, float]]] = []
        for _start, _end, block in top_level(root, "wire"):
            points = [point_key(*point) for point in top_level_points(block, "wire")]
            for first, second in zip(points, points[1:]):
                wires.append((first, second))
        return wires

    @classmethod
    def physical_components(
        cls, root: str, attachment_points: set[tuple[float, float]]
    ) -> DisjointSet:
        """Build only physical wire connectivity; global labels are not graph edges.

        Inputs:
            root: Text of the ``(kicad_sch ...)`` root.
            attachment_points: Points, in mm, that join a wire they lie on.
        Outputs:
            The components of wire points, junctions and attachment points.
        """
        wires = cls.segments(root)
        dsu = DisjointSet()
        for first, second in wires:
            dsu.union(first, second)

        # A wire crossing becomes an electrical junction only when the source
        # explicitly contains a junction marker; do not infer connections from
        # graphical crossings.
        junctions = set()
        for _start, _end, block in top_level(root, "junction"):
            points = top_level_points(block, "junction")
            if points:
                junctions.add(point_key(*points[0]))
        for point in junctions | attachment_points:
            dsu.add(point)
            for first, second in wires:
                if cls.on_segment(point, first, second):
                    dsu.union(point, first)
                    dsu.union(point, second)
        return dsu


class LabelDeduplicator:
    """Plans the removal of labels that repeat a name on one conductor."""

    @staticmethod
    def pin_stub_points(root: str) -> set[tuple[float, float]]:
        """Return the points one 1.27 mm wire stub left of block pins.

        Blocks are the connectors, ICs and diode arrays: symbols with a J, U or D
        reference, except the diodes of KiCad's ``Device`` library.
        """
        result = set()
        for instance, _pin, endpoint in SheetPoints.placed_pins(root):
            if instance.reference.startswith(("J", "U")) or (
                instance.reference.startswith("D")
                and not instance.lib_id.startswith("Device:")
            ):
                result.add(point_key(endpoint[0] - STUB_LENGTH, endpoint[1]))
        return result

    @staticmethod
    def pins_inside_wires(
        root: str, pins: set[tuple[float, float]]
    ) -> set[tuple[float, float]]:
        """Return the pins that lie on a wire but not at its end.

        Without a junction KiCad does not join such a pin to the wire, and a label
        there names the pin and not the wire.

        Inputs:
            root: Text of the ``(kicad_sch ...)`` root.
            pins: Pin ends to look at, in mm.
        """
        wires = PhysicalWires.segments(root)
        return {
            point
            for point in pins
            if any(
                point not in wire and PhysicalWires.on_segment(point, *wire)
                for wire in wires
            )
        }

    @staticmethod
    def load_bearing_points(
        root: str, points: set[tuple[float, float]], pins: set[tuple[float, float]]
    ) -> set[tuple[float, float]]:
        """Return the label anchors at which a label does more than name its wire.

        There it joins conductors that do not meet otherwise, such as two crossing
        wires without a junction, or it holds a wire end that is bare without it.

        Inputs:
            root: Text of the ``(kicad_sch ...)`` root.
            points: Anchors of the sheet's labels, in mm.
            pins: Ends of the sheet's symbol and sheet pins, in mm.
        """
        wires = PhysicalWires.segments(root)
        conductors = PhysicalWires.physical_components(root, set())
        result = set()
        for point in points:
            touching = [
                wire for wire in wires if PhysicalWires.on_segment(point, *wire)
            ]
            joined = {conductors.find(wire[0]) for wire in touching}
            bare_end = len(touching) == 1 and point in touching[0] and point not in pins
            if bare_end or len(joined) > 1:
                result.add(point)
        return result

    @staticmethod
    def label_name(block: str, token: str) -> str:
        """Return the unescaped quoted name of a label.

        Raises ValueError when the label has no quoted name.
        """
        match = re.match(rf'\({re.escape(token)}\s+"((?:[^"\\]|\\.)*)"', block)
        if not match:
            raise ValueError(f"{token} lacks a quoted name")
        return match.group(1).replace(r'\\"', '"').replace(r"\\\\", "\\")

    @classmethod
    def plan(cls, source: str) -> tuple[list[tuple[int, int]], Counter[str]]:
        """Choose the redundant labels of a schematic.

        Inputs:
            source: Complete schematic text.
        Outputs:
            The (start, end) offsets of each label to remove and the number
            removed per net name. Raises ValueError when the source is not a
            KiCad schematic or a label lacks one anchor or a quoted name.
        """
        root = schematic_root(source)
        labels: list[tuple[int, int, str, str, tuple[float, float]]] = []
        auxiliary_keys: set[tuple[str, str, tuple[float, float]]] = set()
        for token in LABEL_TOKENS:
            for start, end, block in top_level(root, token):
                points = top_level_points(block, token)
                if len(points) != 1:
                    raise ValueError(f"{token} lacks one anchor")
                name = cls.label_name(block, token)
                point = point_key(*points[0])
                labels.append((start, end, token, name, point))
                if token == "global_label" and re.search(
                    rf"\(size\s+{AUXILIARY_TEXT_SIZE:g}\s+{AUXILIARY_TEXT_SIZE:g}\)",
                    block,
                ):
                    auxiliary_keys.add((token, name, point))
        anchors = {item[4] for item in labels}
        pins = SheetPoints.sheet_pins(root) | {
            endpoint for _instance, _pin, endpoint in SheetPoints.placed_pins(root)
        }
        inside_wires = cls.pins_inside_wires(root, anchors & pins)
        dsu = PhysicalWires.physical_components(root, anchors)
        load_bearing = cls.load_bearing_points(root, anchors, pins)
        stubs = cls.pin_stub_points(root)
        groups: dict[
            tuple[str, str, tuple[float, float]],
            list[tuple[int, int, str, str, tuple[float, float]]],
        ] = defaultdict(list)
        for item in labels:
            if item[4] not in inside_wires:
                groups[(item[2], item[3], dsu.find(item[4]))].append(item)

        removals: list[tuple[int, int]] = []
        removed_by_name: Counter[str] = Counter()
        for (_token, name, _component), members in groups.items():
            if len(members) < 2:
                continue
            if any((item[2], item[3], item[4]) in auxiliary_keys for item in members):
                continue
            stay = {item[4]: item for item in members if item[4] in load_bearing}
            # A Netclass field on a label gives its class to the whole net.
            keep = list(stay.values()) + [
                item for item in members if NET_CLASS_FIELD in root[item[0] : item[1]]
            ]
            # Otherwise prefer a left pin-stub label, then the deterministic
            # upper-left member, which keeps unconnected islands separate and
            # makes repeated runs idempotent.
            keep = keep or [
                min(
                    members,
                    key=lambda item: (
                        0 if item[4] in stubs else 1,
                        item[4][0],
                        item[4][1],
                        item[0],
                    ),
                )
            ]
            for item in members:
                if item not in keep:
                    removals.append((item[0], item[1]))
                    removed_by_name[name] += 1
        return removals, removed_by_name


class DeduplicateCommand:
    """Command-line entry: check or apply the removal of redundant labels."""

    def __call__(self, argv: list[str] | None = None) -> int:
        """Remove redundant same-conductor labels from one schematic.

        Inputs:
            argv: Command-line arguments; the process arguments when None.
        Outputs:
            Exit status 0 after printing the redundant-label count and the count
            per net name. ``--apply`` writes the result atomically to
            ``--output`` or the schematic when any label was redundant.
        """
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("schematic", type=Path)
        parser.add_argument(
            "--output",
            type=Path,
            help="write an --apply candidate here instead of the source",
        )
        mode = parser.add_mutually_exclusive_group(required=True)
        mode.add_argument("--check", action="store_true")
        mode.add_argument("--apply", action="store_true")
        args = parser.parse_args(argv)
        if args.output and not args.apply:
            parser.error("--output requires --apply")
        source = ExactText.read(args.schematic)
        removals, by_name = LabelDeduplicator.plan(source)
        print(f"redundant_labels={len(removals)}")
        for name, count in sorted(by_name.items()):
            print(f"{name}: {count}")
        if args.apply and removals:
            result = source
            for start, end in reversed(sorted(removals)):
                result = result[:start] + result[end:]
            AtomicTextWriter(TEMP_SUFFIX).write(args.output or args.schematic, result)
            print("applied atomically")
        elif args.apply:
            print("already deduplicated")
        return 0


main = DeduplicateCommand()


if __name__ == "__main__":
    raise SystemExit(main())
