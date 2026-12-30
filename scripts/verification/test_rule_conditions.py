"""test_rule_conditions.py: tests that rule conditions mean to AutoPCB what they mean to
KiCad.

KiCad itself is the judge: it loads a small board beside a rules file with one condition and
tells whether the rule applies to a track, a pad, a via and a drawing.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import pcbnew

from core.kicad_sexpr import quote
from core.pcb_io import assigned_net_classes, net_classes
from core.toolchain import kicad_cli
from pcb.net_routing.rule_conditions import RuleItem, Truth, read_condition
from pcb.net_routing.rule_regions import read_regions
from pcb.net_routing.rules import RoutingRules
from pcb.net_routing.rules_check import check_rules
from pcb.route_native import drawing_obstacles
from pcb.grid.obstacle import Obstacle
from pcb.grid.points import Point
from pcb.grid.units import mm
from pcb.route_validation import _drc


class RulesBoard:
    """A saved board to try rules files on, with a part, a track, a via and a drawing, and
    under them a part on the back of the board.

    Attributes:
        MARK: clearance in nm of the rule on trial, which nothing else on the board asks
            for.
    """

    MARK = 7_000_000

    def __init__(self, folder: Path, names=("Fast", "0,2 mm"), assigned=None):
        """Save the board and its project.

        Inputs:
            folder: folder for the files.
            names: the net classes beside Default.
            assigned: those that have the net USB_D+; all when None.
        """
        self.path = folder / "sample.kicad_pcb"
        board = pcbnew.BOARD()
        board.SetLayerName(pcbnew.F_Cu, "Top")
        board.SetLayerName(pcbnew.B_Cu, "outer")
        net, mate = (pcbnew.NETINFO_ITEM(board, f"USB_D{sign}") for sign in "+-")
        board.Add(net)
        board.Add(mate)
        part = pcbnew.FOOTPRINT(board)
        part.SetReference("P1")
        part.SetFPID(pcbnew.LIB_ID("lib", "part"))
        board.Add(part)
        pad = pcbnew.PAD(part)
        pad.SetAttribute(pcbnew.PAD_ATTRIB_SMD)
        pad.SetLayerSet(pcbnew.PAD.SMDMask())
        pad.SetSize(pcbnew.VECTOR2I(mm(1), mm(1)))
        pad.SetNumber("1")
        part.Add(pad)
        track = pcbnew.PCB_TRACK(board)
        track.SetEnd(pcbnew.VECTOR2I(mm(4), 0))
        track.SetWidth(mm(0.2))
        via = pcbnew.PCB_VIA(board)
        via.SetPosition(pcbnew.VECTOR2I(mm(4), 0))
        shape = pcbnew.PCB_SHAPE(board)
        shape.SetEnd(pcbnew.VECTOR2I(mm(4), 0))
        shape.SetWidth(mm(0.2))
        shape.SetLayer(pcbnew.F_Cu)
        for item in (pad, track, via, shape):
            item.SetNet(net)
        for item in (track, via, shape):
            board.Add(item)
        board.Add(self._part_below(board))
        # KiCad drops a net from the file when nothing is on it.
        other = pcbnew.PCB_TRACK(board)
        other.SetNet(mate)
        other.SetStart(pcbnew.VECTOR2I(0, mm(9)))
        other.SetEnd(pcbnew.VECTOR2I(mm(4), mm(9)))
        board.Add(other)
        # Without its settings: KiCad would remember them instead of the file below.
        pcbnew.SaveBoard(str(self.path), board, True)
        sizes = {
            **{"clearance": 0.2, "track_width": 0.25, "via_diameter": 0.6},
            **{"via_drill": 0.3, "microvia_diameter": 0.3, "microvia_drill": 0.1},
            **{
                "diff_pair_width": 0.2,
                "diff_pair_gap": 0.25,
                "diff_pair_via_gap": 0.25,
            },
        }
        classes = [
            {"name": name, "priority": priority, **sizes}
            for name, priority in (
                ("Default", 2147483647),
                *((name, index) for index, name in enumerate(names)),
            )
        ]
        self.path.with_suffix(".kicad_pro").write_text(
            json.dumps(
                {
                    "meta": {"filename": "sample.kicad_pro", "version": 3},
                    "net_settings": {
                        "meta": {"version": 5},
                        "classes": classes,
                        "netclass_patterns": [
                            {"netclass": name, "pattern": "USB_*"}
                            for name in (names if assigned is None else assigned)
                        ],
                    },
                    "text_variables": {"KIND": "Track", "GAP": "7mm"},
                }
            )
        )

    @staticmethod
    def _part_below(board):
        """A part named A on the back of the board, whose front courtyard is below the
        track."""
        part = pcbnew.FOOTPRINT(board)
        part.SetReference("A")
        yard = pcbnew.PCB_SHAPE(part, pcbnew.SHAPE_T_RECT)
        yard.SetStart(pcbnew.VECTOR2I(mm(-5), mm(-5)))
        yard.SetEnd(pcbnew.VECTOR2I(mm(5), mm(5)))
        yard.SetLayer(pcbnew.F_CrtYd)
        part.Add(yard)
        part.Flip(pcbnew.VECTOR2I(0, 0), pcbnew.FLIP_DIRECTION_LEFT_RIGHT)
        return part

    def load(self, rules: str | bytes):
        """Load the board beside a rules file with this text."""
        source = rules if isinstance(rules, bytes) else rules.encode()
        self.path.with_suffix(".kicad_dru").write_bytes(source)
        return pcbnew.LoadBoard(str(self.path))

    def judge(self, condition: str) -> dict[str, bool]:
        """Let KiCad tell for which kinds of items a condition holds."""
        board = self.load(
            f'(version 1)\n(rule "trial" (condition {quote(condition)})'
            f" (constraint clearance (min {self.MARK / 1e6}mm)))"
        )
        items = {
            "Pad": next(iter(board.GetPads())),
            "Shape": next(iter(board.GetDrawings())),
        } | {
            "Via" if item.GetClass() == "PCB_VIA" else "Track": item
            for item in board.GetTracks()
            if item.GetNetname() == "USB_D+"
        }
        return {
            kind: item.GetOwnClearance(pcbnew.F_Cu) == self.MARK
            for kind, item in items.items()
        }


class RuleConditionTests(unittest.TestCase):
    """Compares the reader of conditions with KiCad's own answers."""

    KNOWN = """
        A.Type == 'track'
        A.Type == 'Tr*'
        'Tr*' == A.Type
        A.Type != 'Via'
        A.TYPE == 'Track' && B.Type != 'Track'
        !A.Type == 'Via'
        !(A.Type == 'Via')
        A.Type == 'Track' || A.Type == 'Via' && A.Type == 'Via'
        A.Type == 'Via' && A.Type == 'Track' || A.Type == 'Track'
        A.Type == 'Via' && (A.Type == 'Track' || A.Type == 'Track')
        L == 'F.Cu'
        L == 'B.Cu'
        'F.Cu' == L
        A.Layer == L
        A.Layer == 'F.Cu'
        A.Layer == 'Top'
        A.Layer == 'f.cu'
        A.Layer != 'B.Cu'
        A.Layer == 'F.*'
        A.Net == 'USB_D+'
        A.Net != 'USB_D+'
        A.Net == A.Net
        A.Net == A.NetName
        A.Net
        A.NetName == 'usb_d+'
        A.NetName != 'USB_D\\+'
        A.NetName != 'USB_D\\'+'
        A.NetName == 'USB_?+'
        A.NetName != 'USB*'
        A.NetClass == 'fast'
        A.Net_Class != 'Default'
        A.Net_Class == 'Fast'
        A.Net_Class == 'Fast*'
        A.NetClass == 'Default'
        A.NetClass == B.NetClass
        A.hasNetclass('Fast')
        A.hasNetclass('fast')
        A.HASNETCLASS('F*')
        A.hasExactNetclass('Fast')
        A.hasExactNetclass('Fast,0,2 mm,Default')
        A.NetClass == '0,2 mm'
        A.NetClass == '0'
        A.hasNetclass('0,2 mm')
        A.hasNetclass('2 mm')
        A.hasExactNetclass('F*')
        A.hasNetclass('Default')
        A.inDiffPair('*')
        A.inDiffPair('USB_D')
        A.inDiffPair('USB')
        A.isCoupledDiffPair()
        !AB.isCoupledDiffPair()
        A.Pad_Type == 'SMD'
        A.Pad_Type != 'SMD'
        A.Pad_Type == 'Through-hole' || A.Pad_Type == 'NPTH, mechanical'
        A.isPlated()
        A.existsOnLayer('F.Cu')
        A.existsOnLayer('f.cu')
        A.intersectsCourtyard('nothing')
        !A.enclosedByArea('nothing')
        1mm == 1000000
        2mm > 1mm && A.Type == 'Track'
        'a' == 'A'
        A.NetClass
    """
    BROKEN = """
        A.Sheetname == '*'
        A.nothing('x')
        a.Type == 'Track'
        AB.Type == 'Track'
        A.Type == 'Track' == 1
        A.isPlated() == 0
        A.Type == 'Track' ^^ A.Type == 'Via'
        A.Type == 'Track' && 1
        A.Type ==
    """
    OF_OTHER_ITEMS = """
        A.Pad_Number != '1'
        A.Size_X > 0mm
        A.Position_X < 1000mm
        A.Via_Type == 'Through'
        A.Hole < 1mm
        A.Reference == 'P1'
        A.Library_Link == '*'
        A.memberOfFootprint('P1')
        !A.memberOfFootprint('P1')
        A.memberOfSheet('/')
        A.memberOfGroup('x')
        A.getField('Value') != 'x'
        A.isMicroVia()
        A.Name == 'x'
        A.Component_Class != 'x'
        A.Exempt_from_courtyard_requirement == 1
    """

    @classmethod
    def setUpClass(cls):
        """Save the board that every condition is tried on."""
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.board = RulesBoard(Path(folder.name))

    @staticmethod
    def conditions(text: str) -> list[str]:
        """The conditions in a text, one in each line."""
        return [line.strip() for line in text.splitlines() if line.strip()]

    @staticmethod
    def answer(condition: str, kind: str, *, saved: bool) -> Truth:
        """What AutoPCB makes of a condition for the track, the pad, the via or the
        drawing."""
        layers = {"Pad": ("F.Cu", "Top"), "Via": ("F.Cu", "Top", "B.Cu")}
        item = RuleItem(
            kind,
            ("F.Cu", "Top"),
            "USB_D+",
            # KiCad adds Default where the classes leave some of their values to it.
            "Fast,0,2 mm,Default",
            ("Fast", "0,2 mm", "Default"),
            "USB_D-",
            saved=saved,
            layers=layers.get(kind, ()),
            pad_type="SMD" if kind == "Pad" else "",
        )
        return Truth.of(read_condition(condition)(item, None))

    def test_conditions_that_a_search_can_judge_mean_what_kicad_says(self):
        for condition in self.conditions(self.KNOWN):
            for kind, holds in self.board.judge(condition).items():
                with self.subTest(condition, kind=kind):
                    answer = self.answer(condition, kind, saved=kind != "Track")
                    # A drawing, a text and a zone are different types in KiCad.
                    if kind != "Shape" or answer.certain:
                        self.assertIs(answer, Truth.YES if holds else Truth.NO)

    def test_a_comma_in_the_name_of_a_class_does_not_make_two_of_it(self):
        names = "Fast", "USB", "Fast,USB"
        for assigned in (("Fast,USB",), ("Fast", "USB")):
            with tempfile.TemporaryDirectory() as folder:
                sample = RulesBoard(Path(folder), names, assigned)
                for name in names:
                    condition = f"A.hasNetclass('{name}')"
                    with self.subTest(condition, assigned=assigned):
                        holds = sample.judge(condition)["Track"]
                        self.assertEqual(holds, name in assigned)
                        board = pcbnew.LoadBoard(str(sample.path))
                        rules = RoutingRules.from_board(
                            board, sample.path.with_suffix(".kicad_dru")
                        )
                        track = rules.track("USB_D+", "F.Cu")
                        answer = read_condition(condition)(track, None)
                        self.assertIs(answer, Truth.YES if holds else Truth.NO)
                net = board.FindNet("USB_D+")
                self.assertEqual(assigned_net_classes(net), set(assigned))

    def test_facts_about_other_copper_are_known_for_a_new_track_and_open_otherwise(
        self,
    ):
        for condition in self.conditions(self.OF_OTHER_ITEMS):
            self.assertFalse(read_condition(condition).unread, condition)
            for kind, holds in self.board.judge(condition).items():
                for saved in {kind != "Track", False}:
                    with self.subTest(condition, kind=kind, saved=saved):
                        answer = self.answer(condition, kind, saved=saved)
                        if kind == "Track" or answer.certain:
                            self.assertIs(answer, Truth.YES if holds else Truth.NO)
                        else:
                            self.assertIs(answer, Truth.MAYBE)

    def test_a_courtyard_has_the_side_and_the_name_that_kicad_gives_it(self):
        for name in ("A", "A*", "B"):
            for side in ("", "Front", "Back"):
                condition = f"A.intersects{side}Courtyard('{name}')"
                with self.subTest(condition):
                    holds = self.board.judge(condition)["Track"]
                    regions = read_regions(
                        pcbnew.LoadBoard(str(self.board.path)),
                        frozenset({read_condition(condition).selector}),
                    )
                    self.assertEqual(bool(regions), holds)

    def test_a_mistake_in_a_condition_stops_a_run(self):
        for condition in self.conditions(self.BROKEN):
            board = self.board.load(
                '(version 1) (rule "good" (constraint clearance (min 1mm)))'
                f'(rule "bad" (condition "{condition}")'
                " (constraint clearance (min 2mm)))"
            )
            track = next(iter(board.GetTracks()))
            with (
                self.subTest(condition),
                self.assertRaisesRegex(ValueError, "cannot read sample.kicad_dru"),
            ):
                self.assertEqual(track.GetOwnClearance(pcbnew.F_Cu), mm(0.2))
                check_rules(board, self.board.path.with_suffix(".kicad_dru"))


class RulesFileTests(unittest.TestCase):
    """Tests what a whole rules file does, again with KiCad as the judge."""

    CHECK_FIRST_BOARD = """
import sys
from pathlib import Path
import pcbnew
from pcb.net_routing.rules_check import check_rules
path = Path(sys.argv[1])
board = pcbnew.LoadBoard(str(path))
check_rules(board, path.with_suffix(".kicad_dru"))
project = pcbnew.GetSettingsManager().GetProject(str(path.with_suffix(".kicad_pro")))
print("project open:", project is not None)
"""

    def setUp(self):
        """Save the board that the files are tried on."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.sample = RulesBoard(Path(folder.name))
        self.path = self.sample.path.with_suffix(".kicad_dru")

    def check(self, text: str | bytes):
        """Check a rules file beside the board, and read it."""
        board = self.sample.load(text)
        check_rules(board, self.path)
        RoutingRules.from_board(board, self.path)

    def test_files_that_kicad_reads_pass(self):
        rule = '(rule "a" (constraint clearance (min 1mm)))'
        for text in (
            "",
            "# (rule",
            "(version 1)\n# (rule",
            f"(version 1){rule}\n# end",
            f"(version 1){rule}\n# 0.1 mm ".encode() + b"\xb1 1 \xb5m",
            f"(version 1){rule}(version 20200610)",
            "(version 1)(rule JLC#1 (constraint clearance (min 1mm)))",
            "(version 1)(rule ${KIND} (constraint clearance (min ${GAP})))",
            f"(version 1)(rule b (layer Top) (constraint hole_size (min 0.2 mm))){rule}",
            f'(version 1)(rule "b" (severity ignore) (constraint disallow via)){rule}',
        ):
            with self.subTest(text):
                self.check(text)

    def test_one_mistake_anywhere_in_a_file_is_refused(self):
        rule = '(rule "a" (constraint clearance (min 1mm)))'
        for text in (
            rule,
            f"(version 1){rule}# end",
            f'(version 1){rule}(rule "b" (constraint clearance (min 1)))',
            f'(version 1){rule}(rule "b" (layer Bottom) (constraint clearance (min 1mm)))',
            f'(version 1){rule}(rule "b" (constraint clearence (min 1mm)))',
            f'(version 1){rule}(rule "b" (constraint clearance (min 1mm))',
            '(version 1)( rule "b" (constraint clearence (min 1mm)))',
            f"\N{BYTE ORDER MARK}(version 1){rule}",
        ):
            with (
                self.subTest(text),
                self.assertRaisesRegex(ValueError, "Check Rule Syntax"),
            ):
                self.check(text)

    def test_a_rule_in_another_encoding_is_named(self):
        """KiCad on Linux leaves out such a line and says nothing."""
        text = "(version 1)\n(rule 1\N{MICRO SIGN}m (constraint clearance (min 1mm)))"
        with self.assertRaisesRegex(ValueError, r"sample\.kicad_dru .*UTF-8.*line 2"):
            self.check(text.encode("latin-1"))

    def test_the_project_of_the_board_stays_open(self):
        """In a new process KiCad closes the project of the first board that was loaded
        when it makes an empty one."""
        self.sample.load('(version 1)(rule "a" (constraint clearance (min 1mm)))')
        done = subprocess.run(
            [sys.executable, "-B", "-c", self.CHECK_FIRST_BOARD, self.sample.path],
            cwd=Path(__file__).parents[1],
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertIn("project open: True", done.stdout)

    def test_rules_give_a_new_track_the_clearance_that_kicad_asks_for(self):
        """The bounds of all matching rules join, each from the last rule that sets it."""
        texts = (
            '(rule "a" (constraint clearance (min 0.3mm)))'
            '(rule "b" (constraint clearance (opt 0.5mm)))',
            '(rule "a" (constraint clearance (min 0.3mm)))'
            '(rule "b" (layer Top) (constraint clearance (min 0.4mm)))',
            '(rule "a" (constraint clearance (min 0.3mm)))'
            '(rule "b" (layer inner) (constraint clearance (min 0.4mm)))',
            '(rule "a" (layer outer) (constraint clearance (min 0.12mm)))'
            '(rule "b" (layer "B*") (constraint clearance (min 0.4mm)))',
            '(rule "a" (constraint clearance (min "0.1mm*3")))',
            '(rule "a" (constraint clearance (min ${GAP})))'
            """(rule "b" (condition "A.Type != '${KIND}'")"""
            " (constraint clearance (min 1mm)))",
            """(rule "a" (condition "A.Type == 'Via'") (condition "A.Type == 'Track'")"""
            " (constraint clearance (min 0.3mm)))",
            '(rule "a" (condition " ") (constraint clearance (min 0.3mm)))',
            '(rule "a" (constraint clearance (min 0.3mm)))'
            '(rule "b" (layer "outer") (constraint clearance (min 0.4mm)))',
        )
        for text in texts:
            with self.subTest(text):
                board = self.sample.load(f"(version 1){text}")
                track = next(t for t in board.GetTracks() if t.GetWidth() == mm(0.2))
                rules = RoutingRules.from_board(board, self.path)
                (rule,) = rules.choices(
                    "clearance", "minimum", rules.track("USB_D+", "F.Cu"), None
                )
                if rules.unread:
                    self.assertEqual(rules.unread, ("a",))
                    continue
                self.assertEqual(rule.minimum, track.GetOwnClearance(pcbnew.F_Cu))
                self.assertEqual(net_classes(board)["Fast"].GetClearance(), mm(0.2))

    def test_an_ignored_rule_does_not_bind_a_search(self):
        board = self.sample.load(
            '(version 1)(rule "a" (constraint clearance (min 0.3mm)))'
            '(rule "b" (severity ignore) (constraint clearance (min 1mm)))'
        )
        rules = RoutingRules.from_board(board, self.path)
        self.assertEqual([rule.name for rule in rules.rules], ["a"])

    def test_two_nets_and_a_drawing_are_told_apart_as_kicad_does(self):
        """KiCad's check says which rule holds between two items."""
        board = self.sample.load(
            """(version 1)(rule "tracks" (condition "A.Type == 'Track' && B.Type == A.Type"""
            """ && A.NetName != B.NetName") (constraint clearance (min 1mm)))"""
        )
        tracks = []
        for name in ("sig", "SIG"):
            net = pcbnew.NETINFO_ITEM(board, name)
            board.Add(net)
            track = pcbnew.PCB_TRACK(board)
            track.SetNet(net)
            tracks.append(track)
        line = pcbnew.PCB_SHAPE(board)
        for item, y in zip((*tracks, line), (20, 20.5, 21)):
            item.SetStart(pcbnew.VECTOR2I(0, mm(y)))
            item.SetEnd(pcbnew.VECTOR2I(mm(4), mm(y)))
            item.SetWidth(mm(0.2))
            item.SetLayer(pcbnew.F_Cu)
            board.Add(item)
        pcbnew.SaveBoard(str(self.sample.path), board, True)
        report = _drc(
            kicad_cli(), self.sample.path, self.sample.path.with_suffix(".json")
        )
        found = [
            {item["uuid"] for item in issue["items"]}
            for issue in report["violations"]
            if "rule 'tracks'" in issue["description"]
            and any(item["pos"]["y"] >= 20 for item in issue["items"])
        ]
        self.assertEqual(found, [{t.m_Uuid.AsString() for t in tracks}])

        rules = RoutingRules.from_board(board, self.path)
        profile = rules.profile("sig", mm(0.2), mm(0.2))
        lower, upper = Point(0, mm(20.4)), Point(mm(4), mm(20.6))
        self.assertEqual(
            profile.clearance_beside(
                Obstacle(lower, upper, ("F.Cu",), "SIG"), ("F.Cu",), mm(0.2)
            ),
            mm(1),
        )
        for obstacle in drawing_obstacles(line, ("F.Cu",)):
            self.assertEqual(obstacle.kind, "shape")


if __name__ == "__main__":
    unittest.main()
