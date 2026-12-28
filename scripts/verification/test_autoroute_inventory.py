"""test_autoroute_inventory.py: check that board-wide coverage never silently discards
nets or uncertain pads.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import importlib.util
import inspect
import hashlib
import tempfile
import unittest
import uuid
from pathlib import Path

import pcbnew

from pcb.route_optimizer import mm
from verification import test_net_routing as net_fixtures
from verification import test_route_optimizer as route_fixtures


class BoardInventoryTests(unittest.TestCase):
    """Checks that the board inventory keeps every net, pad island and copper island."""

    def inventory(self, board, no_connects=()):
        """Read the net inventory of a board.

        Inputs:
            board: The loaded KiCad board.
            no_connects: Reference and pin number of the pins left open on purpose.
        Outputs:
            The board inventory from ``inventory_board``.
        """
        self.assertIsNotNone(importlib.util.find_spec("pcb.net_routing.inventory"))
        from pcb.net_routing.inventory import inventory_board

        return inventory_board(board, no_connects=no_connects)

    def test_discovers_disconnected_pads_and_copper_only_nets(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = route_fixtures.RouteOptimizerTests.make_board(
                Path(tmp), crossing=True
            )
            board = pcbnew.LoadBoard(str(source))
            inventory = self.inventory(board)
            nets = {net.name: net for net in inventory.nets}
            self.assertEqual(set(nets), {"SIGNAL", "OTHER"})
            self.assertEqual(len(nets["SIGNAL"].pad_ids), 2)
            self.assertEqual(len(nets["SIGNAL"].pad_islands), 2)
            self.assertEqual(len(nets["OTHER"].track_ids), 1)
            self.assertEqual(nets["OTHER"].pad_ids, ())

    def test_a_repeated_pad_id_is_named_with_the_way_to_repair_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = route_fixtures.RouteOptimizerTests.make_board(Path(tmp))
            first, second = (
                part.Pads()[0].m_Uuid.AsString()
                for part in pcbnew.LoadBoard(str(source)).GetFootprints()
            )
            text = source.read_text(encoding="utf-8").replace(second, first)
            source.write_text(text, encoding="utf-8")
            with self.assertRaisesRegex(
                ValueError, "same ID, among them pad 1 of J[12].*save it and retry"
            ):
                self.inventory(pcbnew.LoadBoard(str(source)))

    def test_connected_pad_islands_are_counted_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = route_fixtures.RouteOptimizerTests.make_board(Path(tmp))
            board = pcbnew.LoadBoard(str(source))
            track = pcbnew.PCB_TRACK(board)
            track.SetStart(pcbnew.VECTOR2I(mm(2), mm(2)))
            track.SetEnd(pcbnew.VECTOR2I(mm(8), mm(5)))
            track.SetLayer(pcbnew.F_Cu)
            track.SetWidth(mm(0.2))
            track.SetNetCode(board.FindNet("SIGNAL").GetNetCode())
            board.Add(track)
            net = self.inventory(board).nets[0]
            self.assertEqual(len(net.pad_islands), 1)
            self.assertEqual(set(net.pad_islands[0]), set(net.pad_ids))

    def test_isolated_track_island_is_inventoried_even_when_pads_are_connected(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = route_fixtures.RouteOptimizerTests.make_board(Path(tmp))
            board = pcbnew.LoadBoard(str(source))
            for a, b in (((2, 2), (8, 5)), ((2, 6), (4, 6))):
                track = pcbnew.PCB_TRACK(board)
                track.SetStart(pcbnew.VECTOR2I(mm(a[0]), mm(a[1])))
                track.SetEnd(pcbnew.VECTOR2I(mm(b[0]), mm(b[1])))
                track.SetLayer(pcbnew.F_Cu)
                track.SetWidth(mm(0.2))
                track.SetNetCode(board.FindNet("SIGNAL").GetNetCode())
                board.Add(track)
            net = self.inventory(board).nets[0]
            self.assertTrue(hasattr(net, "copper_islands"))
            self.assertEqual(len(net.pad_islands), 1)
            self.assertEqual(len(net.copper_islands), 2)

    def test_native_route_search_sees_isolated_tracks_without_pads(self):
        from pcb.net_routing.model import Budget, Limits
        from pcb.net_routing.native import discover

        with tempfile.TemporaryDirectory() as tmp:
            source = route_fixtures.RouteOptimizerTests.make_board(Path(tmp))
            board = pcbnew.LoadBoard(str(source))
            for a, b in (((2, 2), (8, 5)), ((2, 6), (4, 6))):
                track = pcbnew.PCB_TRACK(board)
                track.SetStart(pcbnew.VECTOR2I(mm(a[0]), mm(a[1])))
                track.SetEnd(pcbnew.VECTOR2I(mm(b[0]), mm(b[1])))
                track.SetLayer(pcbnew.F_Cu)
                track.SetWidth(mm(0.2))
                track.SetNetCode(board.FindNet("SIGNAL").GetNetCode())
                board.Add(track)
            board.GetConnectivity().Build(board)
            result = discover(board, "SIGNAL", ("F.Cu",), Budget(Limits()))
            self.assertEqual(len(result.net.islands), 2)
            self.assertTrue(any(not island.pad_ids for island in result.net.islands))

    def test_whole_net_validation_includes_isolated_track_island(self):
        from pcb.net_routing.workflow import plan_nets

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            source = route_fixtures.RouteOptimizerTests.make_board(project)
            board = pcbnew.LoadBoard(str(source))
            for a, b in (((2, 2), (8, 5)), ((2, 6), (4, 6))):
                track = pcbnew.PCB_TRACK(board)
                track.SetStart(pcbnew.VECTOR2I(mm(a[0]), mm(a[1])))
                track.SetEnd(pcbnew.VECTOR2I(mm(b[0]), mm(b[1])))
                track.SetLayer(pcbnew.F_Cu)
                track.SetWidth(mm(0.2))
                track.SetNetCode(board.FindNet("SIGNAL").GetNetCode())
                board.Add(track)
            pcbnew.SaveBoard(str(source), board)
            result = plan_nets(
                net_fixtures.NativeNetRoutingTests.config(), project, validate=True
            )
            self.assertEqual(result["status"], "validated_sampled_candidate", result)
            self.assertIn("whole_net_copper_connectivity", result["validation"])
            self.assertEqual(
                result["validation"]["whole_net_copper_connectivity"],
                "all_requested_copper_connected",
            )
            self.assertEqual(result["validation"]["candidate_unconnected"], 0)

    def test_whole_net_validation_rejects_a_remaining_orphan_island(self):
        from pcb.route_cli import campaign_changes
        from pcb.route_optimizer import Point, Route, Segment
        from pcb.route_validation import (
            CandidateRejected,
            RouteContract,
            validate_routes,
        )

        self.assertIn(
            "require_full_nets", inspect.signature(validate_routes).parameters
        )
        with tempfile.TemporaryDirectory() as tmp:
            source = route_fixtures.RouteOptimizerTests.make_board(Path(tmp))
            board = pcbnew.LoadBoard(str(source))
            orphan = pcbnew.PCB_TRACK(board)
            orphan.SetStart(pcbnew.VECTOR2I(mm(2), mm(6)))
            orphan.SetEnd(pcbnew.VECTOR2I(mm(4), mm(6)))
            orphan.SetLayer(pcbnew.F_Cu)
            orphan.SetWidth(mm(0.2))
            orphan.SetNetCode(board.FindNet("SIGNAL").GetNetCode())
            board.Add(orphan)
            pcbnew.SaveBoard(str(source), board)
            a, bend, b = (Point.from_mm(value) for value in ([2, 2], [5, 2], [8, 5]))
            segments = (Segment(a, bend, "F.Cu"), Segment(bend, b, "F.Cu"))
            candidate = Route(segments, (), (), 0, 0, 0, 0)
            changes = campaign_changes(candidate, "SIGNAL", mm(0.2), mm(0.6), mm(0.3))
            contract = RouteContract("SIGNAL", a, "F.Cu", b, "F.Cu")
            with self.assertRaisesRegex(
                CandidateRejected, "copper.*island"
            ) as rejected:
                validate_routes(
                    source,
                    hashlib.sha256(source.read_bytes()).hexdigest(),
                    changes,
                    [contract],
                    require_full_nets=True,
                )
            evidence = rejected.exception.evidence
            self.assertEqual(evidence["status"], "rejected")
            self.assertEqual(evidence["unjoined_nets"], ["SIGNAL"])

    def test_single_pad_net_still_gets_a_whole_net_contract(self):
        from pcb.net_routing.native import contracts

        with tempfile.TemporaryDirectory() as tmp:
            source = route_fixtures.RouteOptimizerTests.make_board(Path(tmp))
            board = pcbnew.LoadBoard(str(source))
            board.Remove(board.FindFootprintByReference("J2"))
            result = contracts(board, ("SIGNAL",))
            self.assertEqual(len(result), 1)
            self.assertEqual(result[0].start, result[0].end)

    def test_unassigned_copper_is_never_discarded(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = route_fixtures.RouteOptimizerTests.make_board(Path(tmp))
            board = pcbnew.LoadBoard(str(source))
            track = pcbnew.PCB_TRACK(board)
            track.SetStart(pcbnew.VECTOR2I(mm(1), mm(6)))
            track.SetEnd(pcbnew.VECTOR2I(mm(3), mm(6)))
            track.SetWidth(mm(0.2))
            track.SetLayer(pcbnew.F_Cu)
            board.Add(track)
            self.assertIn(
                track.m_Uuid.AsString(), self.inventory(board).unassigned_copper_ids
            )

    def test_unconnected_name_is_not_evidence_of_intent(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = route_fixtures.RouteOptimizerTests.make_board(Path(tmp))
            board = pcbnew.LoadBoard(str(source))
            name = "unconnected-(J3-Pad1)"
            board.Add(pcbnew.NETINFO_ITEM(board, name))
            footprint = net_fixtures.NativeNetRoutingTests.add_pad(
                board, "J3", (4, 5), net_name=name
            )
            uid = next(iter(footprint.Pads())).m_Uuid.AsString()
            inventory = self.inventory(board)
            self.assertIn(uid, inventory.unverified_no_connect_pad_ids)
            self.assertIn(name, {net.name for net in inventory.nets})

    def test_empty_electrical_pad_is_not_treated_as_a_mechanical_hole(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = route_fixtures.RouteOptimizerTests.make_board(Path(tmp))
            board = pcbnew.LoadBoard(str(source))
            footprint = net_fixtures.NativeNetRoutingTests.add_pad(board, "J3", (4, 5))
            pad = next(iter(footprint.Pads()))
            pad.SetNetCode(0)
            inventory = self.inventory(board)
            self.assertIn(pad.m_Uuid.AsString(), inventory.unassigned_pad_ids)

    def test_paste_only_pad_is_not_an_unassigned_electrical_terminal(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = route_fixtures.RouteOptimizerTests.make_board(Path(tmp))
            board = pcbnew.LoadBoard(str(source))
            footprint = net_fixtures.NativeNetRoutingTests.add_pad(board, "J3", (4, 5))
            pad = next(iter(footprint.Pads()))
            pad.SetNetCode(0)
            layer_set = pcbnew.LSET()
            layer_set.AddLayer(pcbnew.B_Paste)
            pad.SetLayerSet(layer_set)
            self.assertNotIn(
                pad.m_Uuid.AsString(), self.inventory(board).unassigned_pad_ids
            )

    def test_a_pad_is_verified_only_when_its_pin_is_known_to_be_open(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = route_fixtures.RouteOptimizerTests.make_board(Path(tmp))
            board = pcbnew.LoadBoard(str(source))
            pads = {}
            for reference, name in (
                ("J3", "unconnected-(J3-Pad1)"),
                ("J4", "unconnected-(J4-Pad1)"),
                ("J5", ""),
                ("J6", ""),
            ):
                if name:
                    board.Add(pcbnew.NETINFO_ITEM(board, name))
                part = net_fixtures.NativeNetRoutingTests.add_pad(
                    board, reference, (4, 5), net_name=name
                )
                pads[reference] = part.Pads()[0].m_Uuid.AsString()
            inventory = self.inventory(board, {("J3", "1"), ("J5", "1")})
            self.assertEqual(
                set(inventory.verified_no_connect_pad_ids), {pads["J3"], pads["J5"]}
            )
            self.assertEqual(inventory.unverified_no_connect_pad_ids, (pads["J4"],))
            self.assertEqual(inventory.unassigned_pad_ids, (pads["J6"],))


class SheetText:
    """Writes small schematics whose parts have one pin, at the part's position."""

    ROOT = "11111111-1111-4111-8111-111111111111"

    @staticmethod
    def part(symbol: str, at: tuple[int, int], references: dict[str, str]) -> str:
        """Place a part.

        Inputs:
            symbol: Name in the library of ``document``.
            at: Position in mm.
            references: Reference designator by the path of each sheet instance.
        Outputs:
            The symbol's text.
        """
        first = next(iter(references.values()))
        instances = "".join(
            f'(path "{path}" (reference "{reference}") (unit 1))'
            for path, reference in references.items()
        )
        return (
            f'(symbol (lib_id "T:{symbol}") (at {at[0]} {at[1]} 0) (unit 1)'
            f' (on_board yes) (uuid "{uuid.uuid4()}")'
            f' (property "Reference" "{first}" (at 0 0 0))'
            f' (instances (project "p" {instances})))'
        )

    @classmethod
    def marked(cls, symbol: str, at: tuple[int, int], references: dict) -> str:
        """Place a part with a no-connect marker on its pin; inputs as for ``part``."""
        return f"{cls.part(symbol, at, references)} (no_connect (at {at[0]} {at[1]}))"

    @classmethod
    def sheet(cls, file: str, identifier: str) -> str:
        """Place a sub-sheet of the root sheet.

        Inputs:
            file: Name of the sheet's file.
            identifier: UUID of this use of the sheet.
        Outputs:
            The sheet's text.
        """
        return (
            f'(sheet (at 100 100) (size 20 20) (uuid "{identifier}")'
            f' (property "Sheetname" "{identifier}" (at 0 0 0))'
            f' (property "Sheetfile" "{file}" (at 0 0 0))'
            f' (instances (project "p" (path "/{cls.ROOT}" (page "2")))))'
        )

    @staticmethod
    def document(identifier: str, *items: str) -> str:
        """A schematic file with the parts ``Pin``, whose pin belongs to unit 1, and
        ``Shared``, whose pin belongs to every unit."""
        library = "".join(
            f'(symbol "T:{name}" (symbol "{name}_{unit}_1"'
            ' (pin passive line (at 0 0 0) (length 0) (name "A") (number "1"))))'
            for name, unit in (("Pin", 1), ("Shared", 0))
        )
        return (
            f'(kicad_sch (version 20250114) (generator "eeschema") (uuid "{identifier}")'
            f' (paper "A4") (lib_symbols {library}) {" ".join(items)}'
            ' (sheet_instances (path "/" (page "1"))))'
        )


class SchematicNoConnectTests(unittest.TestCase):
    """Checks which pins of a saved schematic count as left open on purpose."""

    USES = (
        "22222222-2222-4222-8222-222222222222",
        "33333333-3333-4333-8333-333333333333",
    )

    def no_connects(self, *items, child=()):
        """Read the intentionally open pins of a schematic.

        Inputs:
            items: Texts on the root sheet.
            child: Texts on the sheet file ``child.kicad_sch``.
        Outputs:
            Pairs of reference and pin number.
        """
        from pcb.net_routing.inventory import schematic_no_connects

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "p.kicad_sch"
            root.write_text(SheetText.document(SheetText.ROOT, *items))
            (root.parent / "child.kicad_sch").write_text(
                SheetText.document(str(uuid.uuid4()), *child)
            )
            return schematic_no_connects(root)

    def test_a_marker_on_a_sub_sheet_counts(self):
        path = f"/{SheetText.ROOT}/{self.USES[0]}"
        self.assertEqual(
            self.no_connects(
                SheetText.sheet("child.kicad_sch", self.USES[0]),
                child=(SheetText.marked("Pin", (50, 50), {path: "J3"}),),
            ),
            {("J3", "1")},
        )

    def test_a_marker_counts_for_every_use_of_its_sheet(self):
        references = {
            f"/{SheetText.ROOT}/{use}": reference
            for use, reference in zip(self.USES, ("J3", "J4"))
        }
        self.assertEqual(
            self.no_connects(
                *(SheetText.sheet("child.kicad_sch", use) for use in self.USES),
                child=(SheetText.marked("Pin", (50, 50), references),),
            ),
            {("J3", "1"), ("J4", "1")},
        )

    def test_a_marker_counts_on_a_pin_that_belongs_to_every_unit(self):
        self.assertEqual(
            self.no_connects(
                SheetText.marked("Shared", (50, 50), {f"/{SheetText.ROOT}": "JP1"})
            ),
            {("JP1", "1")},
        )

    def test_a_pin_without_a_marker_or_joined_to_another_pin_does_not_count(self):
        path = f"/{SheetText.ROOT}"
        self.assertEqual(
            self.no_connects(
                SheetText.part("Pin", (50, 50), {path: "J3"}),
                SheetText.marked("Pin", (60, 50), {path: "J4"}),
                SheetText.part("Pin", (70, 50), {path: "J5"}),
                "(wire (pts (xy 60 50) (xy 70 50)))",
            ),
            set(),
        )


if __name__ == "__main__":
    unittest.main()
