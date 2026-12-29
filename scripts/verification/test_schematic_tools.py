"""test_schematic_tools.py: check the schematic tools on small self-written sheets.

Each tool must change only what it reports, write nothing in a dry run and keep
every net. KiCad itself judges the nets and the pin positions.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import contextlib
import io
import json
import re
import subprocess
import tempfile
import unittest
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

from core import toolchain
from sch import (
    deduplicate_labels,
    normalize_indentation,
    orient_passive_labels,
    repair_no_connects,
    sync_single_symbol,
)

CLI = toolchain.kicad_cli.locate(None)
CLI_AVAILABLE = CLI is not None and CLI.is_file()
SHEET_ID = "11111111-1111-1111-1111-111111111111"
FONT = "(effects (font (size 1.27 1.27)))"


class Sheet:
    """Writes the text of small KiCad symbols and sheets."""

    @staticmethod
    def pin(number: str, x: float, y: float) -> str:
        """A passive pin of zero length whose end is at (x, y) in mm, Y up."""
        return (
            f'(pin passive line (at {x} {y} 0) (length 0) (name "" {FONT}) '
            f'(number "{number}" {FONT}))'
        )

    @staticmethod
    def symbol(name: str, units: dict[str, list[str]]) -> str:
        """A symbol definition.

        Inputs:
            name: symbol name, with its library when it is embedded in a sheet.
            units: pin texts by ``<unit>_<body style>``.
        """
        plain = name.rpartition(":")[2]
        children = "\n".join(
            f'\t\t\t(symbol "{plain}_{unit}" {" ".join(pins)})'
            for unit, pins in units.items()
        )
        return (
            f'(symbol "{name}" (in_bom yes) (on_board yes)\n'
            f'\t\t\t(property "Reference" "R" (at 0 0 0) {FONT})\n'
            f'\t\t\t(property "Value" "{plain}" (at 0 0 0) {FONT})\n'
            f"{children}\n\t\t)"
        )

    @staticmethod
    def placed(
        reference: str, lib_id: str, x: float, y: float, turn: int = 0, extra: str = ""
    ) -> str:
        """A placed symbol; ``extra`` holds further items such as ``(mirror x)``."""
        lib_name = "".join(re.findall(r"\(lib_name [^)]*\)", extra))
        extra = extra.replace(lib_name, "") if lib_name else extra
        unit = "" if "(unit" in extra else "(unit 1)"
        return (
            f'(symbol {lib_name} (lib_id "{lib_id}") (at {x} {y} {turn}) {extra} {unit} '
            f'(in_bom yes) (on_board yes) (dnp no) (uuid "{uuid.uuid4()}") '
            f'(property "Reference" "{reference}" (at {x} {y} 0) {FONT}) '
            f'(instances (project "" (path "/{SHEET_ID}" '
            f'(reference "{reference}") (unit 1)))))'
        )

    @staticmethod
    def wire(x1: float, y1: float, x2: float, y2: float) -> str:
        """A wire between two points in mm."""
        return (
            f"(wire (pts (xy {x1} {y1}) (xy {x2} {y2})) "
            f'(stroke (width 0) (type default)) (uuid "{uuid.uuid4()}"))'
        )

    @staticmethod
    def label(
        name: str,
        x: float,
        y: float,
        kind: str = "global_label",
        size: float = 1.27,
        turn: int = 0,
    ) -> str:
        """A net label anchored at (x, y) in mm; ``turn`` 180 makes it face left."""
        shape = "" if kind == "label" else "(shape input) "
        side = "right" if turn == 180 else "left"
        return (
            f'({kind} "{name}" {shape}(at {x} {y} {turn}) '
            f"(effects (font (size {size} {size})) (justify {side})) "
            f'(uuid "{uuid.uuid4()}"))'
        )

    @staticmethod
    def no_connect(x: float, y: float) -> str:
        """A no-connect marker at (x, y) in mm."""
        return f'(no_connect (at {x} {y}) (uuid "{uuid.uuid4()}"))'

    @staticmethod
    def subsheet(x: float, y: float) -> str:
        """A hierarchical sheet with one pin at (x, y) in mm on its right side."""
        return (
            f"(sheet (at {x - 25.4} {y - 12.7}) (size 25.4 25.4) "
            f'(pin "OUT" output (at {x} {y} 0) {FONT}))'
        )

    @staticmethod
    def text(symbols: list[str], items: list[str]) -> str:
        """A complete sheet with its embedded symbols and its drawn items."""
        embedded = "\n\t\t".join(symbols)
        drawn = "\n\t".join(items)
        return (
            '(kicad_sch\n\t(version 20250114)\n\t(generator "eeschema")\n'
            f'\t(uuid "{SHEET_ID}")\n\t(paper "A4")\n'
            f"\t(lib_symbols\n\t\t{embedded}\n\t)\n\t{drawn}\n"
            '\t(sheet_instances (path "/" (page "1")))\n)\n'
        )


RESISTOR = Sheet.symbol(
    "Test:R", {"1_1": [Sheet.pin("1", -3.81, 0), Sheet.pin("2", 3.81, 0)]}
)


class SchematicToolCase(unittest.TestCase):
    """A temporary sheet, a tool run on it and KiCad's view of the result."""

    def setUp(self):
        """Create an empty working folder."""
        temporary = tempfile.TemporaryDirectory(prefix="autopcb-schematic-tools-")
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)

    def sheet(self, symbols: list[str], items: list[str]) -> Path:
        """Write a sheet with these embedded symbols and items and return its path."""
        path = self.folder / "board.kicad_sch"
        path.write_bytes(Sheet.text(symbols, items).encode("utf-8"))
        return path

    @staticmethod
    def run_tool(tool, *arguments: object) -> tuple[int, str]:
        """Run one tool's command and return its exit status and printed text."""
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            try:
                status = tool.main([str(item) for item in arguments])
            except SystemExit as stop:
                status = stop.code
        return status, output.getvalue()

    def kicad(self, path: Path, *command: str) -> Path:
        """Run one ``kicad-cli sch`` report on a sheet and return the report's path."""
        report = self.folder / "report"
        subprocess.run(
            [str(CLI), "sch", *command, "-o", str(report), str(path)],
            check=True,
            capture_output=True,
        )
        return report

    def nets(self, path: Path) -> list[tuple[str, list[tuple[str, str]]]]:
        """The nets KiCad reads from a sheet, each with its (reference, pin) list."""
        report = self.kicad(path, "export", "netlist", "--format", "kicadxml")
        return sorted(
            (
                net.get("name"),
                sorted((node.get("ref"), node.get("pin")) for node in net.iter("node")),
            )
            for net in ET.parse(report).iter("net")
        )

    def violations(self, path: Path) -> set[str]:
        """The kinds of findings that KiCad's electrical rules check reports."""
        report = self.kicad(path, "erc", "--format", "json", "--severity-all")
        sheets = json.loads(report.read_text(encoding="utf-8"))["sheets"]
        return {found["type"] for sheet in sheets for found in sheet["violations"]}


class IndentationTests(SchematicToolCase):
    """Tests of ``format``."""

    def drifted(self) -> Path:
        """A sheet with two lines at a wrong depth and a text with a quote and ``(``."""
        path = self.sheet([RESISTOR], [Sheet.placed("R1", "Test:R", 50.8, 50.8)])
        text = path.read_text(encoding="utf-8")
        text = text.replace("\t(paper", "\t\t\t\t(paper").replace(
            "\t(sheet_instances", '\t(text "a \\"( b" (at 0 0 0))\n  (sheet_instances'
        )
        path.write_bytes(text.encode("utf-8"))
        return path

    def test_a_dry_run_counts_the_lines_and_writes_nothing(self):
        path = self.drifted()
        before = path.read_bytes()
        status, output = self.run_tool(normalize_indentation, path, "--check")
        self.assertEqual(status, 0)
        self.assertIn("changed indentation lines: 2", output)
        self.assertEqual(path.read_bytes(), before)

    def test_apply_changes_only_the_leading_whitespace(self):
        for line_end in (b"\n", b"\r\n"):
            with self.subTest(line_end=line_end):
                path = self.drifted()
                before = path.read_bytes().replace(b"\n", line_end)
                path.write_bytes(before)
                status = self.run_tool(normalize_indentation, path, "--apply")[0]
                self.assertEqual(status, 0)
                after = path.read_bytes()
                self.assertIn(line_end + b'\t(paper "A4")' + line_end, after)
                self.assertIn(line_end + b"\t(sheet_instances", after)
                self.assertEqual(
                    [line.strip(b"\t ") for line in after.split(line_end)],
                    [line.strip(b"\t ") for line in before.split(line_end)],
                )
                output = self.run_tool(normalize_indentation, path, "--check")[1]
                self.assertIn("changed indentation lines: 0", output)

    def test_an_unclosed_file_is_refused_and_kept(self):
        path = self.folder / "broken.kicad_sch"
        path.write_text("(kicad_sch\n(paper", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "unterminated expression"):
            self.run_tool(normalize_indentation, path, "--apply")
        self.assertEqual(path.read_text(encoding="utf-8"), "(kicad_sch\n(paper")

    @unittest.skipUnless(CLI_AVAILABLE, "KiCad CLI is unavailable")
    def test_kicad_reads_the_same_nets_after_formatting(self):
        path = self.drifted()
        before = self.nets(path)
        self.run_tool(normalize_indentation, path, "--apply")
        self.assertEqual(self.nets(path), before)


class DeduplicateLabelsTests(SchematicToolCase):
    """Tests of ``labels-deduplicate``."""

    def repeated(self) -> Path:
        """Two wires on net A that each join two parts; the first names A twice."""
        parts = [
            Sheet.placed(f"R{index + 1}", "Test:R", 50.8 + 50.8 * index, 50.8)
            for index in range(3)
        ]
        return self.sheet(
            [RESISTOR],
            [
                *parts,
                Sheet.wire(54.61, 50.8, 97.79, 50.8),
                Sheet.wire(105.41, 50.8, 148.59, 50.8),
                Sheet.label("A", 60.96, 50.8),
                Sheet.label("A", 76.2, 50.8),
                Sheet.label("A", 127, 50.8),
                Sheet.label("A", 76.2, 50.8, kind="label"),
            ],
        )

    def test_a_dry_run_names_the_net_and_writes_nothing(self):
        path = self.repeated()
        before = path.read_bytes()
        status, output = self.run_tool(deduplicate_labels, path, "--check")
        self.assertEqual((status, output), (0, "redundant_labels=1\nA: 1\n"))
        self.assertEqual(path.read_bytes(), before)

    def test_apply_keeps_one_label_of_a_kind_on_each_wire(self):
        path = self.repeated()
        self.assertEqual(self.run_tool(deduplicate_labels, path, "--apply")[0], 0)
        text = path.read_text(encoding="utf-8")
        self.assertEqual(
            re.findall(r'\((\w*label) "A" .*?\(at (\S+)', text),
            [("global_label", "60.96"), ("global_label", "127"), ("label", "76.2")],
        )
        output = self.run_tool(deduplicate_labels, path, "--apply")[1]
        self.assertIn("already deduplicated", output)

    def test_output_receives_the_result_and_the_source_stays(self):
        path = self.repeated()
        before = path.read_bytes()
        target = self.folder / "candidate.kicad_sch"
        self.run_tool(deduplicate_labels, path, "--apply", "--output", target)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(target.read_text(encoding="utf-8").count("global_label"), 2)

    def test_the_label_beside_a_connector_pin_wins(self):
        path = self.sheet(
            [RESISTOR],
            [
                Sheet.placed("R1", "Test:R", 50.8, 50.8),
                Sheet.placed("J1", "Test:R", 101.6, 50.8),
                Sheet.wire(54.61, 50.8, 97.79, 50.8),
                Sheet.label("A", 76.2, 50.8),
                Sheet.label("A", 96.52, 50.8),
                Sheet.label("A", 97.79, 50.8),
            ],
        )
        self.run_tool(deduplicate_labels, path, "--apply")
        text = path.read_text(encoding="utf-8")
        self.assertEqual(re.findall(r'"A" .*?\(at (\S+)', text), ["96.52"])

    def test_a_junction_joins_the_wires_that_cross_in_it(self):
        path = self.sheet(
            [RESISTOR],
            [
                Sheet.wire(50.8, 50.8, 101.6, 50.8),
                Sheet.wire(76.2, 25.4, 76.2, 76.2),
                "(junction (at 76.2 50.8) (diameter 0) (color 0 0 0 0))",
                Sheet.label("A", 60.96, 50.8),
                Sheet.label("A", 76.2, 63.5),
            ],
        )
        output = self.run_tool(deduplicate_labels, path, "--check")[1]
        self.assertEqual(output, "redundant_labels=1\nA: 1\n")

    def crossed(self) -> Path:
        """Wires of R1 and R2 that cross without a junction and meet in one label A."""
        return self.sheet(
            [RESISTOR],
            [
                Sheet.placed("R1", "Test:R", 50.8, 50.8),
                Sheet.placed("R2", "Test:R", 76.2, 33.02, 90),
                Sheet.wire(54.61, 50.8, 101.6, 50.8),
                Sheet.wire(76.2, 36.83, 76.2, 63.5),
                Sheet.label("A", 60.96, 50.8),
                Sheet.label("A", 76.2, 50.8),
                Sheet.label("A", 101.6, 50.8),
                Sheet.label("A", 76.2, 63.5),
            ],
        )

    def test_labels_that_join_wires_or_hold_a_bare_wire_end_stay(self):
        path = self.crossed()
        self.run_tool(deduplicate_labels, path, "--apply")
        text = path.read_text(encoding="utf-8")
        self.assertEqual(
            re.findall(r'"A" .*?\(at (\S+ \S+)', text),
            ["76.2 50.8", "101.6 50.8", "76.2 63.5"],
        )

    def pin_inside_wire(self) -> Path:
        """Pin 1 of R2 inside the wire of R1 without a junction; both have a label A."""
        return self.sheet(
            [RESISTOR],
            [
                Sheet.placed("R1", "Test:R", 50.8, 50.8),
                Sheet.placed("R2", "Test:R", 76.2, 46.99, 90),
                Sheet.wire(54.61, 50.8, 101.6, 50.8),
                Sheet.label("A", 60.96, 50.8),
                Sheet.label("A", 63.5, 50.8),
                Sheet.label("A", 76.2, 50.8),
            ],
        )

    def test_a_label_on_a_pin_inside_a_wire_does_not_name_the_wire(self):
        path = self.pin_inside_wire()
        self.run_tool(deduplicate_labels, path, "--apply")
        text = path.read_text(encoding="utf-8")
        self.assertEqual(re.findall(r'"A" .*?\(at (\S+)', text), ["60.96", "76.2"])

    def test_a_label_that_assigns_a_net_class_stays(self):
        field = f'(property "Netclass" "HV" (at 0 0 0) {FONT}) (uuid'
        path = self.sheet(
            [RESISTOR],
            [
                Sheet.wire(50.8, 50.8, 101.6, 50.8),
                Sheet.label("A", 60.96, 50.8),
                Sheet.label("A", 76.2, 50.8).replace("(uuid", field),
            ],
        )
        self.run_tool(deduplicate_labels, path, "--apply")
        text = path.read_text(encoding="utf-8")
        self.assertEqual(re.findall(r'"A" .*?\(at (\S+)', text), ["76.2"])

    def test_labels_of_a_wire_with_an_invisible_tag_stay(self):
        path = self.sheet(
            [RESISTOR],
            [
                Sheet.wire(50.8, 50.8, 76.2, 50.8),
                Sheet.label("A", 60.96, 50.8),
                Sheet.label("A", 76.2, 50.8, size=0.01),
            ],
        )
        output = self.run_tool(deduplicate_labels, path, "--check")[1]
        self.assertEqual(output, "redundant_labels=0\n")

    @unittest.skipUnless(CLI_AVAILABLE, "KiCad CLI is unavailable")
    def test_kicad_reads_the_same_nets_and_findings_with_fewer_labels(self):
        for make, pins in (
            (self.repeated, [("R1", "2"), ("R2", "1"), ("R2", "2"), ("R3", "1")]),
            (self.crossed, [("R1", "2"), ("R2", "1")]),
            (self.pin_inside_wire, [("R1", "2"), ("R2", "1")]),
        ):
            with self.subTest(sheet=make.__name__):
                path = make()
                source = path.read_bytes()
                before = self.nets(path), self.violations(path)
                self.assertIn(("A", pins), before[0])
                self.run_tool(deduplicate_labels, path, "--apply")
                self.assertNotEqual(path.read_bytes(), source)
                self.assertEqual((self.nets(path), self.violations(path)), before)


class OrientLabelsTests(SchematicToolCase):
    """Tests of ``labels-orient``."""

    def inward(self) -> Path:
        """A horizontal resistor with a left-facing label on each side."""
        return self.sheet(
            [RESISTOR],
            [
                Sheet.placed("R1", "Test:R", 50.8, 50.8),
                Sheet.wire(54.61, 50.8, 57.15, 50.8),
                Sheet.label("IN", 46.99, 50.8, turn=180),
                Sheet.label("OUT", 57.15, 50.8, turn=180),
            ],
        )

    def test_a_dry_run_names_the_label_and_writes_nothing(self):
        path = self.inward()
        before = path.read_bytes()
        status, output = self.run_tool(orient_passive_labels, path, "--check")
        self.assertEqual((status, output), (0, "right_facing_labels=1\nOUT\n"))
        self.assertEqual(path.read_bytes(), before)

    def test_apply_turns_only_the_label_that_points_at_the_part(self):
        path = self.inward()
        before = path.read_text(encoding="utf-8")
        self.assertEqual(self.run_tool(orient_passive_labels, path, "--apply")[0], 0)
        head, label, tail = before.partition("(at 57.15 50.8 180)")
        self.assertTrue(label)
        self.assertEqual(
            path.read_text(encoding="utf-8"),
            head
            + "(at 57.15 50.8 0)"
            + tail.replace("justify right", "justify left", 1),
        )
        output = self.run_tool(orient_passive_labels, path, "--apply")[1]
        self.assertIn("already oriented", output)

    def test_output_receives_the_turned_label_and_the_source_stays(self):
        path = self.inward()
        before = path.read_bytes()
        target = self.folder / "candidate.kicad_sch"
        self.run_tool(orient_passive_labels, path, "--apply", "--output", target)
        self.assertEqual(path.read_bytes(), before)
        self.assertIn(b"(at 57.15 50.8 0)", target.read_bytes())

    def test_a_label_on_the_pin_turns_although_its_wire_starts_there(self):
        path = self.sheet(
            [RESISTOR],
            [
                Sheet.placed("R1", "Test:R", 50.8, 50.8),
                Sheet.wire(54.61, 50.8, 76.2, 50.8),
                Sheet.label("OUT", 54.61, 50.8, turn=180),
            ],
        )
        output = self.run_tool(orient_passive_labels, path, "--check")[1]
        self.assertEqual(output, "right_facing_labels=1\nOUT\n")

    def test_labels_that_do_not_point_at_a_horizontal_part_stay(self):
        path = self.sheet(
            [RESISTOR],
            [
                Sheet.placed("R1", "Test:R", 101.6, 50.8),
                Sheet.wire(105.41, 50.8, 105.41, 63.5),
                Sheet.wire(105.41, 63.5, 76.2, 63.5),
                Sheet.label("OUT", 76.2, 63.5, turn=180),
                Sheet.placed("R2", "Test:R", 152.4, 50.8, 90),
                Sheet.label("UP", 152.4, 46.99, turn=180),
                Sheet.label("DOWN", 152.4, 54.61, turn=180),
                Sheet.placed("U1", "Test:R", 203.2, 50.8),
                Sheet.label("IC", 207.01, 50.8, turn=180),
            ],
        )
        output = self.run_tool(orient_passive_labels, path, "--check")[1]
        self.assertEqual(output, "right_facing_labels=0\n")

    @unittest.skipUnless(CLI_AVAILABLE, "KiCad CLI is unavailable")
    def test_kicad_reads_the_same_nets_and_findings_after_the_turn(self):
        path = self.inward()
        before = self.nets(path), self.violations(path)
        self.assertIn(("OUT", [("R1", "2")]), before[0])
        self.run_tool(orient_passive_labels, path, "--apply")
        self.assertEqual((self.nets(path), self.violations(path)), before)


class SyncOneSymbolTests(SchematicToolCase):
    """Tests of ``sync-one``."""

    def files(self, embedded: str) -> tuple[Path, Path]:
        """A sheet with a changed R embedded under a name, and a library with R and Q."""
        changed = Sheet.symbol(
            embedded, {"1_1": [Sheet.pin("1", -5.08, 0), Sheet.pin("2", 5.08, 0)]}
        )
        library = self.folder / "Test.kicad_sym"
        other = RESISTOR.replace("Test:R", "Q").replace('"R_1_1"', '"Q_1_1"')
        text = (
            '(kicad_symbol_lib (version 20241209) (generator "test")\n'
            f"\t{RESISTOR.replace('Test:R', 'R')}\n\t{other}\n)\n"
        )
        library.write_bytes(text.encode("utf-8"))
        return self.sheet([changed], []), library

    def sync(self, embedded: str, *arguments: str) -> tuple[int, str, Path]:
        """Sync R from its embedded copy; return the status, the text and the library."""
        sheet, library = self.files(embedded)
        names = ("--embedded-name", embedded, "--library-name", "R")
        status, output = self.run_tool(
            sync_single_symbol, sheet, library, *names, *arguments
        )
        return status, output, library

    def test_a_dry_run_reports_the_difference_and_writes_nothing(self):
        _sheet, library = self.files("Test:R")
        before = library.read_bytes()
        status, output, library = self.sync("Test:R")
        self.assertEqual(status, 0)
        self.assertIn("'library_changed': True, 'mode': 'check'", output)
        self.assertEqual(library.read_bytes(), before)

    def test_apply_replaces_the_named_symbol_alone(self):
        _sheet, library = self.files("Test:R")
        before = library.read_text(encoding="utf-8")
        self.sync("Test:R", "--apply")
        after = library.read_text(encoding="utf-8")
        self.assertEqual(after, before.replace("3.81", "5.08", 2))

    def test_an_unknown_name_leaves_the_library(self):
        sheet, library = self.files("Test:R")
        before = library.read_bytes()
        names = ("--embedded-name", "Test:R", "--library-name", "X", "--apply")
        with self.assertRaisesRegex(ValueError, "'X' was not found"):
            self.run_tool(sync_single_symbol, sheet, library, *names)
        self.assertEqual(library.read_bytes(), before)

    def test_a_unit_with_the_name_of_a_symbol_is_not_taken_for_it(self):
        sheet, library = self.files("Test:R")
        before = library.read_bytes()
        names = ("--embedded-name", "Test:R", "--library-name", "R_1_1", "--apply")
        with self.assertRaisesRegex(ValueError, "'R_1_1' was not found"):
            self.run_tool(sync_single_symbol, sheet, library, *names)
        self.assertEqual(library.read_bytes(), before)

    def test_a_renamed_copy_renames_its_units_too(self):
        text = self.sync("R_1", "--apply")[2].read_text(encoding="utf-8")
        self.assertEqual(
            re.findall(r'\(symbol "([^"]+)"', text), ["R", "R_1_1", "Q", "Q_1_1"]
        )

    def test_a_copy_for_another_symbol_takes_the_name_of_that_symbol(self):
        sheet, library = self.files("Test:R")
        names = ("--embedded-name", "Test:R", "--library-name", "Q", "--apply")
        self.run_tool(sync_single_symbol, sheet, library, *names)
        text = library.read_text(encoding="utf-8")
        self.assertEqual(
            re.findall(r'\(symbol "([^"]+)"', text), ["R", "R_1_1", "Q", "Q_1_1"]
        )

    @unittest.skipUnless(CLI_AVAILABLE, "KiCad CLI is unavailable")
    def test_kicad_still_reads_a_library_after_a_renamed_copy(self):
        library = self.sync("R_1", "--apply")[2]
        subprocess.run(
            [str(CLI), "sym", "export", "svg", "-o", str(self.folder), str(library)],
            check=True,
            capture_output=True,
        )


class RepairNoConnectsTests(SchematicToolCase):
    """Tests of ``no-connects``."""

    def check(self, symbols: list[str], items: list[str]) -> str:
        """Dry-run the tool on a sheet and return what it prints."""
        return self.run_tool(repair_no_connects, self.sheet(symbols, items), "--check")[
            1
        ]

    def displaced(self) -> Path:
        """A resistor with markers on pin 1 and 1.27 mm off pin 2, which has a stub."""
        return self.sheet(
            [RESISTOR],
            [
                Sheet.placed("R1", "Test:R", 50.8, 50.8),
                Sheet.wire(54.61, 50.8, 54.61, 48.26),
                Sheet.no_connect(46.99, 50.8),
                Sheet.no_connect(55.88, 50.8),
            ],
        )

    def test_a_dry_run_lists_the_move_and_writes_nothing(self):
        path = self.displaced()
        before = path.read_bytes()
        status, output = self.run_tool(repair_no_connects, path, "--check")
        self.assertEqual(status, 0)
        self.assertEqual(
            output,
            "valid_no_connects=1\nstale_no_connects=1\n"
            "55.88,50.8 -> 54.61,50.8 [R1.2]\n",
        )
        self.assertEqual(path.read_bytes(), before)

    def test_apply_moves_only_the_displaced_marker(self):
        for line_end in (b"\n", b"\r\n"):
            with self.subTest(line_end=line_end):
                path = self.displaced()
                before = path.read_bytes().replace(b"\n", line_end)
                path.write_bytes(before)
                status = self.run_tool(repair_no_connects, path, "--apply")[0]
                self.assertEqual(status, 0)
                self.assertEqual(
                    path.read_bytes(),
                    before.replace(b"(at 55.88 50.8)", b"(at 54.61 50.8)"),
                )

    def test_pins_shared_by_all_units_are_read(self):
        shared = Sheet.symbol(
            "Test:S", {"0_1": [Sheet.pin("1", 0, 0)], "1_1": [Sheet.pin("2", 5.08, 0)]}
        )
        only_shared = Sheet.symbol("Test:P", {"0_1": [Sheet.pin("", 0, 0)]})
        output = self.check(
            [shared, only_shared],
            [
                Sheet.placed("U1", "Test:S", 50.8, 50.8),
                Sheet.placed("U2", "Test:P", 76.2, 50.8),
                Sheet.no_connect(50.8, 50.8),
                Sheet.no_connect(55.88, 50.8),
                Sheet.no_connect(76.2, 50.8),
            ],
        )
        self.assertEqual(output, "valid_no_connects=3\nstale_no_connects=0\n")

    def test_a_marker_moves_onto_pins_that_one_symbol_stacks(self):
        stacked = Sheet.symbol(
            "Test:S", {"1_1": [Sheet.pin("1", 0, 0), Sheet.pin("2", 0, 0)]}
        )
        output = self.check(
            [stacked],
            [Sheet.placed("U1", "Test:S", 50.8, 50.8), Sheet.no_connect(52.07, 50.8)],
        )
        self.assertIn("52.07,50.8 -> 50.8,50.8 [U1.1, U1.2]", output)

    def test_the_placed_body_style_decides_the_pins(self):
        styles = Sheet.symbol(
            "Test:S",
            {
                "1_0": [Sheet.pin("1", 0, 0)],
                "1_1": [Sheet.pin("2", 5.08, 0)],
                "1_2": [Sheet.pin("2", 7.62, 0)],
            },
        )
        output = self.check(
            [styles],
            [
                Sheet.placed("U1", "Test:S", 50.8, 50.8),
                Sheet.placed("U2", "Test:S", 50.8, 76.2, extra="(body_style 2)"),
                Sheet.placed("U3", "Test:S", 50.8, 101.6, extra="(convert 2)"),
                Sheet.no_connect(50.8, 50.8),
                Sheet.no_connect(55.88, 50.8),
                Sheet.no_connect(58.42, 76.2),
                Sheet.no_connect(58.42, 101.6),
            ],
        )
        self.assertEqual(output, "valid_no_connects=4\nstale_no_connects=0\n")
        root = (self.folder / "board.kicad_sch").read_text(encoding="utf-8")
        self.assertEqual(len(self.pin_points(root)), 6)

    def test_a_symbol_edited_in_the_sheet_uses_its_own_copy(self):
        edited = Sheet.symbol("R_1", {"1_1": [Sheet.pin("1", -7.62, 0)]})
        output = self.check(
            [RESISTOR, edited],
            [
                Sheet.placed("R1", "Test:R", 50.8, 50.8, extra='(lib_name "R_1")'),
                Sheet.no_connect(43.18, 50.8),
            ],
        )
        self.assertEqual(output, "valid_no_connects=1\nstale_no_connects=0\n")

    def test_markers_on_wire_ends_and_sheet_pins_stay(self):
        output = self.check(
            [RESISTOR],
            [
                Sheet.placed("R1", "Test:R", 50.8, 50.8),
                Sheet.wire(54.61, 50.8, 55.88, 50.8),
                Sheet.no_connect(55.88, 50.8),
                Sheet.subsheet(101.6, 63.5),
                Sheet.no_connect(101.6, 63.5),
            ],
        )
        self.assertEqual(output, "valid_no_connects=2\nstale_no_connects=0\n")

    def test_a_marker_it_cannot_place_ends_with_one_message(self):
        near_two = Sheet.symbol(
            "Test:T", {"1_1": [Sheet.pin("1", -1.27, 0), Sheet.pin("2", 1.27, 0)]}
        )
        wired = [
            Sheet.wire(54.61, 50.8, 76.2, 50.8),
            Sheet.placed("R2", "Test:R", 80.01, 50.8),
        ]
        touching = [Sheet.placed("R2", "Test:R", 58.42, 50.8)]
        subsheet = [Sheet.wire(54.61, 50.8, 54.61, 25.4), Sheet.subsheet(54.61, 25.4)]
        for symbol, x, y, others, reason in (
            (RESISTOR, 76.2, 50.8, [], "exactly one grid cell"),
            (near_two, 50.8, 50.8, [], "ambiguous"),
            (RESISTOR, 54.61, 52.07, wired, "connected to another pin"),
            (RESISTOR, 54.61, 52.07, touching, "connected to another pin"),
            (RESISTOR, 54.61, 52.07, subsheet, "connected to another pin"),
        ):
            with self.subTest(reason=reason, others=others):
                name = re.search(r'"(Test:\w)"', symbol).group(1)
                path = self.sheet(
                    [symbol],
                    [
                        Sheet.placed("R1", name, 50.8, 50.8),
                        *others,
                        Sheet.no_connect(x, y),
                    ],
                )
                before = path.read_bytes()
                for mode in ("--check", "--apply"):
                    status, output = self.run_tool(repair_no_connects, path, mode)
                    self.assertEqual(status, 2)
                    self.assertEqual(len(output.splitlines()), 1)
                    self.assertIn(reason, output)
                    self.assertEqual(path.read_bytes(), before)

    @unittest.skipUnless(CLI_AVAILABLE, "KiCad CLI is unavailable")
    def test_kicad_agrees_with_the_pins_of_turned_and_mirrored_symbols(self):
        corner = Sheet.symbol("Test:C", {"1_1": [Sheet.pin("1", 2.54, 7.62)]})
        items = []
        for row, mirror in enumerate(("", "(mirror x)", "(mirror y)")):
            for column, turn in enumerate((0, 90, 180, 270)):
                x, y = 50.8 + 25.4 * column, 50.8 + 25.4 * row
                reference = f"R{row * 4 + column + 1}"
                items.append(Sheet.placed(reference, "Test:C", x, y, turn, mirror))
        path = self.sheet([corner], items)
        root = path.read_text(encoding="utf-8")
        markers = [Sheet.no_connect(*point) for point in self.pin_points(root)]
        path = self.sheet([corner], items + markers)
        self.assertEqual(len(markers), 12)
        self.assertFalse(
            self.violations(path) & {"no_connect_dangling", "pin_not_connected"}
        )

    @staticmethod
    def pin_points(root: str) -> list[tuple[float, float]]:
        """The pin ends the tool finds in a sheet, in mm."""
        return list(repair_no_connects.pin_endpoints(root))

    @unittest.skipUnless(CLI_AVAILABLE, "KiCad CLI is unavailable")
    def test_kicad_reads_the_same_nets_and_accepts_the_moved_marker(self):
        path = self.displaced()
        before = self.nets(path)
        self.assertIn("no_connect_dangling", self.violations(path))
        self.run_tool(repair_no_connects, path, "--apply")
        self.assertEqual(self.nets(path), before)
        self.assertFalse(
            self.violations(path) & {"no_connect_dangling", "pin_not_connected"}
        )


if __name__ == "__main__":
    unittest.main()
