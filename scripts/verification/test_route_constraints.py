"""test_route_constraints.py: tests of electrical screening in route planning.

Exercise electrical screening and its integration with route planning.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from pcb.route_cli import main, plan
from pcb.route_constraints import ElectricalConstraints, ExistingVia
from pcb.route_native import read_native_obstacles
from pcb.grid.copper import COPPER_LAYERS, Segment, Via
from pcb.grid.points import Point
from pcb.grid.route import NoGridRoute, Route
from pcb.grid.router import GridRouter
from pcb.grid.units import mm
from verification import test_route_optimizer as fixtures


class RouteConstraintTests(unittest.TestCase):
    """Tests of the electrical limits that screen routes and vias during planning."""

    @staticmethod
    def save_rules(source: Path, **rules) -> None:
        """Save a project beside a board with the given design rules in mm."""
        default = {
            "name": "Default",
            "clearance": 0.2,
            "track_width": 0.2,
            "via_diameter": 0.6,
            "via_drill": 0.3,
        }
        source.with_suffix(".kicad_pro").write_text(
            json.dumps(
                {
                    "board": {"design_settings": {"rules": rules}},
                    "net_settings": {"classes": [default]},
                }
            )
        )

    @staticmethod
    def config() -> dict:
        """Return a route planning configuration that carries the electrical limits."""
        data = fixtures.RouteOptimizerTests.config()
        data["electrical"] = fixtures.RouteOptimizerTests.electrical()
        return data

    def test_missing_limits_are_not_assessed(self):
        result = plan(fixtures.RouteOptimizerTests.config(), Path("."))
        self.assertEqual(result["electrical"]["status"], "not_assessed")

    def test_insufficient_current_or_voltage_and_clearance_are_rejected(self):
        for field, value, message in (
            ("current_a", 1.01, "No requested layer"),
            ("voltage_difference_v", 5.01, "voltage difference"),
        ):
            data = self.config()
            data["electrical"][field] = value
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, message):
                plan(data, Path("."))
        data = self.config()
        data["clearance_mm"] = 0.19
        with self.assertRaisesRegex(ValueError, "clearance"):
            plan(data, Path("."))

    def test_ineligible_layer_is_excluded_and_endpoint_must_be_eligible(self):
        data = self.config()
        data["electrical"]["tracks"]["B.Cu"]["max_current_a"] = 0.05
        result = plan(data, Path("."))
        self.assertEqual(result["electrical"]["eligible_layers"], ["F.Cu"])
        self.assertIn("B.Cu", result["electrical"]["excluded_layers"])
        data["end"]["layer"] = "B.Cu"
        with self.assertRaisesRegex(ValueError, "endpoint layer"):
            plan(data, Path("."))

    def test_no_via_rating_disables_layer_transition_before_search(self):
        data = self.config()
        data["electrical"].pop("via")
        data["end"]["layer"] = "B.Cu"
        with self.assertRaises(NoGridRoute):
            plan(data, Path("."))
        data["end"]["layer"] = "F.Cu"
        self.assertEqual(
            plan(data, Path("."))["electrical"]["status"], "within_supplied_limits"
        )

    def test_via_current_and_geometry_are_enforced(self):
        data = self.config()
        data["end"]["layer"] = "B.Cu"
        result = plan(data, Path("."))
        self.assertEqual(result["via_count"], 1)
        self.assertEqual(len(result["electrical"]["via_checks"]), 1)
        data["electrical"]["via"]["max_current_a"] = 0.05
        with self.assertRaises(NoGridRoute):
            plan(data, Path("."))
        data["electrical"]["via"]["max_current_a"] = 1
        data["electrical"]["via"]["min_drill_mm"] = 0.4
        with self.assertRaises(NoGridRoute):
            plan(data, Path("."))

    def test_route_voltage_drop_is_checked_with_track_and_via_resistance(self):
        data = self.config()
        result = plan(data, Path("."))
        electrical = result["electrical"]["voltage_drop"]
        self.assertGreater(electrical["estimated_v"], 0)
        self.assertGreater(electrical["estimated_power_w"], 0)
        data["electrical"]["voltage_drop"]["max_v"] = electrical["estimated_v"] / 2
        with self.assertRaisesRegex(ValueError, "voltage-drop"):
            plan(data, Path("."))
        data = self.config()
        data["end"]["layer"] = "B.Cu"
        data["electrical"]["voltage_drop"]["max_v"] = 0.005
        with self.assertRaisesRegex(ValueError, "voltage-drop"):
            plan(data, Path("."))

    def test_voltage_drop_units_for_a_known_straight_copper_trace(self):
        data = self.config()["electrical"]
        data["current_a"] = 5
        data["tracks"]["F.Cu"]["max_current_a"] = 5
        data["voltage_drop"]["copper_resistivity_ohm_mm"] = 0.000017
        limit = ElectricalConstraints.from_config(data)
        route = Route(
            (Segment(Point(mm(0), mm(0)), Point(mm(100), mm(0)), "F.Cu"),),
            (),
            (),
            100,
            0,
            0,
            0,
        )
        result = limit.check_voltage_drop(route, mm(0.25))
        resistance = 0.000017 * 100 / (0.25 * 0.035)
        self.assertAlmostEqual(result["estimated_resistance_ohm"], resistance)
        self.assertAlmostEqual(result["estimated_v"], 5 * resistance)
        self.assertAlmostEqual(result["estimated_power_w"], 25 * resistance)

    def test_existing_via_requires_matching_native_geometry(self):
        limits = ElectricalConstraints.from_config(self.config()["electrical"])
        at = Point(mm(1), mm(2))
        via = Via(at, "F.Cu", "B.Cu")
        route = Route((), (), (via,), 0, 0, 0, 0)
        valid = ExistingVia(
            at,
            "SIGNAL",
            tuple((layer, mm(0.6)) for layer in COPPER_LAYERS),
            mm(0.3),
            True,
        )
        self.assertEqual(limits.eligible_existing_vias((valid,), "SIGNAL"), {at})
        self.assertEqual(
            limits.check_vias(route, "SIGNAL", mm(0.6), mm(0.3), (valid,))[0]["kind"],
            "existing",
        )
        bad = ExistingVia(at, "SIGNAL", valid.sizes, mm(0.2), True)
        self.assertEqual(limits.eligible_existing_vias((bad,), "SIGNAL"), set())
        with self.assertRaisesRegex(ValueError, "geometry"):
            limits.check_vias(route, "SIGNAL", mm(0.6), mm(0.3), (bad,))
        with self.assertRaisesRegex(ValueError, "not established"):
            limits.check_vias(route, "SIGNAL", mm(0.6), mm(0.3), ())

    def test_via_reuse_checks_every_real_layer_without_requiring_nonexistent_layers(
        self,
    ):
        limits = ElectricalConstraints.from_config(self.config()["electrical"])
        at = Point(mm(1), mm(2))
        layers = ("F.Cu", "In1.Cu", "In2.Cu", "In3.Cu", "In4.Cu", "B.Cu")
        valid = ExistingVia(
            at, "SIGNAL", tuple((layer, mm(0.6)) for layer in layers), mm(0.3), True
        )
        self.assertEqual(limits.eligible_existing_vias((valid,), "SIGNAL"), {at})
        route = Route((), (), (Via(at, "F.Cu", "B.Cu"),), 0, 0, 0, 0)
        self.assertEqual(
            limits.check_vias(route, "SIGNAL", mm(0.6), mm(0.3), (valid,))[0]["kind"],
            "existing",
        )
        narrow = ExistingVia(
            at,
            "SIGNAL",
            tuple(
                (layer, limits.via.minimum_size - 1 if layer == "In3.Cu" else size)
                for layer, size in valid.sizes
            ),
            mm(0.3),
            True,
        )
        self.assertEqual(limits.eligible_existing_vias((narrow,), "SIGNAL"), set())
        with self.assertRaisesRegex(ValueError, "below"):
            limits.check_vias(route, "SIGNAL", mm(0.6), mm(0.3), (narrow,))
        missing = ExistingVia(at, "SIGNAL", valid.sizes[:-1], mm(0.3), True)
        self.assertEqual(limits.eligible_existing_vias((missing,), "SIGNAL"), set())
        duplicate = ExistingVia(
            at, "SIGNAL", (*valid.sizes, valid.sizes[0]), mm(0.3), True
        )
        self.assertEqual(limits.eligible_existing_vias((duplicate,), "SIGNAL"), set())

    def test_invalid_or_unknown_electrical_inputs_fail_closed(self):
        for field, value in (
            ("current_a", float("nan")),
            ("current_a", True),
            ("voltage_difference_v", None),
        ):
            data = self.config()["electrical"]
            data[field] = value
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                ElectricalConstraints.from_config(data)
        data = self.config()["electrical"]
        data["tracks"]["F.Cu"]["basis"] = " "
        with self.assertRaisesRegex(ValueError, "basis"):
            ElectricalConstraints.from_config(data)
        data = self.config()["electrical"]
        del data["current_basis"]
        with self.assertRaisesRegex(ValueError, "basis"):
            ElectricalConstraints.from_config(data)

    def test_native_via_sizes_are_read_per_layer_without_default_width(self):
        import pcbnew

        with tempfile.TemporaryDirectory(prefix="autopcb-via-snapshot-") as directory:
            project = Path(directory)
            source = fixtures.RouteOptimizerTests.make_board(project)
            board = pcbnew.LoadBoard(str(source))
            board.SetCopperLayerCount(4)
            via = pcbnew.PCB_VIA(board)
            via.SetPosition(pcbnew.VECTOR2I(mm(5), mm(3)))
            via.SetWidth(mm(0.6))
            via.SetDrill(mm(0.3))
            via.SetNetCode(board.FindNet("SIGNAL").GetNetCode())
            board.Add(via)
            pcbnew.SaveBoard(str(source), board)
            snapshot = read_native_obstacles(source, "SIGNAL")
            self.assertEqual(len(snapshot.vias), 1)
            self.assertEqual(
                dict(snapshot.vias[0].sizes),
                {layer: mm(0.6) for layer in ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")},
            )
            self.assertEqual(snapshot.vias[0].drill, mm(0.3))
            self.assertTrue(snapshot.vias[0].through)
            board.SetCopperLayerCount(6)
            pcbnew.SaveBoard(str(source), board)
            six = read_native_obstacles(source, "SIGNAL")
            self.assertEqual(
                dict(six.vias[0].sizes),
                {
                    layer: mm(0.6)
                    for layer in (
                        "F.Cu",
                        "In1.Cu",
                        "In2.Cu",
                        "In3.Cu",
                        "In4.Cu",
                        "B.Cu",
                    )
                },
            )

    def test_native_diagonal_envelopes_cover_copper_without_blocking_full_box(self):
        import pcbnew

        with tempfile.TemporaryDirectory(
            prefix="autopcb-diagonal-obstacles-"
        ) as directory:
            project = Path(directory)
            source = fixtures.RouteOptimizerTests.make_board(project)
            board = pcbnew.LoadBoard(str(source))
            trace = pcbnew.PCB_TRACK(board)
            trace.SetStart(pcbnew.VECTOR2I(mm(1), mm(1)))
            trace.SetEnd(pcbnew.VECTOR2I(mm(9), mm(7)))
            trace.SetWidth(mm(0.2))
            trace.SetLayer(pcbnew.F_Cu)
            trace.SetNetCode(board.FindNet("SIGNAL").GetNetCode())
            board.Add(trace)
            pcbnew.SaveBoard(str(source), board)
            boxes = [
                o
                for o in read_native_obstacles(source, "SIGNAL").obstacles
                if o.net == "SIGNAL" and o.kind == "copper"
            ]
            self.assertGreater(len(boxes), 1)
            for index in range(101):
                x = mm(1) + mm(8) * index // 100
                y = mm(1) + mm(6) * index // 100
                self.assertTrue(
                    any(
                        o.lower.x <= x <= o.upper.x and o.lower.y <= y <= o.upper.y
                        for o in boxes
                    )
                )
            self.assertFalse(
                any(
                    o.lower.x <= mm(1) <= o.upper.x and o.lower.y <= mm(7) <= o.upper.y
                    for o in boxes
                )
            )

    def test_tracks_keep_the_edge_clearance_of_the_project_inside_any_outline(self):
        import pcbnew

        def at(x, y):
            """A KiCad position from millimetres."""
            return pcbnew.VECTOR2I(mm(x), mm(y))

        with tempfile.TemporaryDirectory(prefix="autopcb-outline-") as directory:
            source = fixtures.RouteOptimizerTests.make_board(Path(directory))
            board = pcbnew.LoadBoard(str(source))
            for item in list(board.GetDrawings()):
                if item.GetLayer() == pcbnew.Edge_Cuts:
                    board.Delete(item)
            # An L shape, with a round hole that a footprint cuts out.
            corners = ((0, 0), (20, 0), (20, 10), (10, 10), (10, 20), (0, 20))
            for first, last in zip(corners, (*corners[1:], corners[0])):
                edge = pcbnew.PCB_SHAPE(board, pcbnew.SHAPE_T_SEGMENT)
                edge.SetStart(at(*first))
                edge.SetEnd(at(*last))
                edge.SetLayer(pcbnew.Edge_Cuts)
                edge.SetWidth(mm(0.1))
                board.Add(edge)
            part = board.FindFootprintByReference("J1")
            hole = pcbnew.PCB_SHAPE(part, pcbnew.SHAPE_T_CIRCLE)
            hole.SetCenter(at(15, 5))
            hole.SetEnd(at(17, 5))
            hole.SetLayer(pcbnew.Edge_Cuts)
            part.Add(hole)
            pcbnew.SaveBoard(str(source), board)
            self.save_rules(source, min_copper_edge_clearance=0.3)
            outline = tuple(
                item
                for item in read_native_obstacles(source, "SIGNAL").obstacles
                if item.kind == "keepout"
            )
        model = fixtures.router(
            lower=Point(0, 0),
            upper=Point(mm(20), mm(20)),
            clearance=mm(0.5),
            obstacles=outline,
        )
        # Half the 0.2 mm track and 0.3 mm of clearance; the net's own clearance is for
        # copper.
        for ends, clear in (
            (((5, 9.59), (15, 9.59)), True),
            (((11, 9.61), (15, 9.61)), False),
            (((5, 15), (15, 5)), False),
            (((9, 11), (11, 9)), False),
            (((15, 2.55), (15, 1)), True),
            (((15, 2.65), (15, 1)), False),
            (((14, 5), (16, 5)), True),
            (((12, 5), (16, 5)), False),
        ):
            for layer in ("F.Cu", "B.Cu"):
                with self.subTest(ends=ends, layer=layer):
                    first, last = (Point.from_mm(end) for end in ends)
                    self.assertEqual(model.edge_clear(first, last, layer), clear)

    def test_hole_clearance_comes_from_the_project(self):
        import pcbnew

        with tempfile.TemporaryDirectory(prefix="autopcb-hole-rule-") as directory:
            source = fixtures.RouteOptimizerTests.make_board(Path(directory))
            board = pcbnew.LoadBoard(str(source))
            pad = next(iter(board.GetPads()))
            pad.SetAttribute(pcbnew.PAD_ATTRIB_NPTH)
            pad.SetSize(pcbnew.VECTOR2I(mm(0.4), mm(0.4)))
            pad.SetDrillSize(pad.GetSize())
            pcbnew.SaveBoard(str(source), board)
            found = []
            for clearance in (0.1, 0.4):
                self.save_rules(
                    source, min_hole_clearance=clearance, min_copper_edge_clearance=0
                )
                obstacles = read_native_obstacles(source, "SIGNAL").obstacles
                found.append(max(item.min_track_clearance for item in obstacles))
        self.assertEqual(found, [mm(0.1), mm(0.4)])

    def test_text_and_drawings_on_copper_layers_are_obstacles(self):
        import pcbnew

        def at(x, y):
            """A KiCad position from millimetres."""
            return pcbnew.VECTOR2I(mm(x), mm(y))

        def drawing(kind, *points, layer=pcbnew.F_Cu, filled=False):
            """A drawing with a 0.2 mm stroke."""
            shape = pcbnew.PCB_SHAPE(board)
            shape.SetShape(kind)
            shape.SetLayer(layer)
            shape.SetWidth(mm(0.2))
            shape.SetFilled(filled)
            if kind == pcbnew.SHAPE_T_ARC:
                shape.SetArcGeometry(*points)
            elif kind == pcbnew.SHAPE_T_POLY:
                shape.SetPolyPoints(points)
            else:
                shape.SetStart(points[0])
                shape.SetEnd(points[1])
            return shape

        with tempfile.TemporaryDirectory(prefix="autopcb-drawings-") as directory:
            source = fixtures.RouteOptimizerTests.make_board(Path(directory))
            board = pcbnew.LoadBoard(str(source))
            text = pcbnew.PCB_TEXT(board)
            text.SetText("COPPER")
            text.SetLayer(pcbnew.B_Cu)
            text.SetPosition(at(5, 6))
            part = board.FindFootprintByReference("J1")
            part.Reference().SetLayer(pcbnew.F_Cu)
            part.Reference().SetPosition(at(2, 6.8))
            part.Add(drawing(pcbnew.SHAPE_T_SEGMENT, at(1, 3.5), at(3, 3.5)))
            for item in (
                text,
                drawing(pcbnew.SHAPE_T_RECT, at(0.6, 0.6), at(9.4, 7.4)),
                drawing(pcbnew.SHAPE_T_CIRCLE, at(8, 2), at(8.6, 2), filled=True),
                drawing(pcbnew.SHAPE_T_ARC, at(4, 2), at(5, 1), at(6, 2)),
                drawing(pcbnew.SHAPE_T_POLY, at(4, 3), at(6, 3), at(5, 4)),
                drawing(
                    pcbnew.SHAPE_T_POLY,
                    at(6.5, 5.8),
                    at(9, 5.8),
                    at(6.5, 7.1),
                    filled=True,
                ),
                drawing(
                    pcbnew.SHAPE_T_SEGMENT, at(4, 5), at(6, 5), layer=pcbnew.F_SilkS
                ),
            ):
                board.Add(item)
            pcbnew.SaveBoard(str(source), board)
            drawings = [
                item
                for item in read_native_obstacles(source, "SIGNAL").obstacles
                if item.net == "" and item.kind == "shape"
            ]

        def covered(x, y, layer="F.Cu"):
            """Whether a drawing's obstacle covers a place given in mm."""
            at = Point(mm(x), mm(y))
            return any(
                layer in item.layers and GridRouter._intersects_box(at, at, item, 0)
                for item in drawings
            )

        for x, y in (
            *((0.6, 4), (9.4, 4), (5, 0.6), (5, 7.4)),  # the frame
            *((2, 3.5), (2, 6.8)),  # a line and the reference of a part
            *((8, 2), (8.4, 2.4)),  # the filled circle
            *((4.3, 1.29), (5, 1), (5.7, 1.29)),  # the arc
            *((5, 3), (4.5, 3.5), (5.5, 3.5)),  # the polygon
            *((7, 6.2), (8, 6)),  # the filled polygon
        ):
            self.assertTrue(covered(x, y), (x, y))
        self.assertTrue(covered(5, 6, "B.Cu"))
        for x, y in ((5, 5), (7, 4), (5, 2), (3, 5), (8.8, 6.9)):
            self.assertFalse(covered(x, y), (x, y))
        self.assertFalse(covered(5, 6))

    def test_stackup_reader_rejects_ambiguous_or_malformed_input(self):
        from pcb.route_native import _configured_copper_thicknesses

        valid = b'(kicad_pcb (setup (stackup (layer "F.Cu" (type "copper") (thickness 0.035)))))'
        self.assertEqual(_configured_copper_thicknesses(valid), (("F.Cu", 35000),))
        bad = (
            b"(kicad_pcb (setup) (setup))",
            b"(kicad_pcb (setup (stackup) (stackup)))",
            b'(kicad_pcb (setup (stackup (layer "F.Cu" (thickness 0.035)) (layer "F.Cu" (thickness 0.035)))))',
            b'(kicad_pcb (setup (stackup (layer "F.Cu"))))',
            b'(kicad_pcb (setup (stackup (layer "F.Cu" (thickness 0)))))',
            b'(kicad_pcb (setup) (broken "unterminated))',
        )
        for source in bad:
            with self.subTest(source=source), self.assertRaises(ValueError):
                _configured_copper_thicknesses(source)

    def test_saved_stackup_cannot_be_thinner_than_assessed_copper(self):
        with tempfile.TemporaryDirectory(prefix="autopcb-stackup-check-") as directory:
            project = Path(directory)
            source = fixtures.RouteOptimizerTests.make_board(project)
            data = self.config()
            data["board_snapshot"] = "pcb"
            result = plan(data, project)
            self.assertEqual(result["electrical"]["status"], "within_supplied_limits")
            data["electrical"]["tracks"]["F.Cu"]["copper_thickness_mm"] = 0.070
            with self.assertRaisesRegex(ValueError, "more copper"):
                plan(data, project)
            text = source.read_text(encoding="utf-8")
            text = text.replace('(layer "F.Cu" (type "copper") (thickness 0.035))', "")
            source.write_text(text, encoding="utf-8")
            data["electrical"]["tracks"]["F.Cu"]["copper_thickness_mm"] = 0.035
            with self.assertRaisesRegex(ValueError, "no configured copper thickness"):
                plan(data, project)

    def test_cli_refuses_saving_without_electrical_limits(self):
        with tempfile.TemporaryDirectory(
            prefix="autopcb-route-constraints-"
        ) as directory:
            project = Path(directory)
            fixtures.RouteOptimizerTests.make_board(project)
            data = fixtures.RouteOptimizerTests.config()
            data["board_snapshot"] = "pcb"
            config = project / "route.json"
            config.write_text(json.dumps(data), encoding="utf-8")
            stderr = io.StringIO()
            with (
                contextlib.redirect_stderr(stderr),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                status = main(
                    [
                        "--project",
                        str(project),
                        "--config",
                        str(config),
                        "--validate",
                        "--save-campaign",
                        "Must not save",
                    ]
                )
            self.assertEqual(status, 2)
            self.assertIn("electrical limits", stderr.getvalue())
            self.assertFalse((project / "config" / "campaigns").exists())


if __name__ == "__main__":
    unittest.main()
