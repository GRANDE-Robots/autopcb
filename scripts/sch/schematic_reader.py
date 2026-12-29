"""schematic_reader.py: read objects, placed symbols and pins from schematic text.

The readers slice KiCad ``.kicad_sch`` text by quote-safe parenthesis depth and
never change it, so a tool can edit the text at the offsets they return.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import re
from dataclasses import dataclass

POINT_PRECISION = 6

AT_RE = re.compile(r"\(at\s+(-?[\d.]+)\s+(-?[\d.]+)(?:\s+(-?[\d.]+))?\)")
XY_RE = re.compile(r"\(xy\s+(-?[\d.]+)\s+(-?[\d.]+)\)")


class BalancedEnd:
    """Finds where one quote-safe S-expression ends."""

    def __call__(self, source: str, start: int) -> int:
        """Return the exclusive end index of the S-expression that opens at ``start``.

        Raises ValueError when ``source[start]`` is not ``(`` or the expression is
        not closed.
        """
        if source[start] != "(":
            raise ValueError(f"expected '(' at {start}")
        depth = 0
        in_quote = False
        escaped = False
        for pos in range(start, len(source)):
            char = source[pos]
            if in_quote:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    in_quote = False
                continue
            if char == '"':
                in_quote = True
            elif char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 0:
                    return pos + 1
        raise ValueError(f"unclosed expression at {start}")


balanced_end = BalancedEnd()


class SchematicRoot:
    """Cuts schematic text off behind its root expression."""

    def __call__(self, source: str) -> str:
        """Return ``source`` up to the end of its ``(kicad_sch ...)`` root.

        Offsets into the result are offsets into ``source``. Raises ValueError when
        the text holds no such root or the root is not closed.
        """
        start = source.find("(kicad_sch")
        if start < 0:
            raise ValueError("not a KiCad schematic")
        return source[: balanced_end(source, start)]


schematic_root = SchematicRoot()


class SExpressionText:
    """Slices KiCad S-expression text without a full parse."""

    @staticmethod
    def direct_blocks(source: str, token: str) -> list[tuple[int, int]]:
        """Find direct children whose text starts with ``(token``.

        Inputs:
            source: One complete S-expression.
            token: Child name, without the opening parenthesis.
        Outputs:
            The (start, end) offsets of each such child at depth one, in source
            order.
        """
        marker = f"({token}"
        result: list[tuple[int, int]] = []
        depth = 0
        in_quote = False
        escaped = False
        pos = 0
        while pos < len(source):
            char = source[pos]
            if in_quote:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    in_quote = False
                pos += 1
                continue
            if char == '"':
                in_quote = True
                pos += 1
                continue
            if depth == 1 and source.startswith(marker, pos):
                end = balanced_end(source, pos)
                result.append((pos, end))
                pos = end
                continue
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
            pos += 1
        return result


class PointKey:
    """Rounds a coordinate pair so equal schematic points compare equal."""

    def __call__(self, x: float, y: float) -> tuple[float, float]:
        """Return (x, y) rounded to ``POINT_PRECISION`` decimal places."""
        return (round(x, POINT_PRECISION), round(y, POINT_PRECISION))


point_key = PointKey()


class NumberFormat:
    """Formats numbers the way KiCad writes coordinates and sizes."""

    def __call__(self, value: float) -> str:
        """Return ``value`` with at most six decimals and no trailing zeros.

        Magnitudes below 1e-5 print as 0.
        """
        if abs(value) < 10 ** (-(POINT_PRECISION - 1)):
            value = 0.0
        return f"{value:.6f}".rstrip("0").rstrip(".")


fmt = NumberFormat()


class TopLevelBlocks:
    """Lists the direct children of a schematic root by token."""

    def __call__(self, root: str, token: str) -> list[tuple[int, int, str]]:
        """Return (start, end, text) for each direct child opened by ``(token``."""
        return [
            (start, end, root[start:end])
            for start, end in SExpressionText.direct_blocks(root, token)
        ]


top_level = TopLevelBlocks()


class TopLevelPoints:
    """Reads the coordinates a top-level schematic object is anchored at."""

    def __call__(self, block: str, kind: str) -> list[tuple[float, float]]:
        """Return the points of one object.

        Inputs:
            block: Text of one top-level object.
            kind: The object's token; ``wire`` yields every ``(xy ...)`` point,
                any other kind yields its first ``(at ...)`` point.
        Outputs:
            Unrounded (x, y) pairs in mm; empty when the object has no position.
        """
        if kind == "wire":
            return [
                (float(match.group(1)), float(match.group(2)))
                for match in XY_RE.finditer(block)
            ]
        match = AT_RE.search(block)
        return [(float(match.group(1)), float(match.group(2)))] if match else []


top_level_points = TopLevelPoints()


@dataclass(frozen=True)
class PinTemplate:
    """One pin read from an embedded symbol definition.

    Inputs:
        number: Pin number.
        x, y: Local pin endpoint in mm (symbol coordinates, Y up).
    """

    number: str
    x: float
    y: float


@dataclass(frozen=True)
class SymbolInstance:
    """One placed symbol of the sheet.

    Inputs:
        reference: Reference designator.
        lib_id: Library identifier, ``nickname:name``.
        definition: Name of the embedded definition that the symbol shows.
        x, y: Placement in mm.
        rotation: Placement angle in degrees, 0 to 359.
        mirror: ``x``, ``y`` or None.
        unit: Unit number.
        body_style: Body style number; 1 unless the symbol has alternate bodies.
    """

    reference: str
    lib_id: str
    definition: str
    x: float
    y: float
    rotation: int
    mirror: str | None
    unit: int
    body_style: int

    def pin_point(self, pin: PinTemplate) -> tuple[float, float]:
        """Sheet coordinate in mm of ``pin`` for this placement, as a point key."""
        return point_key(
            *local_screen_point(
                self.x, self.y, self.rotation, self.mirror, pin.x, pin.y
            )
        )


class ScreenPoint:
    """Maps a symbol-local point onto the sheet."""

    def __call__(
        self,
        x: float,
        y: float,
        rotation: int,
        mirror: str | None,
        lx: float,
        ly: float,
    ) -> tuple[float, float]:
        """Map a symbol-local (Y-up) pin endpoint into KiCad sheet coordinates.

        Inputs:
            x, y: Symbol placement in mm.
            rotation: Placement angle in degrees; 0, 90, 180 or 270.
            mirror: ``x``, ``y`` or None.
            lx, ly: Local endpoint in mm.
        Outputs:
            The sheet coordinate in mm. Raises ValueError for any other rotation.
        """
        turned = {0: (lx, -ly), 90: (-ly, -lx), 180: (-lx, ly), 270: (ly, lx)}
        if rotation not in turned:
            raise ValueError(f"unsupported symbol rotation {rotation}")
        dx, dy = turned[rotation]
        # KiCad mirrors the symbol after it has turned it.
        if mirror == "x":
            dy = -dy
        elif mirror == "y":
            dx = -dx
        return x + dx, y + dy


local_screen_point = ScreenPoint()


class LibraryPins:
    """Reads the pins that one placed unit of an embedded library symbol shows."""

    @staticmethod
    def direct_pin_blocks(unit_block: str) -> list[PinTemplate]:
        """Read every ``(pin ...)`` child of one unit that has a position and number."""
        result: list[PinTemplate] = []
        for start, end in SExpressionText.direct_blocks(unit_block, "pin"):
            block = unit_block[start:end]
            at = re.match(
                r"\(pin\s+\S+\s+\S+\s+\(at\s+(-?[\d.]+)\s+(-?[\d.]+)\s+(-?[\d.]+)\)",
                block,
            )
            number = re.search(r'\(number\s+"([^"]*)"', block)
            if at and number:
                result.append(
                    PinTemplate(number[1], float(at.group(1)), float(at.group(2)))
                )
        return result

    def __call__(self, lib_block: str, unit: int, body_style: int) -> list[PinTemplate]:
        """Read the pins of one unit in one body style.

        Inputs:
            lib_block: Text of one embedded ``(symbol "<name>" ...)`` definition. KiCad
                names its children ``<name>_<unit>_<body style>`` and gives the number
                0 to what all units or all body styles share.
            unit: Unit number of the placed symbol.
            body_style: Body style number of the placed symbol.
        """
        result: list[PinTemplate] = []
        for start, end in SExpressionText.direct_blocks(lib_block, "symbol"):
            child = lib_block[start:end]
            name = re.match(r'\(symbol\s+"[^"]*_(\d+)_(\d+)"', child)
            if name and int(name[1]) in (0, unit) and int(name[2]) in (0, body_style):
                result.extend(self.direct_pin_blocks(child))
        return result


library_pins = LibraryPins()


class EmbeddedDefinitions:
    """Locates the embedded library symbols of a schematic root."""

    def __call__(self, root: str) -> dict[str, str]:
        """Return the text of each definition in the ``(lib_symbols ...)`` block by name.

        Raises ValueError when the root has no ``lib_symbols`` block.
        """
        start = root.find("(lib_symbols")
        if start < 0:
            raise ValueError("missing lib_symbols block")
        lib_source = root[start : balanced_end(root, start)]
        definitions: dict[str, str] = {}
        for child_start, child_end in SExpressionText.direct_blocks(
            lib_source, "symbol"
        ):
            block = lib_source[child_start:child_end]
            match = re.match(r'\(symbol\s+"([^"]+)"', block)
            if match:
                definitions[match.group(1)] = block
        return definitions


source_lib_definitions = EmbeddedDefinitions()


class PlacedSymbols:
    """Reads the symbols placed on a schematic sheet."""

    def __call__(self, root: str) -> list[SymbolInstance]:
        """Return each placed symbol that has a library ID, reference, position, unit."""
        result: list[SymbolInstance] = []
        for start, end in SExpressionText.direct_blocks(root, "symbol"):
            block = root[start:end]
            lib = re.search(r'\(lib_id\s+"([^"]+)"\)', block)
            # A symbol that was changed in the schematic names its own copy.
            copy = re.search(r'\(lib_name\s+"([^"]+)"\)', block)
            ref = re.search(r'\(property\s+"Reference"\s+"([^"]+)"', block)
            at = re.search(
                r'\(lib_id\s+"[^"]+"\)\s*\(at\s+(-?[\d.]+)\s+(-?[\d.]+)\s+(-?[\d.]+)\)',
                block,
            )
            unit = re.search(r"\(unit\s+(\d+)\)", block)
            mirror = re.search(r"\(mirror\s+([xy])\)", block)
            style = re.search(r"\((?:body_style|convert)\s+(\d+)\)", block)
            if not (lib and ref and at and unit):
                continue
            result.append(
                SymbolInstance(
                    reference=ref.group(1),
                    lib_id=lib.group(1),
                    definition=(copy or lib).group(1),
                    x=float(at.group(1)),
                    y=float(at.group(2)),
                    rotation=int(float(at.group(3))) % 360,
                    mirror=mirror.group(1) if mirror else None,
                    unit=int(unit.group(1)),
                    body_style=int(style.group(1)) if style else 1,
                )
            )
        return result


instances = PlacedSymbols()


class SheetPoints:
    """Finds the points of a sheet where pins and other objects attach."""

    @staticmethod
    def placed_pins(
        root: str,
    ) -> list[tuple[SymbolInstance, PinTemplate, tuple[float, float]]]:
        """Return (symbol, pin, endpoint) for each pin of each placed symbol.

        Symbols whose definition is not embedded are skipped.
        """
        definitions = source_lib_definitions(root)
        return [
            (instance, pin, instance.pin_point(pin))
            for instance in instances(root)
            if instance.definition in definitions
            for pin in library_pins(
                definitions[instance.definition], instance.unit, instance.body_style
            )
        ]

    @staticmethod
    def wire_ends(root: str) -> set[tuple[float, float]]:
        """Return the points at which the sheet's wires start and end, in mm."""
        return {
            point_key(*point)
            for _start, _end, block in top_level(root, "wire")
            for point in top_level_points(block, "wire")
        }

    @staticmethod
    def sheet_pins(root: str) -> set[tuple[float, float]]:
        """Return the points of the pins on the sheet's hierarchical sheets, in mm."""
        return {
            point_key(*point)
            for _start, _end, block in top_level(root, "sheet")
            for start, end in SExpressionText.direct_blocks(block, "pin")
            for point in top_level_points(block[start:end], "pin")
        }
