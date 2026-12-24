"""test_class_dimensions.py: check that nets are routed with the dimensions of their KiCad
net classes.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import json
import shutil
import tempfile
import unittest
from pathlib import Path

import pcbnew

from autopcb.native_worker import BoardGeometry
from autopcb.policy import RoutingPolicy
from core.pcb_io import assigned_net_classes, net_classes
from pcb.net_routing.class_dimensions import class_dimensions
from pcb.net_routing.protection import WorkingScope
from pcb.net_routing.runner import run_project
from pcb.net_routing.controller import decode_checkpoint
from verification import test_autoroute_single as single_fixtures
from verification import test_net_routing as net_fixtures


class ClassDimensionTests(unittest.TestCase):
    """Checks the dimensions, scope and limits that net classes give to routing."""

    ASSIGNED = (("SIGNAL", "CORE_SIGNAL"), ("OTHER", "CORE_SIGNAL"))
    WIDE = {
        "track_width": 0.5,
        "clearance": 0.3,
        "via_diameter": 1.0,
        "via_drill": 0.5,
    }

    def project(self, folder, *, minima=None, assigned=ASSIGNED):
        """Create the single-net project with a wide CORE_SIGNAL class.

        Inputs:
            folder: folder that receives the project files.
            minima: board design-rule minima in mm for the project file.
            assigned: (net name, net class) pairs. A class other than CORE_SIGNAL sets
                only a clearance of 0.4 mm.
        Outputs:
            The path of the saved board.
        """
        # KiCad keeps the project settings of a path it loaded, and the fixture loads
        # its board before the project file exists.
        first = Path(folder) / "first"
        first.mkdir()
        source = single_fixtures.SingleNetSearchTests().project(first)
        shutil.copytree(first, Path(folder) / "project")
        source = Path(folder) / "project" / source.name
        path = source.with_suffix(".kicad_pro")
        project = json.loads(path.read_text("utf-8"))
        settings = project["net_settings"]
        settings["classes"][1].update(self.WIDE)
        settings["netclass_patterns"] = [
            {"pattern": net, "netclass": name} for net, name in assigned
        ]
        settings["classes"] += [
            {"name": name, "priority": 1, "clearance": 0.4}
            for name in {name for _, name in assigned} - {"CORE_SIGNAL"}
        ]
        project["board"] = {"design_settings": {"rules": minima or {}}}
        path.write_text(json.dumps(project), encoding="utf-8")
        return source

    def complete(self, policy, **options):
        """The policy completed with the dimensions of the project's net classes."""
        with tempfile.TemporaryDirectory() as folder:
            board = pcbnew.LoadBoard(str(self.project(folder, **options)))
            return class_dimensions(policy, board)

    def test_a_net_gets_the_dimensions_of_its_class(self):
        policy = self.complete({"route": {"step_mm": 0.1}})
        self.assertEqual(
            policy["route"],
            {
                "step_mm": 0.1,
                "width_mm": 0.2,
                "clearance_mm": 0.2,
                "via": {"size_mm": 0.6, "drill_mm": 0.3},
            },
        )
        wide = {
            "width_mm": 0.5,
            "clearance_mm": 0.3,
            "via": {"size_mm": 1.0, "drill_mm": 0.5},
        }
        self.assertEqual(policy["net_overrides"], {"SIGNAL": wide, "OTHER": wide})

    def test_the_policy_s_own_dimensions_are_kept(self):
        full = {"route": {"width_mm": 0.3, "clearance_mm": 0.3, "via": {}}}
        self.assertEqual(self.complete(full), full)
        policy = self.complete(
            {
                "route": {"width_mm": 0.3, "via": {}},
                "net_overrides": {"SIGNAL": {"clearance_mm": 0.22}},
            }
        )
        self.assertEqual(policy["route"]["width_mm"], 0.3)
        self.assertEqual(
            policy["net_overrides"],
            {"SIGNAL": {"clearance_mm": 0.22}, "OTHER": {"clearance_mm": 0.3}},
        )

    def test_dimensions_are_raised_to_the_board_s_limits(self):
        route = self.complete(
            {},
            minima={
                "min_track_width": 0.25,
                "min_clearance": 0.22,
                "min_through_hole_diameter": 0.4,
                "min_via_annular_width": 0.2,
                "min_via_diameter": 0.7,
            },
        )["route"]
        self.assertEqual(route["width_mm"], 0.25)
        self.assertEqual(route["clearance_mm"], 0.22)
        self.assertEqual(route["via"], {"size_mm": 0.8, "drill_mm": 0.4})

    def test_a_net_in_two_classes_gets_the_values_of_both(self):
        with tempfile.TemporaryDirectory() as folder:
            source = self.project(
                folder, assigned=[("SIGNAL", "CORE_SIGNAL"), ("SIGNAL", "QUIET")]
            )
            board = pcbnew.LoadBoard(str(source))
            name = str(board.FindNet("SIGNAL").GetNetClassName())
            self.assertEqual(name, "CORE_SIGNAL,QUIET")
            self.assertIn(name, net_classes(board))
            settings = class_dimensions({}, board)["net_overrides"]["SIGNAL"]
            self.assertEqual(settings["width_mm"], 0.5)
            both = frozenset({"CORE_SIGNAL", "QUIET"})
            self.assertEqual(assigned_net_classes(board.FindNet("SIGNAL")), both)
            self.assertNotIn("SIGNAL", WorkingScope.exclusions(board, both))
            one = frozenset({"CORE_SIGNAL"})
            self.assertIn("SIGNAL", WorkingScope.exclusions(board, one))

    def test_a_class_with_blank_values_gets_them_from_default(self):
        with tempfile.TemporaryDirectory() as folder:
            source = self.project(folder, assigned=[("OTHER", "QUIET")])
            board = pcbnew.LoadBoard(str(source))
            net = board.FindNet("OTHER")
            self.assertEqual(assigned_net_classes(net), {"QUIET"})
            self.assertNotIn(
                "OTHER", WorkingScope.exclusions(board, frozenset({"QUIET"}))
            )
            settings = class_dimensions({}, board)["net_overrides"]["OTHER"]
            self.assertEqual(settings["clearance_mm"], 0.4)
            self.assertEqual(settings["width_mm"], 0.2)

    def test_a_starter_policy_leaves_dimensions_to_the_classes(self):
        policy = RoutingPolicy.compile(("F.Cu", "B.Cu"), classes=("Default", "Power"))
        self.assertEqual(
            policy["route"].keys(), {"layers", "step_mm", "assume_zone_refill"}
        )
        self.assertEqual(policy["working_scope"]["classes"], ["Default", "Power"])

    def test_classes_with_a_differential_pair_are_left_out_of_a_starter_policy(self):
        with tempfile.TemporaryDirectory() as folder:
            source = self.project(folder, assigned=[("D*", "USB")])
            board = pcbnew.LoadBoard(str(source))
            for number, name in enumerate(("D+", "D-"), 5):
                board.Add(pcbnew.NETINFO_ITEM(board, name))
                net_fixtures.NativeNetRoutingTests.add_pad(
                    board, f"J{number}", (3 * number, 6), net_name=name
                )
            pcbnew.SaveBoard(str(source), board)
            self.assertEqual(
                BoardGeometry(source).as_dict()["net_classes"],
                ["CORE_SIGNAL", "Default"],
            )

    def test_tracks_get_the_width_of_the_class(self):
        with tempfile.TemporaryDirectory() as folder:
            source = self.project(folder)
            path = source.parent / "config" / "autopcb.json"
            policy = json.loads(path.read_text("utf-8"))
            for name in ("width_mm", "clearance_mm", "via"):
                policy["route"].pop(name, None)
            path.write_text(json.dumps(policy), encoding="utf-8")
            result = run_project(source.parent, max_rounds=1, workers=2)
            self.assertEqual(result["status"], "preview_zero_opens")
            record = source.parent / "results/autoroute" / f"{result['run_id']}.json"
            state = json.loads(record.read_text("utf-8"))
            saved = state["checkpoint"]
            source.write_bytes(
                decode_checkpoint(
                    saved, saved["inputs"], saved["tools"], saved["policy"]
                )
            )
            tracks = pcbnew.LoadBoard(str(source)).GetTracks()
            self.assertEqual(
                {
                    item.GetWidth()
                    for item in tracks
                    if item.Type() == pcbnew.PCB_TRACE_T
                },
                {500000},
            )
