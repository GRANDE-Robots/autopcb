"""test_pad_obstacles.py: tests that a search passes pads and holes as near as KiCad allows.

KiCad itself is the judge: tracks are drawn a little nearer and a little farther than the
least distance, and KiCad's design rule check must agree with the search on each of them.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import pcbnew

from core.toolchain import kicad_cli
from pcb.route_native import read_native_obstacles
from pcb.grid.points import Point
from pcb.grid.units import mm
from pcb.route_validation import _drc
from verification.test_rule_regions import RegionBoard


class PadBoard(RegionBoard):
    """A board with single pads of any kind, which tracks of the net Y pass."""

    def pad(
        self, x, y, size, *, drill=(0, 0), copper=True, turned=0, own=None, shape=None
    ):
        """Place a pad of the net X, given in mm and degrees.

        Inputs:
            x, y: its position.
            size: width and height.
            drill: width and height of its hole; 0 for none.
            copper: whether its hole is plated.
            turned: angle by which it is turned.
            own: clearance that the part sets for itself, or None.
            shape: KiCad's shape; an oval when None.
        """
        part = pcbnew.FOOTPRINT(self.board)
        part.SetReference(f"P{len(self.board.GetFootprints())}")
        pad = pcbnew.PAD(part)
        pad.SetNumber("1" if copper else "")
        if not any(drill):
            pad.SetAttribute(pcbnew.PAD_ATTRIB_SMD)
            pad.SetLayerSet(pcbnew.PAD.SMDMask())
        elif copper:
            pad.SetAttribute(pcbnew.PAD_ATTRIB_PTH)
            pad.SetLayerSet(pcbnew.PAD.PTHMask())
        else:
            pad.SetAttribute(pcbnew.PAD_ATTRIB_NPTH)
            pad.SetLayerSet(pcbnew.PAD.UnplatedHoleMask())
        if shape is None:
            round_ = size[0] == size[1]
            shape = pcbnew.PAD_SHAPE_CIRCLE if round_ else pcbnew.PAD_SHAPE_OVAL
        pad.SetShape(shape)
        pad.SetSize(self.at(*size))
        pad.SetDrillSize(self.at(*drill))
        if drill[0] != drill[1]:
            pad.SetDrillShape(pcbnew.PAD_DRILL_SHAPE_OBLONG)
        if copper:
            pad.SetNet(self.net("X"))
        part.Add(pad)
        if own is not None:
            part.SetLocalClearance(mm(own))
        self.board.Add(part)
        part.SetPosition(self.at(x, y))
        part.SetOrientationDegrees(turned)

    def beside(self, x, y, least) -> list[tuple[bool, tuple]]:
        """Draw a track a little too near on one side of a pad, and one far enough on the
        other.

        Inputs:
            x, y: the centre of the pad in mm.
            least: least distance from there to the edge of a track in mm.
        Outputs:
            Whether each track is far enough, with its identifier and its ends.
        """
        drawn = []
        for side, more in ((-1, 0.004), (1, -0.004)):
            at = round(y + side * (least + 0.1 + more), 6)
            self.track("Y", (x - 2, at), (x + 2, at))
            track, *_ = self.board.GetTracks()
            line = Point.from_mm((x - 2, at)), Point.from_mm((x + 2, at))
            drawn.append((more > 0, (track.m_Uuid.AsString(), line)))
        return drawn

    def refused(self) -> set[str]:
        """The identifiers of the tracks that KiCad finds too near to something."""
        output = self.path.with_suffix(".json")
        output.unlink(missing_ok=True)
        report = _drc(kicad_cli(), self.path, output)
        kinds = {"clearance", "hole_clearance", "copper_edge_clearance"}
        return {
            item["uuid"]
            for issue in report["violations"]
            if issue["type"] in kinds
            for item in issue["items"]
        }


class PadObstacleTests(unittest.TestCase):
    """Compares the search with KiCad's check beside pads, slots and holes."""

    # Board minima in mm.
    MINIMA = {
        **{"min_clearance": 0.12, "min_hole_clearance": 0.25},
        **{"min_copper_edge_clearance": 0.5, "min_hole_to_hole": 0.25},
    }

    def setUp(self):
        """Begin a board."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.sample = PadBoard(Path(folder.name))

    def test_a_track_passes_every_kind_of_pad_as_near_as_kicad_allows(self):
        # The least distance from the pad's centre to the edge of a track, in mm.
        slot = {"size": (1.6, 0.9), "drill": (1.2, 0.5)}
        cases = {
            "slot": (slot, 0.45 + 0.2),
            "upright slot": ({**slot, "turned": 90}, 0.8 + 0.2),
            "slot with a thin rim": (
                {"size": (1.3, 0.6), "drill": (1.2, 0.5)},
                0.25 + 0.25,
            ),
            "hole": ({"size": (1, 1), "drill": (1, 1), "copper": False}, 0.5 + 0.25),
            "milled slot": (
                {"size": (2, 1), "drill": (2, 1), "copper": False},
                0.5 + 0.5,
            ),
            "less of its own": ({"size": (1.6, 0.9), "own": 0.15}, 0.45 + 0.15),
            "more of its own": ({"size": (1.6, 0.9), "own": 0.4}, 0.45 + 0.4),
            "none of its own": ({"size": (1.6, 0.9), "own": 0}, 0.45 + 0.2),
            "less than the board's minimum": (
                {"size": (1.6, 0.9), "own": 0.05},
                0.45 + 0.12,
            ),
        }
        board, tracks = self.sample, {}
        for index, (name, (pad, least)) in enumerate(cases.items()):
            x, y = 3 + index % 5 * 5, 3 + index // 5 * 5
            board.pad(x, y, **pad)
            tracks |= {(name, clear): at for clear, at in board.beside(x, y, least)}
        self.compare(board, tracks)

    def compare(self, board: PadBoard, tracks: dict, rules: str = ""):
        """Check that KiCad and the search agree on which tracks are far enough.

        Inputs:
            board: the board with its pads and tracks.
            tracks: identifier and ends of each track by a name and whether it is far
                enough.
            rules: custom rules.
        """
        router = board.router(board.save(rules, **self.MINIMA), "Y")
        refused = board.refused()
        for (name, clear), (track, line) in tracks.items():
            with self.subTest(name, clear=clear):
                self.assertEqual(track not in refused, clear, "KiCad")
                self.assertEqual(router.edge_clear(*line, "F.Cu"), clear, "search")

    def test_a_track_keeps_what_a_rule_asks_for_around_an_unplated_hole(self):
        """The second condition is that of the rules files for JLCPCB. A clearance that a
        part sets itself replaces the rule, but not the board's minimum."""
        other = "B.Type == 'track' && A.Net != B.Net"
        for name, condition, least in (
            ("every hole", "", 0.3),
            ("unplated", f'(condition "!A.isPlated() && {other}")', 0.3),
            ("plated", f'(condition "A.isPlated() && {other}")', 0.25),
        ):
            with tempfile.TemporaryDirectory() as folder:
                board, tracks = PadBoard(Path(folder)), {}
                for x, own, asked in ((5, None, least), (15, 0.15, 0.25)):
                    board.pad(x, 10, (1, 1), drill=(1, 1), copper=False, own=own)
                    tracks |= {
                        (f"{name}, own {own}", clear): at
                        for clear, at in board.beside(x, 10, 0.5 + asked)
                    }
                rule = f"(constraint hole_clearance (min 0.3mm)) {condition}"
                self.compare(board, tracks, f'(rule "{name}" {rule})')

    def test_a_connection_passes_an_unplated_hole_as_a_rule_asks(self):
        board = self.sample
        board.pad(10, 10, (1.1, 1.1), drill=(1.1, 1.1), copper=False)
        board.part("J1", 5, 10, "Y")
        board.part("J2", 15, 10, "Y")
        rule = '(rule "holes" (constraint hole_clearance (min 0.254mm)))'
        rules = board.save(rule, **self.MINIMA)
        ends = (5, 10, "F.Cu"), (15, 10, "F.Cu")
        self.assertEqual(board.connect(rules, "Y", *ends), [])

    def test_a_narrow_pad_beside_a_turned_slot_has_a_way_out(self):
        """The slot is not as wide as it is long."""
        board = self.sample
        slot = {"size": (4, 1.5), "drill": (3.5, 1)}
        board.pad(10, 10, **slot, turned=30)
        board.part("J1", 10, 11.6, "Y", pad=0.4)
        board.part("J2", 20, 11.6, "Y", pad=0.4)
        rules = board.save("", **self.MINIMA)
        ends = (10, 11.6, "F.Cu"), (20, 11.6, "F.Cu")
        self.assertEqual(board.connect(rules, "Y", *ends), [])

    def test_a_track_leaves_a_row_that_has_exactly_the_clearance_for_it(self):
        """Pads 0.2 mm wide at 0.4 mm pitch, with 0.2 mm for tracks and gaps."""
        for shape in ("RECT", "ROUNDRECT", "OVAL"):
            for shift in (0, 0.03):
                with (
                    self.subTest(shape, shift=shift),
                    tempfile.TemporaryDirectory() as folder,
                ):
                    board, middle = PadBoard(Path(folder)), 10 + shift
                    native = getattr(pcbnew, f"PAD_SHAPE_{shape}")
                    for index in (-2, -1, 1, 2):
                        x = round(middle + 0.4 * index, 6)
                        board.pad(x, 10, (0.2, 0.8), shape=native)
                    board.part("J1", middle, 10, "Y", pad=0.2)
                    board.part("J2", 20, 5, "Y")
                    rules = board.save("", **self.MINIMA)
                    ends = (middle, 10, "F.Cu"), (20, 5, "F.Cu")
                    self.assertEqual(board.connect(rules, "Y", *ends), [])

    def test_a_fine_pitch_part_with_less_clearance_of_its_own_is_connected(self):
        board = self.sample
        for index in range(-3, 4):
            net = {"size": (0.23, 1), "own": 0.18}
            if index:
                board.pad(10 + 0.4 * index, 10, **net)
        board.part("J1", 10, 10, "Y", pad=0.2)
        board.part("J2", 20, 5, "Y")
        rules = board.save("", **self.MINIMA)
        ends = (10, 10, "F.Cu"), (20, 5, "F.Cu")
        self.assertEqual(board.connect(rules, "Y", *ends), [])

    def test_a_caller_s_least_clearance_holds_beside_a_part_that_asks_for_less(self):
        board = self.sample
        board.pad(10, 10, (1.6, 0.9), own=0.15)
        board.via("Y", 5, 5)
        rules = board.save("", **self.MINIMA)
        obstacles = read_native_obstacles(board.path, "Y").obstacles
        (pad,) = [item for item in obstacles if item.kind == "pad"]
        for floor, clearance in ((0, 0.15), (0.3, 0.3)):
            profile = rules.profile("Y", mm(0.2), mm(0.2), clearance_floor=mm(floor))
            self.assertEqual(profile.minimum_clearance_for("F.Cu", pad), mm(clearance))


if __name__ == "__main__":
    unittest.main()
