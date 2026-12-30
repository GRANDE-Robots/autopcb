"""test_autoroute_prepare.py: tests of the source-bound board inventory.

Prepare a complete, source-bound board inventory without editing the source.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from verification import test_autoroute_inventory as inventory_fixtures
from verification import test_net_routing as net_fixtures
from verification import test_route_optimizer as route_fixtures
from pcb.route_validation import _drc
from core.toolchain import kicad_cli


class PrepareTests(unittest.TestCase):
    """Tests of the board preparation: parity conflicts, DRC findings and the inventory."""

    def test_parity_conflicts_identify_both_sides_or_fail_closed(self):
        api = self.api()
        helper = api.parity_blocked_nets
        finding = {
            "type": "net_conflict",
            "description": "Pad net (OLD) doesn't match net given by schematic (NEW)",
            "items": [{"uuid": "pad-1", "description": "Pad 7 [OLD] of D21"}],
        }
        self.assertEqual(
            helper({"schematic_parity": [finding]}, {"pad-1": "OLD"}), ("NEW", "OLD")
        )
        self.assertEqual(helper({"schematic_parity": []}, {}), ())
        for report, pads in (
            ({"schematic_parity": [finding]}, {}),
            ({"schematic_parity": [finding]}, {"pad-1": "OTHER"}),
            ({"schematic_parity": [{**finding, "type": "unknown"}]}, {"pad-1": "OLD"}),
            (
                {"schematic_parity": [{**finding, "description": "unreadable"}]},
                {"pad-1": "OLD"},
            ),
        ):
            with self.subTest(report=report, pads=pads), self.assertRaises(ValueError):
                helper(report, pads)

    def test_a_through_hole_pad_and_a_pad_without_its_net_are_conflicts_too(self):
        report = {
            "schematic_parity": [
                {
                    "type": "net_conflict",
                    "description": description,
                    "items": [{"uuid": pad, "description": f"PTH pad 1 [{net}] of R1"}],
                }
                for pad, net, description in (
                    (
                        "pad-1",
                        "OLD",
                        "Pad net (OLD) doesn't match net given by schematic (NEW)",
                    ),
                    (
                        "pad-2",
                        "<no net>",
                        "Pad missing net given by schematic (Net-(U1A-G))",
                    ),
                )
            ]
        }
        self.assertEqual(
            self.api().parity_blocked_nets(report, {"pad-1": "OLD", "pad-2": ""}),
            ("NEW", "Net-(U1A-G)", "OLD"),
        )

    def test_differences_about_parts_and_pins_leave_every_net_free(self):
        part = {"uuid": "part-1", "description": "Footprint R1"}
        report = {
            "schematic_parity": [
                {"type": kind, "description": description, "items": items}
                for kind, description, items in (
                    ("extra_footprint", "Extra footprint", [part]),
                    ("missing_footprint", "Missing footprint R2 (1.5K)", []),
                    ("duplicate_footprints", "Duplicate footprints", [part, part]),
                    (
                        "footprint_symbol_mismatch",
                        "A:R doesn't match footprint given by symbol (B:R)",
                        [part],
                    ),
                    (
                        "net_conflict",
                        "No corresponding pin found in schematic",
                        [{"uuid": "pad-1", "description": "PTH pad 77 [GND] of R1"}],
                    ),
                    (
                        "net_conflict",
                        "No pad found for pin 1 (GND) in schematic",
                        [part],
                    ),
                )
            ]
        }
        api = self.api()
        self.assertEqual(api.parity_blocked_nets(report, {"pad-1": "GND"}), ())
        api.verify_parity_copper_unchanged(
            {"parity_findings": 6, "parity_blocked_nets": []},
            [SimpleNamespace(net="GND")],
            [],
        )

    def test_existing_parity_conflict_nets_cannot_be_rerouted(self):
        from collections import namedtuple

        api = self.api()
        helper = api.verify_parity_copper_unchanged
        item = namedtuple("Item", "net location")
        baseline = {"parity_findings": 1, "parity_blocked_nets": ["NEW", "OLD"]}
        prior = [item("OLD", 1), item("NEW", 2), item("SAFE", 3)]
        helper(baseline, prior, [item("OLD", 1), item("NEW", 2), item("SAFE", 4)])
        with self.assertRaisesRegex(RuntimeError, "parity"):
            helper(baseline, prior, [item("OLD", 5), item("NEW", 2), item("SAFE", 3)])
        with self.assertRaisesRegex(RuntimeError, "parity"):
            helper({"parity_findings": 1, "parity_blocked_nets": None}, prior, prior)

    def test_native_drc_includes_every_severity(self):
        with tempfile.TemporaryDirectory(prefix="autopcb-all-severities-") as tmp:
            source = route_fixtures.RouteOptimizerTests.make_board(Path(tmp))
            cli = kicad_cli()
            report = _drc(cli, source, Path(tmp) / "drc.json")
            self.assertTrue(
                {"error", "warning", "exclusion"} <= set(report["included_severities"])
            )

    def test_native_parity_failure_cannot_be_reported_as_zero_findings(self):
        with tempfile.TemporaryDirectory(prefix="autopcb-missing-schematic-") as tmp:
            source = route_fixtures.RouteOptimizerTests.make_board(Path(tmp))
            cli = kicad_cli()
            with self.assertRaisesRegex(RuntimeError, "project has no v4.1.kicad_sch"):
                _drc(cli, source, Path(tmp) / "drc.json", schematic_parity=True)
            source.with_suffix(".kicad_sch").write_text("not a schematic")
            # KiCad 10 can exit successfully and emit an empty parity array
            # even though it failed to fetch the schematic netlist.
            with self.assertRaisesRegex(RuntimeError, "(?i)parity|schematic"):
                _drc(cli, source, Path(tmp) / "drc.json", schematic_parity=True)

    def api(self):
        """Return the ``pcb.net_routing.prepare`` module."""
        from pcb.net_routing import prepare

        return prepare

    def test_incomplete_or_suppressed_drc_is_not_a_pass(self):
        api = self.api()
        report = {
            "violations": [],
            "unconnected_items": [],
            "schematic_parity": [],
            "included_severities": ["error", "warning", "exclusion"],
            "ignored_checks": ["clearance"],
        }
        result = api.summarize_drc(report)
        self.assertEqual(result["ignored_checks"], ["clearance"])
        self.assertFalse(result["complete"])
        del report["schematic_parity"]
        with self.assertRaisesRegex(ValueError, "parity"):
            api.summarize_drc(report)

    def test_open_connections_that_kicad_does_not_list_count(self):
        import pcbnew

        with tempfile.TemporaryDirectory() as tmp:
            source = route_fixtures.RouteOptimizerTests.make_board(Path(tmp))
            board = pcbnew.LoadBoard(str(source))
            for index in range(500):
                net_fixtures.NativeNetRoutingTests.add_pad(
                    board, f"P{index}", (20 + index % 25, 20 + index // 25)
                )
            pcbnew.SaveBoard(str(source), board)
            report = _drc(kicad_cli(), source, Path(tmp) / "drc.json", save_refill=True)
            board = pcbnew.LoadBoard(str(source))
        self.assertEqual(len(report["unconnected_items"]), 499)
        summary = self.api().summarize_drc(report, board=board)
        self.assertEqual(summary["open_connections"], 501)

    def test_native_ignored_check_records_are_reported_by_key(self):
        api = self.api()
        report = {
            "violations": [],
            "unconnected_items": [],
            "schematic_parity": [],
            "included_severities": ["error", "warning", "exclusion"],
            "ignored_checks": [
                {"key": "missing_courtyard", "description": "no courtyard"}
            ],
        }
        try:
            result = api.summarize_drc(report)
        except ValueError as error:
            self.fail(f"Native KiCad ignored-check record was rejected: {error}")
        self.assertEqual(result["ignored_checks"], ["missing_courtyard"])

    def test_a_board_from_an_older_kicad_must_be_saved_once(self):
        api = self.api()
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            source = route_fixtures.RouteOptimizerTests.make_board(project)
            (project / "v4.1.kicad_sch").write_text(
                '(kicad_sch (version 20250114) (generator "eeschema") (paper "A4"))'
            )
            _drc(kicad_cli(), source, project / "fixture-drc.json", save_refill=True)
            text, count = re.subn(
                r"\(version \d+\)", "(version 20241229)", source.read_text(), count=1
            )
            self.assertEqual(count, 1)
            self.assertIn(' user "F.Silkscreen")', text)
            for older in (text, text.replace(' user "F.Silkscreen")', " user)")):
                source.write_text(older)
                with self.assertRaisesRegex(
                    RuntimeError, "older KiCad.*save it once, and route again"
                ):
                    api.prepare_project(project)

    def test_native_preparation_keeps_saved_sources_and_includes_all_nets(self):
        api = self.api()
        schematic = """(kicad_sch (version 20250114) (generator "eeschema")
          (uuid "6b6b7707-0425-4195-9c79-1824e2f1a24e") (paper "A4")
          (lib_symbols) (sheet_instances (path "/" (page "1"))) (embedded_fonts no))"""
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            source = route_fixtures.RouteOptimizerTests.make_board(
                project, crossing=True
            )
            (project / "v4.1.kicad_sch").write_text(schematic, encoding="utf-8")
            # The route fixture intentionally writes a partial synthetic stackup;
            # let KiCad normalize it before recording this test's baseline.
            cli = kicad_cli()
            _drc(cli, source, project / "fixture-drc.json", save_refill=True)
            before = {p.name: p.read_bytes() for p in project.iterdir() if p.is_file()}
            result = api.prepare_project(project)
            after = {p.name: p.read_bytes() for p in project.iterdir() if p.is_file()}
            self.assertEqual(before, after)
            self.assertEqual(
                {item["name"] for item in result["nets"]}, {"SIGNAL", "OTHER"}
            )
            self.assertIn("work", result)
            self.assertEqual(
                [item["name"] for item in result["work"]["items"]], ["SIGNAL"]
            )
            self.assertIn("OTHER", result["work"]["blocked_nets"])
            self.assertIn("style", result)
            self.assertIn("passed", result["style"])
            self.assertIn("reference_copper", result)
            self.assertIn(
                result["reference_copper"]["status"],
                {"sampled_unverified", "missing_project_rules"},
            )
            self.assertFalse(result["reference_copper"]["electrically_verified"])
            self.assertGreater(result["drc"]["open_connections"], 0)
            self.assertEqual(result["status"], "prepared_incomplete")
            self.assertTrue(result["completion_issues"])

    def test_no_connect_markers_count_on_every_sheet_of_the_project(self):
        import pcbnew

        uses = inventory_fixtures.SchematicNoConnectTests.USES
        text = inventory_fixtures.SheetText
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            source = route_fixtures.RouteOptimizerTests.make_board(project)
            source.with_suffix(".kicad_sch").write_text(
                text.document(
                    text.ROOT,
                    text.marked("Pin", (50, 50), {f"/{text.ROOT}": "J3"}),
                    text.part("Pin", (60, 50), {f"/{text.ROOT}": "J4"}),
                    text.marked("Shared", (70, 50), {f"/{text.ROOT}": "J5"}),
                    *(text.sheet("child.kicad_sch", use) for use in uses),
                )
            )
            references = {
                f"/{text.ROOT}/{use}": reference
                for use, reference in zip(uses, ("J6", "J7"))
            }
            (project / "child.kicad_sch").write_text(
                text.document(uses[0], text.marked("Pin", (50, 50), references))
            )
            board = pcbnew.LoadBoard(str(source))
            pads = {}
            for index in range(3, 8):
                name = f"unconnected-(J{index}-A-Pad1)"
                board.Add(pcbnew.NETINFO_ITEM(board, name))
                part = net_fixtures.NativeNetRoutingTests.add_pad(
                    board, f"J{index}", (index + 0.5, 1), net_name=name
                )
                pads[part.Pads()[0].m_Uuid.AsString()] = part.GetReference()
            pcbnew.SaveBoard(str(source), board)
            result = self.api().prepare_project(project)
        self.assertEqual(
            {pads[uid] for uid in result["verified_no_connect_pad_ids"]},
            {"J3", "J5", "J6", "J7"},
        )
        self.assertEqual(
            [pads[uid] for uid in result["unverified_no_connect_pad_ids"]], ["J4"]
        )
        self.assertIn("unverified pads: 1", result["completion_issues"])


if __name__ == "__main__":
    unittest.main()
