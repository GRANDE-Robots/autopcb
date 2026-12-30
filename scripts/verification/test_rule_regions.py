"""test_rule_regions.py: tests that new copper keeps what custom rules ask for near parts and
in areas.

KiCad itself is the judge: a connection is searched on a small board beside a rules file, and
KiCad's design rule check then says whether the board is without errors.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pcbnew

from core.toolchain import kicad_cli
from pcb.net_routing.backend import NativeBackend, Settings
from pcb.net_routing.rule_regions import RegionIndex
from pcb.net_routing.rules import RoutingRules
from pcb.route_native import read_native_obstacles
from pcb.grid.copper import Segment
from pcb.grid.obstacle import Obstacle
from pcb.grid.points import Point
from pcb.grid.router import GridRouter
from pcb.grid.units import mm
from pcb.route_validation import _drc


class RegionBoard:
    """A two-layer board to draw parts, copper and areas on, all given in mm.

    Attributes:
        VIA: diameter and drill of a new via in nm.
    """

    VIA = mm(0.6), mm(0.3)

    def __init__(self, folder: Path):
        """Begin an empty board that is saved as ``sample.kicad_pcb`` in a folder."""
        self.path = folder / "sample.kicad_pcb"
        self.board = pcbnew.BOARD()
        self.nets = {}

    @staticmethod
    def at(x: float, y: float):
        """A position in KiCad's units."""
        return pcbnew.VECTOR2I(mm(x), mm(y))

    def net(self, name: str):
        """The net with this name."""
        if name not in self.nets:
            self.nets[name] = pcbnew.NETINFO_ITEM(self.board, name)
            self.board.Add(self.nets[name])
        return self.nets[name]

    def part(self, reference, x, y, net, *, pad=1, yard=1.2, side=pcbnew.F_Cu):
        """Place a part with one square pad and a square courtyard."""
        part = pcbnew.FOOTPRINT(self.board)
        part.SetReference(reference)
        edge = pcbnew.PCB_SHAPE(part, pcbnew.SHAPE_T_RECT)
        edge.SetStart(self.at(-yard / 2, -yard / 2))
        edge.SetEnd(self.at(yard / 2, yard / 2))
        edge.SetLayer(pcbnew.F_CrtYd)
        part.Add(edge)
        land = pcbnew.PAD(part)
        land.SetNumber("1")
        land.SetAttribute(pcbnew.PAD_ATTRIB_SMD)
        land.SetLayerSet(pcbnew.PAD.SMDMask())
        land.SetShape(pcbnew.PAD_SHAPE_RECT)
        land.SetSize(self.at(pad, pad))
        land.SetNet(self.net(net))
        part.Add(land)
        self.board.Add(part)
        part.SetPosition(self.at(x, y))
        if side == pcbnew.B_Cu:
            part.Flip(part.GetPosition(), pcbnew.FLIP_DIRECTION_LEFT_RIGHT)

    def track(self, net, start, end, *, width=0.2, layer=pcbnew.F_Cu):
        """Draw a track."""
        track = pcbnew.PCB_TRACK(self.board)
        track.SetStart(self.at(*start))
        track.SetEnd(self.at(*end))
        track.SetWidth(mm(width))
        track.SetLayer(layer)
        track.SetNet(self.net(net))
        self.board.Add(track)

    def via(self, net, x, y):
        """Draw a via."""
        via = pcbnew.PCB_VIA(self.board)
        via.SetPosition(self.at(x, y))
        via.SetWidth(self.VIA[0])
        via.SetDrill(self.VIA[1])
        via.SetNet(self.net(net))
        self.board.Add(via)

    def area(self, name, start, end, layers=(pcbnew.F_Cu, pcbnew.B_Cu)):
        """Draw a named rectangle that forbids nothing by itself."""
        area = pcbnew.ZONE(self.board)
        area.SetIsRuleArea(True)
        area.SetZoneName(name)
        mask = pcbnew.LSET()
        for layer in layers:
            mask.AddLayer(layer)
        area.SetLayerSet(mask)
        for kind in ("Tracks", "Vias", "Pads", "Footprints", "ZoneFills"):
            getattr(area, f"SetDoNotAllow{kind}")(False)
        outline = area.Outline()
        outline.NewOutline()
        for x, y in (start, (end[0], start[1]), end, (start[0], end[1])):
            outline.Append(mm(x), mm(y))
        self.board.Add(area)

    def save(self, rules: str, **minima) -> RoutingRules:
        """Save the board beside its custom rules, and read what they ask for.

        Inputs:
            rules: the rules, without the version.
            minima: board minima by the name that KiCad's project file has, in mm.
        """
        # Without its settings: KiCad would remember them instead of the file below.
        pcbnew.SaveBoard(str(self.path), self.board, True)
        size, drill = (value / 1e6 for value in self.VIA)
        default = {
            **{"name": "Default", "priority": 2147483647, "clearance": 0.2},
            **{"track_width": 0.2, "via_diameter": size, "via_drill": drill},
            **{"microvia_diameter": 0.3, "microvia_drill": 0.1},
            **{"diff_pair_width": 0.2, "diff_pair_gap": 0.25},
        }
        minima = {
            **{"min_track_width": 0.1, "min_clearance": 0.0},
            **{"min_hole_clearance": 0.0, "min_via_annular_width": 0.02},
            **{"min_through_hole_diameter": 0.2, "min_via_diameter": 0.2},
            **minima,
        }
        self.path.with_suffix(".kicad_pro").write_text(
            json.dumps(
                {
                    "meta": {"filename": "sample.kicad_pro", "version": 3},
                    "board": {"design_settings": {"rules": minima}},
                    "net_settings": {"meta": {"version": 5}, "classes": [default]},
                }
            )
        )
        dru = self.path.with_suffix(".kicad_dru")
        dru.write_text(f"(version 1){rules}")
        return RoutingRules.from_board(pcbnew.LoadBoard(str(self.path)), dru)

    def errors(self) -> list[str]:
        """What KiCad's check of the saved copper says."""
        output = self.path.with_suffix(".json")
        output.unlink(missing_ok=True)
        report = _drc(kicad_cli(), self.path, output)
        kinds = {"clearance", "hole_clearance", "track_width", "shorting_items"}
        return [
            issue["description"]
            for issue in report["violations"]
            if issue["type"] in kinds
        ]

    def router(self, rules: RoutingRules, net: str, **options) -> GridRouter:
        """A search for a net over the saved copper."""
        profile = rules.profile(net, mm(0.2), mm(0.2))
        return GridRouter(
            Point(0, 0),
            Point(mm(30), mm(20)),
            mm(0.1),
            ("F.Cu", "B.Cu"),
            net,
            mm(0.2),
            mm(0.2),
            *self.VIA,
            read_native_obstacles(self.path, net).obstacles,
            profile=profile,
            **options,
        )

    def connect(self, rules: RoutingRules, net: str, start, end) -> list[str]:
        """Search a connection between two sites (x, y, layer), draw it, and let KiCad
        check the board."""
        router = self.router(rules, net)
        (ax, ay, on), (bx, by, off) = start, end
        route = router.route(Point.from_mm((ax, ay)), on, Point.from_mm((bx, by)), off)
        for segment in route.segments:
            for piece, width in router.profile.pieces(segment):
                self.track(
                    net,
                    *((p.x / 1e6, p.y / 1e6) for p in (piece.start, piece.end)),
                    width=width / 1e6,
                    layer=self.board.GetLayerID(piece.layer),
                )
        for new in route.vias:
            self.via(net, new.at.x / 1e6, new.at.y / 1e6)
        pcbnew.SaveBoard(str(self.path), self.board, True)
        return self.errors()


class RegionRouteTests(unittest.TestCase):
    """Draws connections near regions and lets KiCad check them."""

    NEAR_PART = """(rule "near J1" (condition "A.intersectsCourtyard('J1')")
        (constraint clearance (min 0.5mm)))"""
    IN_AREA = """(rule "HV" (condition "A.insideArea('HV')")
        (constraint clearance (min 0.4mm)))"""

    def setUp(self):
        """Begin a board."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.sample = RegionBoard(Path(folder.name))

    def test_a_track_that_leaves_a_courtyard_keeps_its_clearance_to_the_end(self):
        board = self.sample
        board.part("J1", 5, 10, "Y", yard=4)
        board.part("R1", 25, 10, "Y")
        # Straight on, the track would pass them at 0.3 mm.
        board.part("U9", 15, 10.9, "X")
        board.part("U8", 15, 9.1, "Z")
        rules = board.save(self.NEAR_PART)
        ends = (5, 10, "F.Cu"), (25, 10, "F.Cu")
        self.assertEqual(board.connect(rules, "Y", *ends), [])

    def test_a_long_saved_track_keeps_the_clearance_of_the_part_at_its_end(self):
        board = self.sample
        board.part("J1", 5, 10, "X", yard=4)
        board.track("X", (5, 10), (28, 10))
        board.part("U1", 14, 11.2, "Y")
        board.part("U2", 24, 11.2, "Y")
        # The only short way leads between this part and the saved track.
        board.part("U3", 19, 11.45, "Z")
        rules = board.save(self.NEAR_PART)
        ends = (14, 11.2, "F.Cu"), (24, 11.2, "F.Cu")
        self.assertEqual(board.connect(rules, "Y", *ends), [])

    def test_a_wide_track_begins_where_it_no_longer_touches_an_area(self):
        for angle, end in (("straight", (25, 10)), ("diagonal", (13, 18))):
            for widest in ("", "(max 0.15mm)"):
                with (
                    self.subTest(angle, widest=widest),
                    tempfile.TemporaryDirectory() as folder,
                ):
                    board = RegionBoard(Path(folder))
                    board.part("J1", 5, 10, "Y", yard=4)
                    board.part("R1", *end, "Y")
                    board.area("BGA", (3, 8), (7, 12))
                    rules = board.save(
                        """(rule "BGA" (condition "A.insideArea('BGA')")
                        (constraint track_width (min 0.1mm) (opt 0.12mm) %s))"""
                        % widest
                    )
                    ends = (5, 10, "F.Cu"), (*end, "F.Cu")
                    self.assertEqual(board.connect(rules, "Y", *ends), [])
                    widths = {
                        t.GetWidth() for t in board.board.GetTracks() if t.IsOnLayer(0)
                    }
                    self.assertEqual(widths, {mm(0.12), mm(0.2)})

    def test_a_via_in_an_area_keeps_the_clearance_of_the_area(self):
        board = self.sample
        board.area("HV", (8, 10.2), (14, 16))
        board.part("J1", 11, 11.2, "Y")
        board.part("J2", 11, 5, "Y", side=pcbnew.B_Cu)
        board.track("X", (2, 10), (28, 10))
        # Between them is only room for a via with the clearance of the class.
        board.track("X", (8.5, 11.55), (13.5, 11.55), layer=pcbnew.B_Cu)
        rules = board.save(self.IN_AREA)
        ends = (11, 11.2, "F.Cu"), (11, 5, "B.Cu")
        self.assertEqual(board.connect(rules, "Y", *ends), [])

    def test_a_via_keeps_the_board_s_clearance_from_its_hole(self):
        """A rule can ask for less clearance than the hole of a via needs."""
        board = self.sample
        board.VIA = mm(0.36), mm(0.3)
        board.part("J1", 5, 10, "Y", pad=0.4)
        board.part("J2", 9, 10, "Y", pad=0.4, side=pcbnew.B_Cu)
        for layer in (pcbnew.F_Cu, pcbnew.B_Cu):
            board.track("X", (3, 10.42), (12, 10.42), layer=layer)
        rules = board.save(
            '(rule "all" (constraint clearance (min 0.1mm)))', min_hole_clearance=0.3
        )
        profile = rules.profile("Y", mm(0.2), mm(0.2))
        wall = Obstacle(Point(0, 0), Point(mm(1), mm(1)), ("F.Cu",), "X")
        self.assertEqual(profile.via_clearance(wall, *board.VIA), mm(0.27))
        ends = (5, 10, "F.Cu"), (9, 10, "B.Cu")
        self.assertEqual(board.connect(rules, "Y", *ends), [])

    def test_a_via_to_a_plane_keeps_the_clearance_that_a_rule_asks_for(self):
        board = self.sample
        board.track("X", (2, 8.8), (28, 8.8))
        board.part("J1", 10, 15, "Y")
        rules = board.save(
            """(rule "HV" (condition "A.NetName == 'X' && B.NetName == 'Y'")
            (constraint clearance (min 1mm)))"""
        )
        obstacles = read_native_obstacles(board.path, "Y").obstacles
        settings = Settings.__new__(Settings)
        vars(settings).update(
            profile=rules.profile("Y", mm(0.2), mm(0.2)),
            clearance=mm(0.2),
            size=mm(0.6),
            drill=mm(0.3),
            lower=Point(0, 0),
            upper=Point(mm(30), mm(20)),
        )
        for y, clear in ((9.6, False), (10.3, True)):
            with self.subTest(y=y):
                self.assertEqual(
                    NativeBackend._plane_via_clear(
                        SimpleNamespace(name="Y"),
                        Point.from_mm((10, y)),
                        settings,
                        obstacles,
                    ),
                    clear,
                )

    def test_a_rule_about_one_type_of_pad_leaves_the_others_out(self):
        """JLCPCB's published rules ask for more clearance only from drilled pads."""
        board = self.sample
        types = {
            "SMD": (pcbnew.PAD_ATTRIB_SMD, None),
            "EDGE": (pcbnew.PAD_ATTRIB_CONN, None),
            "PTH": (pcbnew.PAD_ATTRIB_PTH, pcbnew.PAD.PTHMask()),
            "NPTH": (pcbnew.PAD_ATTRIB_NPTH, pcbnew.PAD.PTHMask()),
        }
        gaps = {}
        for place, (name, (kind, layers)) in enumerate(types.items(), 1):
            x, gap = 5 * place, 0.4 + place / 10
            board.part(name, x, 10, name)
            (pad,) = board.board.FindFootprintByReference(name).Pads()
            pad.SetAttribute(kind)
            if layers is not None:
                pad.SetDrillSize(board.at(0.5, 0.5))
                pad.SetLayerSet(layers)
            # The gap from the track to the pad tells which pad an error is about.
            gaps[f"actual {gap:.4f} mm"] = name
            y = round(9.4 - gap, 6)
            board.track("X", (x - 1, y), (x + 1, y))
        for condition, drilled in (
            ("A.Pad_Type == 'Through-hole'", {"PTH"}),
            ("A.Pad_Type != 'SMD' && A.Type == 'Pad'", {"PTH", "NPTH", "EDGE"}),
            ("A.isPlated() && A.Type == 'Pad'", {"PTH"}),
        ):
            rules = board.save(
                f'(rule "pads" (condition "{condition}") (constraint clearance (min 1mm)))'
            )
            profile = rules.profile("X", mm(0.2), mm(0.2))
            asked = {
                obstacle.net or "NPTH"
                for obstacle in read_native_obstacles(board.path, "X").obstacles
                if profile.minimum_clearance_for("F.Cu", obstacle) == mm(1)
            }
            errors = board.errors()
            with self.subTest(condition):
                self.assertEqual(
                    {name for gap, name in gaps.items() if gap in "\n".join(errors)},
                    drilled,
                )
                self.assertEqual(asked, drilled)

    def test_a_board_whose_rules_name_no_region_is_not_searched_for_one(self):
        index = RegionIndex((), ())
        pad = Obstacle(Point(0, 0), Point(mm(20), mm(20)), ("F.Cu",), "A", "pad")
        line = Segment(pad.lower, Point(mm(20), 0), "F.Cu")
        with patch.object(RegionIndex, "_squares", side_effect=AssertionError):
            self.assertEqual(index.beside(pad, ("F.Cu", "B.Cu"), mm(1)), frozenset())
            self.assertEqual(index.cuts(line, mm(1)), set())

    def test_an_area_counts_for_copper_as_kicad_counts_it(self):
        """An area holds a via that it shares one layer with, and leaves out 500 nm of its
        edge."""
        board = self.sample
        board.area("top", (5, 5), (10, 10), (pcbnew.F_Cu,))
        board.via("X", 7, 7)
        near = {4.9001: False, 4.901: True}
        for x in near:
            board.track("X", (x, 6), (x, 9))
        rules = board.save(
            """(rule "holds" (condition "A.enclosedByArea('top')")
            (constraint clearance (min 1mm)))
            (rule "meets" (condition "A.Type == 'Track' && A.intersectsArea('top')")
            (constraint clearance (min 1mm)))"""
        )
        saved = pcbnew.LoadBoard(str(board.path))
        for item in saved.GetTracks():
            x = item.GetPosition().x / 1e6
            with self.subTest(item.GetClass(), x=x):
                if item.GetClass() == "PCB_VIA":
                    self.assertEqual(item.GetOwnClearance(pcbnew.B_Cu), mm(1))
                    (via,) = (
                        obstacle
                        for obstacle in read_native_obstacles(board.path, "X").obstacles
                        if obstacle.kind == "via"
                    )
                    _, possible = rules.of_obstacle(via, "B.Cu")
                    self.assertEqual({s.kind for s in possible}, {"enclosing area"})
                    continue
                self.assertEqual(item.GetOwnClearance(pcbnew.F_Cu) == mm(1), near[x])
                line = Segment(Point.from_mm((x, 6)), Point.from_mm((x, 9)), "F.Cu")
                self.assertTrue(rules.index.meeting(line, mm(0.1)))
                self.assertEqual(
                    bool(rules.index.meeting(line, mm(0.1), sure=True)), near[x]
                )


if __name__ == "__main__":
    unittest.main()
