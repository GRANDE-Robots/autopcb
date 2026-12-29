"""test_zone_stitch.py: check the geometry and clearance of automatic zone access.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pcbnew

from pcb.net_routing import zone_stitch
from pcb.net_routing.zone_stitch import (
    StitchDimensions,
    StitchGeometry,
    StitchAllowance,
    StitchAllowances,
)


class ZoneStitchGeometryTests(unittest.TestCase):
    """Checks zone stitch geometry and clearance."""

    def test_native_shapes_accept_exact_clearance_without_changing_the_rules(self):
        from pcb.board_copper import Trace, Via
        from pcb.copper_clearance import (
            native_clearance_checker,
            native_shortcut_obstacles,
            shortcut_clearance_checker,
        )
        from pcb.route_optimizer import mm

        board = pcbnew.BOARD()
        board.SetCopperLayerCount(6)
        for name in ("GND", "OTHER"):
            board.Add(pcbnew.NETINFO_ITEM(board, name))
        fp = pcbnew.FOOTPRINT(board)
        fp.SetReference("U1")
        pad = pcbnew.PAD(fp)
        pad.SetNumber("1")
        pad.SetShape(pcbnew.PAD_SHAPE_RECT)
        pad.SetSize(pcbnew.VECTOR2I(mm(0.4), mm(4)))
        pad.SetPosition(pcbnew.VECTOR2I(mm(10.65), mm(10)))
        pad.SetAttribute(pcbnew.PAD_ATTRIB_SMD)
        pad.SetLayerSet(pcbnew.LSET.FrontMask())
        pad.SetNetCode(board.FindNet("OTHER").GetNetCode())
        fp.Add(pad)
        board.Add(fp)
        profile = SimpleNamespace(
            maximum_clearance=mm(0.2), clearance_at=lambda *args, **kw: mm(0.2)
        )
        trace = Trace("GND", "F.Cu", mm(0.5), (mm(10), mm(10)), (mm(10), mm(11)))
        via = Via("GND", (mm(10), mm(10)), mm(0.5), mm(0.3))
        # The gap is exactly the required 0.2 mm.
        self.assertTrue(
            shortcut_clearance_checker(
                native_shortcut_obstacles(board), profile_for=lambda _: profile
            )((trace,))
        )
        check = native_clearance_checker(
            board, clearance=mm(0.2), profile_for=lambda _: profile
        )
        self.assertTrue(check((trace,)))
        self.assertTrue(check((via,)))
        inner = Trace("GND", "In3.Cu", mm(0.5), trace.start, trace.end)
        self.assertTrue(check((inner,)))
        pad.SetPosition(pcbnew.VECTOR2I(mm(10.64), mm(10)))
        changed = native_clearance_checker(
            board, clearance=mm(0.2), profile_for=lambda _: profile
        )
        self.assertFalse(changed((trace,)))
        self.assertFalse(changed((via,)))
        self.assertTrue(changed((inner,)))
        self.assertEqual(len(list(board.GetTracks())), 0)

    def test_native_join_retains_connectivity_gain_and_removes_useless_copper(self):
        from pcb.route_optimizer import mm

        board = pcbnew.BOARD()
        board.SetCopperLayerCount(6)
        net = pcbnew.NETINFO_ITEM(board, "GND")
        board.Add(net)
        for reference, x in (("A", 2), ("B", 5)):
            footprint = pcbnew.FOOTPRINT(board)
            footprint.SetReference(reference)
            pad = pcbnew.PAD(footprint)
            pad.SetNumber("1")
            pad.SetAttribute(pcbnew.PAD_ATTRIB_SMD)
            pad.SetLayerSet(pcbnew.LSET.FrontMask())
            pad.SetSize(pcbnew.VECTOR2I(mm(0.6), mm(0.6)))
            pad.SetPosition(pcbnew.VECTOR2I(mm(x), mm(2)))
            pad.SetNetCode(net.GetNetCode())
            footprint.Add(pad)
            board.Add(footprint)
        useless = zone_stitch.StitchBoard.new_via(
            board,
            net,
            (mm(10), mm(10)),
            StitchDimensions(200000, 200000, 600000, 300000, 250000),
        )
        self.assertFalse(zone_stitch.StitchBoard.join_if_improved(board, [useless]))
        self.assertEqual(len(list(board.GetTracks())), 0)
        trace = zone_stitch.Trace(
            "GND", "F.Cu", mm(0.2), (mm(2), mm(2)), (mm(5), mm(2))
        )
        self.assertTrue(
            zone_stitch.StitchBoard.join_if_improved(
                board, zone_stitch.StitchBoard.native_tracks(board, net, (trace,))
            )
        )
        self.assertEqual(board.GetConnectivity().GetUnconnectedCount(False), 0)

    def test_zone_to_zone_drc_also_searches_the_small_pad_islands(self):
        board, pad, rules = mock.MagicMock(), mock.MagicMock(), mock.MagicMock()
        pad.m_Uuid.AsString.return_value = "pad-a"
        pad.GetNetname.return_value = "GND"
        pad.GetAttribute.return_value = pcbnew.PAD_ATTRIB_SMD
        board.GetPads.return_value = [pad]
        board.GetNetsByName.return_value = {"GND": 1}
        board.Zones.return_value = []
        inventory = SimpleNamespace(
            nets=(
                SimpleNamespace(
                    name="GND",
                    zone_ids=("zone",),
                    copper_islands=(("main-pad", "main-track"), ("pad-a",)),
                ),
            )
        )
        allowance = StitchAllowance(2400000, frozenset({"pad-a"}))
        with (
            mock.patch.object(
                zone_stitch.StitchBoard,
                "dimensions",
                return_value=StitchDimensions(500000, 200000, 800000, 400000, 250000),
            ),
            mock.patch.object(zone_stitch, "inventory_board", return_value=inventory),
            mock.patch.object(
                zone_stitch, "project_high_speed_nets", return_value={"USB_DP"}
            ),
            mock.patch.object(
                zone_stitch,
                "reference_corridors",
                return_value=SimpleNamespace(unsupported_items=()),
            ),
            mock.patch.object(
                zone_stitch, "native_shortcut_obstacles", return_value=()
            ),
        ):
            result = zone_stitch.ZoneStitchSearch.propose(
                board,
                {"unconnected_items": [{"items": [{"uuid": "zone"}]}]},
                Path("board.kicad_pro"),
                rules,
                eligible={"pad-a": allowance},
            )
        self.assertEqual(result["open_pads"], 1)

    def test_island_proof_must_cover_all_current_contributors(self):
        allowed = StitchAllowance(2_000_000, frozenset({"pad-a", "pad-b", "track"}))
        self.assertTrue(
            StitchAllowances.island_matches(allowed, ("track", "pad-a", "pad-b"))
        )
        self.assertFalse(StitchAllowances.island_matches(allowed, ("pad-a", "track")))
        self.assertFalse(
            StitchAllowances.island_matches(allowed, ("pad-a", "pad-b", "track", "via"))
        )
        self.assertFalse(
            StitchAllowances.island_matches(2_000_000, ("pad-a", "pad-b", "track"))
        )

    def test_proposal_rejects_a_pad_whose_island_has_an_extra_connection(self):
        board, pad, rules = mock.MagicMock(), mock.MagicMock(), mock.MagicMock()
        pad.m_Uuid.AsString.return_value = "pad-a"
        pad.GetNetname.return_value = "GND"
        pad.GetAttribute.return_value = pcbnew.PAD_ATTRIB_SMD
        board.GetPads.return_value = [pad]
        board.GetNetsByName.return_value = {"GND": 1}
        board.Zones.return_value = []
        inventory = SimpleNamespace(
            nets=(SimpleNamespace(name="GND", copper_islands=(("pad-a", "pad-b"),)),)
        )
        report = {"unconnected_items": [{"items": [{"uuid": "pad-a"}]}]}
        dimensions = StitchDimensions(500_000, 200_000, 800_000, 400_000, 250_000)
        with (
            mock.patch.object(
                zone_stitch.StitchBoard, "dimensions", return_value=dimensions
            ),
            mock.patch.object(zone_stitch, "inventory_board", return_value=inventory),
            mock.patch.object(
                zone_stitch, "project_high_speed_nets", return_value={"USB_DP"}
            ),
            mock.patch.object(
                zone_stitch,
                "reference_corridors",
                return_value=SimpleNamespace(obstacles=(), unsupported_items=()),
            ),
            mock.patch.object(
                zone_stitch, "native_shortcut_obstacles", return_value=()
            ),
        ):
            result = zone_stitch.ZoneStitchSearch.propose(
                board,
                report,
                Path("board.kicad_pro"),
                rules,
                eligible={"pad-a": StitchAllowance(2_000_000, frozenset({"pad-a"}))},
            )
        self.assertEqual(result["proposed_stitches"], 0)
        self.assertEqual(result["unassessed_pads"], 1)
        board.Add.assert_not_called()

    def test_qualified_pad_is_found_when_drc_names_its_track_instead(self):
        board, pad, rules = mock.MagicMock(), mock.MagicMock(), mock.MagicMock()
        pad.m_Uuid.AsString.return_value = "pad-a"
        pad.GetNetname.return_value = "GND"
        pad.GetAttribute.return_value = pcbnew.PAD_ATTRIB_SMD
        board.GetPads.return_value = [pad]
        board.GetNetsByName.return_value = {"GND": 1}
        board.Zones.return_value = []
        inventory = SimpleNamespace(
            nets=(SimpleNamespace(name="GND", copper_islands=(("pad-a", "track-a"),)),)
        )
        report = {"unconnected_items": [{"items": [{"uuid": "track-a"}]}]}
        dimensions = StitchDimensions(500_000, 200_000, 800_000, 400_000, 250_000)
        allowance = StitchAllowance(2_000_000, frozenset({"pad-a", "track-a"}))
        with (
            mock.patch.object(
                zone_stitch.StitchBoard, "dimensions", return_value=dimensions
            ),
            mock.patch.object(zone_stitch, "inventory_board", return_value=inventory),
            mock.patch.object(
                zone_stitch, "project_high_speed_nets", return_value={"USB_DP"}
            ),
            mock.patch.object(
                zone_stitch,
                "reference_corridors",
                return_value=SimpleNamespace(obstacles=(), unsupported_items=()),
            ),
            mock.patch.object(
                zone_stitch, "native_shortcut_obstacles", return_value=()
            ),
        ):
            result = zone_stitch.ZoneStitchSearch.propose(
                board,
                report,
                Path("board.kicad_pro"),
                rules,
                eligible={"pad-a": allowance},
            )
            unqualified = zone_stitch.ZoneStitchSearch.propose(
                board, report, Path("board.kicad_pro"), rules, eligible={}
            )
        self.assertEqual(result["open_pads"], 1)
        self.assertEqual(result["unassessed_pads"], 0)
        self.assertEqual(unqualified["open_pads"], 0)
        board.Add.assert_not_called()

    def test_candidate_sites_are_octilinear_and_outside_the_pad(self):
        sites = StitchGeometry.candidate_sites(
            (1_000_000, 2_000_000), (500_000, 1_500_000, 1_500_000, 2_500_000), 800_000
        )
        self.assertEqual(len(sites), 8)
        for x, y in sites:
            dx, dy = x - 1_000_000, y - 2_000_000
            self.assertTrue(dx == 0 or dy == 0 or abs(dx) == abs(dy))
            self.assertTrue(abs(dx) >= 1_000_000 or abs(dy) >= 1_000_000)

    def test_planned_vias_obey_both_copper_and_drill_spacing(self):
        dimensions = StitchDimensions(500_000, 200_000, 800_000, 400_000, 250_000)
        self.assertFalse(
            StitchGeometry.via_clear_of_planned((900_000, 0), [(0, 0)], dimensions)
        )
        self.assertTrue(
            StitchGeometry.via_clear_of_planned((1_000_000, 0), [(0, 0)], dimensions)
        )
        drill_limited = StitchDimensions(100_000, 0, 400_000, 300_000, 700_000)
        self.assertFalse(
            StitchGeometry.via_clear_of_planned((900_000, 0), [(0, 0)], drill_limited)
        )

    def test_extended_paths_have_only_valid_chamfers_and_reach_beyond_the_pad(self):
        paths = StitchGeometry.candidate_paths(
            (0, 0),
            (-100_000, -100_000, 100_000, 100_000),
            400_000,
            step=200_000,
            max_distance=1_000_000,
        )
        self.assertTrue(any(len(path) == 3 for path in paths))
        self.assertTrue(
            any(max(abs(v) for v in path[-1]) == 1_000_000 for path in paths)
        )
        for path in paths:
            vectors = [(b[0] - a[0], b[1] - a[1]) for a, b in zip(path, path[1:])]
            for dx, dy in vectors:
                self.assertTrue(
                    (dx or dy) and (dx == 0 or dy == 0 or abs(dx) == abs(dy))
                )
            if len(vectors) == 2:
                first, second = vectors
                dot = first[0] * second[0] + first[1] * second[1]
                cross = first[0] * second[1] - first[1] * second[0]
                self.assertGreater(dot, 0)
                self.assertEqual(abs(cross), dot)

    def test_missing_or_inconsistent_rules_fail_closed(self):
        for values in (
            (0, 200_000, 800_000, 400_000, 250_000),
            (500_000, -1, 800_000, 400_000, 250_000),
            (500_000, 200_000, 400_000, 400_000, 250_000),
        ):
            with self.subTest(values=values), self.assertRaises(ValueError):
                StitchDimensions(*values)

    def test_ground_first_reconnects_a_native_island_without_moving_footprints(self):
        from core.kicad_sexpr import parse
        from pcb.route_validation import _canonical
        from pcb.route_optimizer import mm

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "v4.1.kicad_pcb"
            board = pcbnew.BOARD()
            board.SetCopperLayerCount(6)
            for name in ("GND", "USB_DP"):
                board.Add(pcbnew.NETINFO_ITEM(board, name))
            for ref, x, y, net, through in (
                ("J1", 5, 5, "GND", False),
                ("J2", 10, 5, "GND", True),
                ("J3", 15, 15, "USB_DP", False),
            ):
                fp = pcbnew.FOOTPRINT(board)
                fp.SetReference(ref)
                pad = pcbnew.PAD(fp)
                pad.SetNumber("1")
                pad.SetPosition(pcbnew.VECTOR2I(mm(x), mm(y)))
                pad.SetShape(pcbnew.PAD_SHAPE_CIRCLE)
                pad.SetSize(
                    pcbnew.VECTOR2I(
                        mm(1.5 if through else 1), mm(1.5 if through else 1)
                    )
                )
                pad.SetAttribute(
                    pcbnew.PAD_ATTRIB_PTH if through else pcbnew.PAD_ATTRIB_SMD
                )
                pad.SetLayerSet(
                    pcbnew.LSET.AllCuMask() if through else pcbnew.LSET.FrontMask()
                )
                if through:
                    pad.SetDrillSize(pcbnew.VECTOR2I(mm(0.8), mm(0.8)))
                pad.SetNetCode(board.FindNet(net).GetNetCode())
                fp.Add(pad)
                board.Add(fp)
            corners = ((0, 0), (20, 0), (20, 20), (0, 20))
            for first, last in zip(corners, (*corners[1:], corners[0])):
                edge = pcbnew.PCB_SHAPE(board)
                edge.SetShape(pcbnew.SHAPE_T_SEGMENT)
                edge.SetLayer(pcbnew.Edge_Cuts)
                edge.SetStart(pcbnew.VECTOR2I(mm(first[0]), mm(first[1])))
                edge.SetEnd(pcbnew.VECTOR2I(mm(last[0]), mm(last[1])))
                board.Add(edge)
            zone = pcbnew.ZONE(board)
            zone.SetLayer(pcbnew.In1_Cu)
            zone.SetNetCode(board.FindNet("GND").GetNetCode())
            zone.Outline().NewOutline()
            for x, y in corners:
                zone.Outline().Append(mm(x), mm(y))
            board.Add(zone)
            pcbnew.SaveBoard(str(path), board)
            path.with_suffix(".kicad_pro").write_text(
                json.dumps(
                    {
                        "net_settings": {
                            "netclass_patterns": [
                                {"netclass": "USB_DATA", "pattern": "USB_DP"}
                            ]
                        }
                    }
                )
            )
            footprints = tuple(
                _canonical(fp) for fp in parse(path.read_text()).children("footprint")
            )
            policy = {
                "working_scope": {
                    "kind": "connectivity",
                    "classes": ["Default"],
                    "manufacturing_approved": False,
                }
            }
            result = zone_stitch.prepare_ground_access(root, policy)
            self.assertGreater(result["before"], result["after"])
            self.assertGreater(result["proposed_stitches"], 0)
            self.assertFalse(result["electrically_verified"])
            self.assertEqual(
                footprints,
                tuple(
                    _canonical(fp)
                    for fp in parse(path.read_text()).children("footprint")
                ),
            )
            with self.assertRaisesRegex(ValueError, "explicit working"):
                zone_stitch.prepare_ground_access(root, {})


if __name__ == "__main__":
    unittest.main()
