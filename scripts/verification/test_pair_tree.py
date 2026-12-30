"""test_pair_tree.py: check that a run joins the parts of a pair with two tracks side by
side, from the pads on the board to the applied preview.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import json
import math
import tempfile
import unittest
from collections import Counter
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pcbnew

from autopcb.native_worker import PreviewComparison
from autopcb.policy import RoutingPolicy
from core.compat import strict_zip
from pcb.net_routing.controller import decode_checkpoint
from pcb.net_routing.isolation import run_native
from pcb.net_routing.pair_leg import (
    Couple,
    LegRoom,
    PairBlocked,
    PairCopper,
    PairRules,
    PairVias,
)
from pcb.net_routing.pair_tree import PairOutOfTime, pair_parts, pair_tree
from pcb.net_routing.prepare import prepare_project
from pcb.net_routing.native_preview import NativePreview
from pcb.net_routing.pair_round import PairRound
from pcb.net_routing.runner import run_project
from pcb.net_routing.working_save import save_working
from pcb.grid.obstacle import Obstacle
from pcb.grid.points import Point
from pcb.grid.route import SearchBudgetExceeded
from pcb.grid.units import mm
from verification import test_class_dimensions as class_fixtures
from verification import test_net_routing as net_fixtures
from verification import test_route_optimizer as route_fixtures
from verification.routing_patches import patch_routing

P, N = PAIR = "D+", "D-"


class UsbBoard:
    """Builds a project with a USB connector, an ESD part and a chip; lengths in mm.

    The pair has a net class of its own. The nets SIGNAL, OTHER and GND are ordinary.
    """

    USB = {
        "clearance": 0.2,
        "track_width": 0.25,
        "diff_pair_width": 0.2,
        "diff_pair_gap": 0.15,
        "via_diameter": 0.6,
        "via_drill": 0.3,
    }
    CONNECTOR = (3, 11)
    PROTECTOR = (9, 11)
    CHIP = (20, 11)

    def __call__(
        self,
        folder: Path,
        *,
        chip_below=False,
        protected=True,
        walled=False,
        blind_pad=False,
        wide_class=False,
        excluded=(),
    ) -> Path:
        """Save the project.

        Inputs:
            folder: folder that receives it.
            chip_below: whether the chip is on the back of the board.
            protected: whether the board has the ESD part.
            walled: whether rule areas on both layers shut the chip in. Two slits are
                wide enough for one track each.
            blind_pad: whether rule areas keep every track off the outer D+ pad of the
                connector.
            wide_class: whether a pad beside the way to the chip is of a net whose class
                has a clearance of 1 mm.
            excluded: nets that the policy leaves out.
        Outputs:
            The path of the board.
        """
        source = class_fixtures.ClassDimensionTests().project(
            tempfile.mkdtemp(dir=folder), assigned=(("D*", "USB"), ("HV", "WIDE"))
        )
        settings = source.with_suffix(".kicad_pro")
        project = json.loads(settings.read_text("utf-8"))
        for one in project["net_settings"]["classes"]:
            one.update({"USB": self.USB, "WIDE": {"clearance": 1}}.get(one["name"], {}))
        settings.write_text(json.dumps(project), encoding="utf-8")
        policy = RoutingPolicy.compile(
            ("F.Cu", "B.Cu"), classes=["Default"], excluded=excluded
        )
        policy["search"] = {"seconds": 30}
        (source.parent / "config" / "autopcb.json").write_text(
            json.dumps(policy), encoding="utf-8"
        )
        board = pcbnew.LoadBoard(str(source))
        for name in (*PAIR, "GND", "HV"):
            board.Add(pcbnew.NETINFO_ITEM(board, name))
        # The board of the fixture is 30 mm by 8 mm.
        for edge in board.GetDrawings():
            for get, put in (
                (edge.GetStart, edge.SetStart),
                (edge.GetEnd, edge.SetEnd),
            ):
                if get().y > 0:
                    put(pcbnew.VECTOR2I(get().x, mm(16)))
        x, y = self.CONNECTOR
        rows = ("", N, P, N, P, "")
        pads = [(x, y - 1.25 + 0.5 * row, net) for row, net in enumerate(rows)]
        self.part(board, "J5", pads, (1.15, 0.3))
        x, y = self.PROTECTOR
        columns = (x - 1.1375, (P, "GND", N)), (x + 1.1375, (P, "", N))
        pads = [
            (column, y - 0.95 + 0.95 * row, net)
            for column, nets in columns
            for row, net in enumerate(nets)
        ]
        if protected:
            self.part(board, "U1", pads, (1.325, 0.6))
        x, y = self.CHIP
        nets = {4: P, 5: N}
        pads = [(x, y - 2 + 0.5 * row, nets.get(row, "")) for row in range(10)]
        self.part(board, "U2", pads, (1.5, 0.3), below=chip_below)
        self.part(board, "J6", [(14, 14.5, "GND")], (0.5, 0.5))
        if wide_class:
            self.part(board, "J7", [(14.5, 12.4, "HV")], (0.5, 0.5))
        if walled:
            for box in (
                (-4, -4.5, -3.5, -1.15),
                (-4, -0.85, -3.5, 0.85),
                (-4, 1.15, -3.5, 4.5),
                (3.5, -4.5, 4, 4.5),
                (-4, -4.5, 4, -4),
                (-4, 4, 4, 4.5),
            ):
                self.shut(board, self.CHIP, box)
        if blind_pad:
            for box in ((-1.2, 0.5, -0.65, 1), (0.65, 0.5, 1.2, 1)):
                self.shut(board, self.CONNECTOR, box)
        pcbnew.SaveBoard(str(source), board)
        return source

    @staticmethod
    def part(board, reference, pads, size, *, below=False) -> None:
        """Add a part with rectangular pads.

        Inputs:
            pads: position and net name of each; empty for no net.
            size: width and height of a pad.
            below: whether the part is on the back.
        """
        nets = [net for *_, net in pads]
        part = net_fixtures.NativeNetRoutingTests.add_pad(
            board, reference, pads[0][:2], bottom=below, net_name=nets[0]
        )
        (first,) = part.Pads()
        for number, (x, y, net) in enumerate(pads, 1):
            pad = first if number == 1 else pcbnew.PAD(first)
            pad.SetNumber(str(number))
            pad.SetShape(pcbnew.PAD_SHAPE_RECT)
            pad.SetSize(pcbnew.VECTOR2I(*map(mm, size)))
            pad.SetPosition(pcbnew.VECTOR2I(mm(x), mm(round(y, 6))))
            pad.SetNetCode(board.FindNet(net).GetNetCode())
            if number > 1:
                pad.ResetUuid()
                part.Add(pad)

    @staticmethod
    def shut(board, part, box) -> None:
        """Add a rule area on both layers that no track and no via may cross.

        Inputs:
            part: position of a part.
            box: left, top, right and bottom edge of the area from there.
        """
        left, top, right, bottom = box
        area = pcbnew.ZONE(board)
        area.SetIsRuleArea(True)
        area.SetDoNotAllowTracks(True)
        area.SetDoNotAllowVias(True)
        area.SetDoNotAllowPads(False)
        area.SetDoNotAllowFootprints(False)
        area.SetLayerSet(pcbnew.LSET.AllCuMask(2))
        area.Outline().NewOutline()
        for dx, dy in ((left, top), (right, top), (right, bottom), (left, bottom)):
            area.Outline().Append(mm(part[0] + dx), mm(part[1] + dy))
        board.Add(area)


usb_board = UsbBoard()


class PairPartsTests(unittest.TestCase):
    """Tests of the parts and pads that a pair is joined from."""

    @classmethod
    def setUpClass(cls):
        """Load the board once."""
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.source = usb_board(Path(folder.name))

    def found(self, board=None, layers=("F.Cu", "B.Cu")):
        """The parts of the pair by name; those without two pads for a leg have none."""
        board = board or pcbnew.LoadBoard(str(self.source))
        parts, single = pair_parts(board, PAIR, layers)
        return {**{part[0].part: part for part in parts}, **dict.fromkeys(single, [])}

    def test_a_part_offers_its_nearest_pads_of_both_nets(self):
        parts = self.found()
        self.assertEqual([*parts], ["J5", "U1", "U2"])
        self.assertEqual({name: len(part) for name, part in parts.items()}["J5"], 3)
        left, right = parts["U1"]
        self.assertEqual(
            left.ends, (Point(7862500, 10050000), Point(7862500, 11950000))
        )
        self.assertEqual(right.ends[0], Point(10137500, 10050000))
        (chip,) = parts["U2"]
        self.assertEqual((chip.layers, chip.room), (("F.Cu",), mm(0.14)))

    def test_kicad_joins_a_track_to_a_pad_anywhere_within_its_room(self):
        board = pcbnew.LoadBoard(str(self.source))
        part = board.FindFootprintByReference("U2")
        for number in "56":
            part.FindPadByNumber(number).SetSize(pcbnew.VECTOR2I(mm(1.5), mm(1.5)))
        for shape in (
            pcbnew.PAD_SHAPE_RECT,
            pcbnew.PAD_SHAPE_ROUNDRECT,
            pcbnew.PAD_SHAPE_OVAL,
            pcbnew.PAD_SHAPE_CIRCLE,
        ):
            for number in "56":
                part.FindPadByNumber(number).SetShape(shape)
            pad, (couple,) = part.FindPadByNumber("5"), self.found(board)["U2"]
            self.assertGreater(couple.room, mm(0.7))
            for x, y in ((1, 0), (0, 1), (-1, 0), (0, -1)):
                with self.subTest(shape=shape, x=x, y=y):
                    end = pcbnew.VECTOR2I(couple.room * x, couple.room * y)
                    self.assertTrue(pad.HitTest(pad.GetPosition() + end))

    def test_pads_on_no_layer_of_the_pair_make_no_part(self):
        self.assertEqual(self.found(layers=("B.Cu",)), {})

    def test_a_track_ends_at_the_middle_of_a_pad_of_another_shape(self):
        board = pcbnew.LoadBoard(str(self.source))
        pad = board.FindFootprintByReference("U2").FindPadByNumber("5")
        pad.SetShape(pcbnew.PAD_SHAPE_TRAPEZOID)
        self.assertEqual(self.found(board)["U2"][0].room, 0)

    def test_two_parts_with_one_net_each_count_as_one_when_they_stand_together(self):
        board = pcbnew.LoadBoard(str(self.source))
        for name, x, net in (("R1", 24, P), ("R2", 25, N), ("R3", 29, N)):
            net_fixtures.NativeNetRoutingTests.add_pad(
                board, name, (x, 11), net_name=net
            )
        parts = self.found(board)
        self.assertEqual({*parts}, {"J5", "U1", "U2", "R1 and R2", "R3"})
        self.assertEqual(
            parts["R1 and R2"][0].ends, (Point(mm(24), mm(11)), Point(mm(25), mm(11)))
        )
        self.assertEqual(parts["R3"], [])

    def test_pads_of_the_two_nets_on_different_sides_make_no_place_for_a_leg(self):
        board = pcbnew.LoadBoard(str(self.source))
        for name, net, below in (("R1", P, False), ("R2", N, True)):
            net_fixtures.NativeNetRoutingTests.add_pad(
                board, name, (25, 11), net_name=net, bottom=below
            )
        parts = self.found(board)
        self.assertEqual((parts["R1"], parts["R2"]), ([], []))


class PairTreeTests(unittest.TestCase):
    """Tests of the choice of legs, on parts with two pads each; positions in mm."""

    VIAS = PairVias(mm(0.6), mm(0.3), mm(0.2), mm(0.8), mm(0.5))
    RULES = PairRules(PAIR, mm(0.2), mm(0.15), mm(0.15), mm(0.2), VIAS)

    def joined(
        self,
        *places,
        walls=(),
        two_parts=(),
        single=(),
        check_budget=lambda work=0: None,
        rules=RULES,
    ):
        """The names of the parts that each leg joins, the legs and what they miss.

        Inputs:
            places: middle of each part. Its pads lie 0.5 mm above and below.
            walls: boxes of foreign copper as (x, y, width, height).
            two_parts: numbers of the places whose pads are on two parts.
            single: places of pads of D+ alone, on parts of their own.
        """
        parts, obstacles = [], [self.box(*wall, "K") for wall in walls]
        for number, (x, y) in enumerate(places):
            ends = [Point(mm(x), mm(y + side)) for side in (-0.5, 0.5)]
            couple = Couple(f"U{number}", ("F.Cu",), tuple(ends), mm(0.15))
            parts.append([replace(couple, two_parts=number in two_parts)])
            obstacles += [
                self.box(x, y + side, 0.6, 0.3, net)
                for side, net in strict_zip((-0.5, 0.5), PAIR)
            ]
        pads = {
            f"R{number}": [(P, Point(mm(x), mm(y)))]
            for number, (x, y) in enumerate(single)
        }
        legs, far = pair_tree(rules, parts, pads, obstacles, ("F.Cu",), check_budget)
        return [(leg.first, leg.last) for leg in legs], legs, far

    @staticmethod
    def box(x, y, width, height, net) -> Obstacle:
        """A rectangle of copper around a centre."""
        return Obstacle(
            Point(mm(x - width / 2), mm(y - height / 2)),
            Point(mm(x + width / 2), mm(y + height / 2)),
            ("F.Cu",),
            net,
            "pad",
        )

    def test_the_nearest_parts_are_joined_first(self):
        names, _, far = self.joined((0, 0), (12, 0), (5, 0))
        self.assertEqual((names, far), ([("U0", "U2"), ("U1", "U2")], {}))

    def test_two_single_pads_are_joined_after_the_parts_with_both_nets(self):
        names, *_ = self.joined((0, 0), (12, 0), (-5, 0), two_parts={2})
        self.assertEqual(names, [("U0", "U1"), ("U0", "U2")])

    def test_a_part_without_a_way_leaves_the_others_joined(self):
        cage = [
            (side * x, side * y, width, height)
            for side in (-1, 1)
            for x, y, width, height in ((1, 0, 0.25, 3), (0, 1.5, 2.25, 0.25))
        ]
        shut_in = (
            "no way was found to lead two tracks of 0.2 mm with a gap of 0.15 mm away "
            "from the pads of U0"
        )
        for x, missed in ((5, {"U0": shut_in}), (3, {})):
            with self.subTest(x=x):
                names, _, far = self.joined((0, 0), (x, 0), (12, 0), walls=cage)
                self.assertEqual((names, far), ([("U1", "U2")], missed))
        # A part behind a wall of its own is next to the one that is shut in.
        names, _, far = self.joined(
            (0, 0), (-9, 0), (-13, 0), (6, 0), walls=[*cage, (3, 0, 0.5, 40)]
        )
        self.assertEqual(names, [("U1", "U2")])
        self.assertEqual(
            far,
            {
                "U0": shut_in,
                "U3": "no way was found for both tracks side by side on F.Cu",
            },
        )

    def test_a_part_with_one_net_only_is_named_when_the_legs_miss_it(self):
        _, _, far = self.joined((0, 0), (5, 0), single=[(2, 2), (2, 9)])
        self.assertEqual(far, {"R1": pair_tree.SINGLE})

    def test_a_later_leg_keeps_clear_of_an_earlier_one(self):
        _, legs, _ = self.joined((0, 0), (4, 1), (4, -8))
        first, second = legs
        for own, other in ((0, 1), (1, 0)):
            for a in first.copper.tracks[own]:
                for b in second.copper.tracks[other]:
                    self.assertGreaterEqual(self.gap(a, b), mm(0.35))

    def test_two_legs_in_opposite_directions_keep_the_largest_gap(self):
        """Their tapers are parallel and lie side by side 0.507 mm apart."""
        for widest, legs in ((1, 2), (0.2, 1)):
            with self.subTest(widest=widest):
                rules = replace(self.RULES, widest=mm(widest))
                names, _, far = self.joined((0, 0), (5, 0), (-6, 0), rules=rules)
                self.assertEqual(names, [("U0", "U1"), ("U0", "U2")][:legs])
        self.assertRegex(far["U2"], "a gap of 0.2 mm at most, .* need 0.507 mm")

    def test_a_later_leg_keeps_clear_of_the_vias_of_an_earlier_one(self):
        places = Point(mm(3), 0), Point(mm(4), 0)
        copper = PairCopper(vias=tuple((place,) for place in places))
        layers = "F.Cu", "B.Cu"
        vias = pair_tree._obstacles(self.RULES, copper, layers)
        self.assertEqual([via.net for via in vias], [*PAIR])
        for via, place in zip(vias, places):
            self.assertEqual((via.layers, via.centerline), (layers, (place, place)))
            self.assertEqual(via.min_track_clearance, mm(0.2))
            self.assertEqual(via.min_via_clearance, mm(0.2))

    @staticmethod
    def gap(first, second) -> float:
        """The least distance in nm between points along two tracks."""

        def along(track):
            """Points of a track 0.02 mm apart or less."""
            a, b = track.start, track.end
            steps = max(abs(b.x - a.x), abs(b.y - a.y)) // mm(0.02) + 1
            return [
                (a.x + (b.x - a.x) * at / steps, a.y + (b.y - a.y) * at / steps)
                for at in range(steps + 1)
            ]

        return min(math.dist(p, q) for p in along(first) for q in along(second)) + 2

    def test_the_first_reason_is_kept_when_nothing_can_be_joined(self):
        with self.assertRaisesRegex(PairBlocked, "both tracks side by side on F.Cu"):
            self.joined((0, 0), (12, 0), walls=[(6, 0, 1, 40)])
        with self.assertRaisesRegex(PairBlocked, "no two parts have pads of both nets"):
            self.joined((0, 0))

    def test_the_end_of_the_time_keeps_the_legs_that_are_there(self):
        late = SearchBudgetExceeded("late")
        text = (
            "no way was found within the time limit; "
            "a new run on the command line with more --seconds tries it again"
        )
        with self.assertRaisesRegex(PairOutOfTime, "resume the run on the command"):
            self.joined((0, 0), (5, 0), check_budget=Mock(side_effect=late))
        names, _, far = self.joined(
            (0, 0), (5, 0), (5, 12), check_budget=Mock(side_effect=[*[None] * 5, late])
        )
        self.assertEqual((names, far), ([("U0", "U1")], {"U2": text}))

    def test_a_long_leg_is_searched_on_a_coarser_grid(self):
        couples = [
            Couple("U", ("F.Cu",), (Point(mm(x), 0), Point(mm(x), mm(1))), 0)
            for x in (0, 400)
        ]
        (lower, upper), step = pair_tree.window(couples, 2)
        # Pads far apart get more room for the tracks to come together.
        self.assertEqual((lower.x, lower.y), (-mm(5.5), -mm(5.5)))
        cells = 2
        for low, high in ((lower.x, upper.x), (lower.y, upper.y)):
            self.assertEqual((high - low) % step, 0)
            cells *= (high - low) // step + 1
        self.assertLessEqual(cells, LegRoom.CELLS)
        self.assertEqual(step, mm(0.1))
        far = replace(couples[1], ends=(Point(mm(400), mm(400)), Point(mm(400), 0)))
        self.assertGreater(pair_tree.window([couples[0], far], 2)[1], mm(0.1))


class PairRunTests(unittest.TestCase):
    """Runs the router on boards with a USB pair and measures what it draws."""

    def setUp(self):
        """Make a folder for the projects."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def routed(self, source: Path, stop_after: int | None = None, **options) -> dict:
        """Start or go on with a run and return its state. The board stays as it is.

        Inputs:
            stop_after: Rounds of any kind after which the run is interrupted.
        """
        before, ended = source.read_bytes(), []

        def progress(record: dict) -> None:
            """Count the rounds and press Ctrl-C after the last one."""
            if record["event"] == "round":
                ended.append(record["run_id"])
                if len(ended) == stop_after:
                    raise KeyboardInterrupt

        try:
            run_id = run_project(source.parent, progress=progress, **options)["run_id"]
        except KeyboardInterrupt:
            run_id = ended[0]
        self.assertEqual(source.read_bytes(), before)
        record = source.parent / "results" / "autoroute" / f"{run_id}.json"
        return json.loads(record.read_text("utf-8"))

    def preview(self, source: Path, state: dict) -> Path:
        """Save the preview of a run as a project of its own and return its board."""
        folder = Path(tempfile.mkdtemp(dir=self.folder))
        for suffix in (".kicad_pro", ".kicad_sch"):
            file = source.with_suffix(suffix)
            (folder / file.name).write_bytes(file.read_bytes())
        saved = state["checkpoint"]
        (folder / source.name).write_bytes(
            decode_checkpoint(saved, saved["inputs"], saved["tools"], saved["policy"])
        )
        return folder / source.name

    @staticmethod
    def copper(path: Path) -> Counter:
        """The tracks and vias of the pair on a board, each as its net, layer, width and
        ends. A via has no layer and its hole's diameter besides."""
        found = Counter()
        for item in pcbnew.LoadBoard(str(path)).GetTracks():
            if item.GetNetname() in PAIR:
                ends = sorted((p.x, p.y) for p in (item.GetStart(), item.GetEnd()))
                shape = (
                    (None, item.GetWidth(pcbnew.F_Cu), item.GetDrillValue())
                    if item.GetClass() == "PCB_VIA"
                    else (
                        pcbnew.BOARD.GetStandardLayerName(item.GetLayer()),
                        item.GetWidth(),
                        None,
                    )
                )
                found[(item.GetNetname(), *shape, *ends)] += 1
        return found

    def measured(self, source: Path, state: dict) -> tuple[list, list]:
        """Check the preview in KiCad, and the width and the gap of its pair.

        Outputs:
            The tracks and the vias of the pair, as ``copper`` gives them.
        """
        path = self.preview(source, state)
        saved, drawn = (
            run_native(prepare_project, board.parent)["drc"] for board in (source, path)
        )
        for finding in ("errors", "warnings"):
            self.assertEqual(drawn[finding], saved[finding])
        items = self.copper(path)
        tracks = [item for item in items if item[1]]
        self.assertEqual({width for _, _, width, *_ in tracks}, {mm(0.2)})
        gaps = [
            pcbnew.SEG(*(pcbnew.VECTOR2I(*end) for end in first[-2:])).Distance(
                pcbnew.SEG(*(pcbnew.VECTOR2I(*end) for end in second[-2:]))
            )
            - mm(0.2)
            for first in tracks
            for second in tracks
            if first[0] == P and second[0] == N and first[1] == second[1]
        ]
        self.assertAlmostEqual(min(gaps), mm(0.15), delta=2)
        self.assertGreater(min(gaps), mm(0.15) - 1)
        return tracks, [item for item in items if not item[1]]

    def assert_kept(self, before: Counter, after: Counter) -> None:
        """Check that all copper is still there. A track that a new one meets is split."""
        for old in before:
            start, end = old[-2:]
            pieces = [
                new
                for new in after
                if new[:-2] == old[:-2]
                and all(
                    math.dist(start, at) + math.dist(at, end) - math.dist(start, end)
                    < 1
                    for at in new[-2:]
                )
            ]
            self.assertTrue(pieces, old)
            length = sum(math.dist(*new[-2:]) for new in pieces)
            self.assertAlmostEqual(length, math.dist(start, end), delta=2, msg=old)

    def reached(self, path: Path, net: str, part: str) -> set[str]:
        """The pads that copper of a net joins to its pads on one part, as "J5.2"."""
        board = pcbnew.LoadBoard(str(path))
        connected = board.GetConnectivity()
        todo = [
            pad
            for pad in board.FindFootprintByReference(part).Pads()
            if pad.GetNetname() == net
        ]
        seen, pads = set(), set()
        while todo:
            item = todo.pop()
            if item.m_Uuid.AsString() not in seen:
                seen.add(item.m_Uuid.AsString())
                if item.GetClass() == "PAD":
                    name = item.GetParentFootprint().GetReference()
                    pads.add(f"{name}.{item.GetNumber()}")
                todo.extend(connected.GetConnectedItems(item))
        return pads

    def test_a_pair_is_drawn_before_all_other_nets_and_then_stays_as_it_is(self):
        source = usb_board(self.folder)
        first = self.routed(source, stop_after=1)
        (pair,) = first["coupled_pairs"]
        self.assertEqual((pair["reason"], pair["pending"]), (None, True))
        self.assertEqual(
            {(leg["from"], leg["to"]) for leg in pair["legs"]},
            {("J5", "U1"), ("U1", "U2")},
        )
        self.assertEqual({leg["vias"] for leg in pair["legs"]}, {0})
        tracks, vias = self.measured(source, first)
        self.assertEqual(({item[1] for item in tracks}, vias), ({"F.Cu"}, []))
        path = self.preview(source, first)
        legs = self.copper(path)
        self.assertLessEqual(
            {"J5.3", "U1.1", "U1.4", "U2.5"}, self.reached(path, P, "U2")
        )
        self.assertLessEqual(
            {"J5.4", "U1.3", "U1.6", "U2.6"}, self.reached(path, N, "U2")
        )
        self.assertEqual(
            {track.GetNetname() for track in pcbnew.LoadBoard(str(path)).GetTracks()},
            {*PAIR},
        )

        # The next round joins the other pads of the connector.
        joined = self.routed(source, resume=first["run_id"], stop_after=1)
        self.assertEqual({*joined["last_result"]["nets"]}, {*PAIR})
        self.assertEqual(joined["coupled_pairs"], [{**pair, "pending": False}])
        self.assertTrue(joined["blocked_nets"].keys().isdisjoint(PAIR))
        self.measured(source, joined)
        path = self.preview(source, joined)
        self.assertLessEqual({"J5.3", "J5.5"}, self.reached(path, P, "U2"))
        self.assertLessEqual({"J5.2", "J5.4"}, self.reached(path, N, "U2"))
        self.assert_kept(legs, self.copper(path))

        # The rounds that follow include one that takes new copper back.
        last = self.routed(source, resume=first["run_id"], max_rounds=5)
        self.assertLess(last["best_preview_opens"], joined["best_preview_opens"])
        self.assertTrue(last["take_back"]["tries"])
        self.assertEqual(self.copper(self.preview(source, last)), self.copper(path))
        self.assertEqual(last["pairs_as_tracks"], [])
        project = source.with_suffix(".kicad_pro")
        compared = PreviewComparison(project, last["run_id"]).run()
        self.assertEqual(compared["pairs_as_tracks"], [])

        save_working(source.parent, last["run_id"], apply=True, progress=lambda _: None)
        self.assertEqual(self.copper(source), self.copper(path))

    def test_a_pair_reaches_a_part_on_the_back_through_two_vias(self):
        source = usb_board(self.folder, chip_below=True)
        state = self.routed(source, stop_after=1)
        (pair,) = state["coupled_pairs"]
        self.assertEqual(sorted(leg["vias"] for leg in pair["legs"]), [0, 1])
        tracks, vias = self.measured(source, state)
        self.assertEqual({item[1] for item in tracks}, {"F.Cu", "B.Cu"})
        self.assertEqual(
            sorted(via[:4] for via in vias),
            [(name, None, mm(0.6), mm(0.3)) for name in sorted(PAIR)],
        )
        self.assertGreaterEqual(math.dist(*(via[-1] for via in vias)), mm(0.8))

        # The rounds of the pair do not count, so the other nets have a round too.
        state = self.routed(source, resume=state["run_id"], max_rounds=1)
        self.assertEqual(state["attempted_rounds"], 1)
        self.assertTrue({*PAIR}.isdisjoint(state["last_result"]["nets"]))
        self.assertTrue(state["blocked_nets"].keys().isdisjoint(PAIR))
        self.measured(source, state)
        path = self.preview(source, state)
        for net, pads in (
            (P, {"J5.3", "J5.5", "U1.1", "U1.4", "U2.5"}),
            (N, {"J5.2", "J5.4", "U1.3", "U1.6", "U2.6"}),
        ):
            self.assertEqual(self.reached(path, net, "U2"), pads)
        save_working(
            source.parent, state["run_id"], apply=True, progress=lambda _: None
        )
        self.assertEqual(self.copper(source), self.copper(path))

    def test_a_pair_keeps_the_clearance_of_the_class_of_another_net(self):
        source = usb_board(self.folder, wide_class=True)
        state = self.routed(source, stop_after=1)
        self.assertEqual(len(state["coupled_pairs"][0]["legs"]), 2)
        self.measured(source, state)

    def test_a_pair_keeps_what_custom_rules_ask_for_its_vias_and_pads(self):
        """The first rule, for tracks alone, does not bring vias and pads nearer."""
        source = usb_board(self.folder, chip_below=True)
        source.with_suffix(".kicad_dru").write_text(
            """(version 1)
            (rule "tracks" (layer outer)
              (condition "A.Type == 'Track' && B.Type == A.Type")
              (constraint clearance (min 0.127mm)))
            (rule "vias" (condition "A.Type == 'Via' && B.Type == 'Track'")
              (constraint clearance (min 0.25mm)))
            (rule "pads" (condition "A.Type == 'Pad' && B.Type == 'Track'")
              (constraint clearance (min 0.2mm)))"""
        )
        state = self.routed(source, stop_after=2)
        (pair,) = state["coupled_pairs"]
        self.assertEqual(sorted(leg["vias"] for leg in pair["legs"]), [0, 1])
        self.measured(source, state)
        path = self.preview(source, state)
        self.assertLessEqual({"J5.3", "J5.5"}, self.reached(path, P, "U2"))

    def test_a_pair_keeps_the_largest_gap_of_a_rule_also_at_its_pads(self):
        source = usb_board(self.folder, chip_below=True)
        source.with_suffix(".kicad_dru").write_text(
            """(version 1)
            (rule "tight" (condition "A.inDiffPair('*')")
              (constraint diff_pair_gap (max 0.2mm)))"""
        )
        state = self.routed(source, stop_after=1)
        (pair,) = state["coupled_pairs"]
        self.assertIsNone(pair["reason"])
        self.assertEqual(sorted(leg["vias"] for leg in pair["legs"]), [0, 1])
        self.measured(source, state)

    def test_a_pad_without_a_way_leaves_the_tracks_of_the_pair_in_place(self):
        source = usb_board(self.folder, blind_pad=True)
        drawn = self.routed(source, stop_after=1)
        state = self.routed(source, resume=drawn["run_id"], max_rounds=2)
        self.assertEqual(
            {name: state["blocked_nets"].get(name) for name in PAIR},
            {
                P: "differential pair D+ / D-: its tracks are drawn; "
                "a pad is still open",
                N: None,
            },
        )
        self.assertEqual(
            state["coupled_pairs"], [{**drawn["coupled_pairs"][0], "pending": False}]
        )
        path = self.preview(source, state)
        self.assertLessEqual({"J5.2", "J5.4"}, self.reached(path, N, "U2"))
        self.assertNotIn("J5.5", self.reached(path, P, "U2"))
        self.assert_kept(self.copper(self.preview(source, drawn)), self.copper(path))
        renewed = self.routed(source, renew=state["run_id"], max_rounds=0)
        self.assertEqual(renewed["coupled_pairs"], drawn["coupled_pairs"])

    def test_the_open_pads_of_a_pair_are_joined_after_its_tracks_were_applied(self):
        source = usb_board(self.folder)
        run_id = self.routed(source, stop_after=1)["run_id"]
        save_working(source.parent, run_id, apply=True, progress=lambda _: None)
        legs = self.copper(source)
        state = self.routed(source, resume=run_id, max_rounds=1)
        self.assertTrue(state["blocked_nets"].keys().isdisjoint(PAIR))
        save_working(source.parent, run_id, apply=True, progress=lambda _: None)
        self.assertLessEqual({"J5.3", "J5.5"}, self.reached(source, P, "U2"))
        self.assertLessEqual({"J5.2", "J5.4"}, self.reached(source, N, "U2"))
        self.assert_kept(legs, self.copper(source))

    def test_a_pair_that_ran_out_of_time_is_tried_again_with_a_longer_limit(self):
        source = usb_board(self.folder)
        state = self.routed(source, stop_after=1, seconds_per_batch=0.01)
        (pair,) = state["coupled_pairs"]
        self.assertRegex(pair["reason"], "within the time limit; .* more --seconds")
        for seconds, legs in ((0.01, 0), (30, 2)):
            with self.subTest(seconds=seconds):
                state = self.routed(
                    source,
                    resume=state["run_id"],
                    stop_after=1,
                    seconds_per_batch=seconds,
                )
                self.assertEqual(len(state["coupled_pairs"][0]["legs"]), legs)

    def test_a_part_that_the_tracks_do_not_reach_gets_no_single_tracks(self):
        source = usb_board(self.folder, walled=True)
        state = self.routed(source, max_rounds=2)
        (pair,) = state["coupled_pairs"]
        self.assertEqual(
            {(leg["from"], leg["to"]) for leg in pair["legs"]}, {("J5", "U1")}
        )
        self.assertFalse(pair["pending"])
        text = (
            "differential pair D+ / D-: its tracks do not reach U2: no way was found "
            "for both tracks side by side on F.Cu and B.Cu"
        )
        self.assertEqual({state["blocked_nets"].get(name) for name in PAIR}, {text})
        path = self.preview(source, state)
        for net, pads in (
            (P, {"J5.3", "J5.5", "U1.1", "U1.4"}),
            (N, {"J5.2", "J5.4", "U1.3", "U1.6"}),
        ):
            self.assertEqual(self.reached(path, net, "J5"), pads)

    def test_the_tracks_of_every_pair_come_before_the_pads_they_leave_open(self):
        def pair(name: str, pending: bool, legs: int) -> dict:
            """A record of a pair."""
            return {"nets": [name], "pending": pending, "legs": [{}] * legs}

        waiting = [pair("A", True, 2), pair("B", False, 0), pair("C", True, 0)]
        state = {"coupled_pairs": waiting}
        self.assertEqual(PairRound.due(state)["nets"], ["C"])
        waiting[-1].update(legs=[{}])
        self.assertEqual(PairRound.due(state)["nets"], ["A"])
        self.assertIsNone(PairRound.due({}))

    def test_a_pair_without_a_way_stays_open_with_its_reason(self):
        source = usb_board(self.folder, protected=False, walled=True)
        text = (
            "differential pair D+ / D-: no way was found for both tracks side by side "
            "on F.Cu and B.Cu"
        )
        state = self.routed(source, stop_after=1)
        self.assertEqual(state["blocked_nets"], dict.fromkeys(PAIR, text))
        self.assertEqual(state["last_result"]["nets"], [*PAIR])
        for options in ({"max_rounds": 4}, {"max_rounds": 1}):
            state = self.routed(source, resume=state["run_id"], **options)
            self.assertEqual(state["blocked_nets"], dict.fromkeys(PAIR, text))
            self.assertNotEqual(state["last_result"]["nets"], [*PAIR])
        self.assertLess(state["best_preview_opens"], state["saved_board_opens"])
        self.assertEqual(self.copper(self.preview(source, state)), Counter())

    def test_a_pair_with_electrical_limits_is_left_to_the_user(self):
        source = usb_board(self.folder, excluded=("SIGNAL", "OTHER", "GND"))
        path = source.parent / "config" / "autopcb.json"
        policy = json.loads(path.read_text("utf-8"))
        policy["net_overrides"] = {
            P: {
                "electrical": route_fixtures.RouteOptimizerTests.electrical(),
                "current_model": "whole_net_upper_bound",
            }
        }
        path.write_text(json.dumps(policy), encoding="utf-8")
        (pair,) = self.routed(source)["coupled_pairs"]
        self.assertRegex(pair["reason"], "electrical limits .* route it by hand")

    def test_a_waiting_pair_is_drawn_when_a_paused_run_goes_on(self):
        source = usb_board(self.folder, excluded=("SIGNAL", "OTHER", "GND"))
        state = self.routed(source, max_rounds=0)
        self.assertEqual((state["status"], state["queue"]), ("paused", []))
        text = "differential pair D+ / D-: waits for its turn as a coupled pair"
        self.assertEqual({state["blocked_nets"][name] for name in PAIR}, {text})
        state = self.routed(source, resume=state["run_id"], stop_after=1)
        self.assertEqual(len(state["coupled_pairs"][0]["legs"]), 2)

    def routed_with(self, source: Path, outcome) -> dict:
        """The state after two rounds in which drawing the pair gives an outcome.

        Inputs:
            outcome: a preview round, or an exception to raise.
        """

        def native(function, *arguments, **options):
            """Run a function of the router, or give the outcome."""
            if function is not NativePreview.preview_pair:
                return run_native(function, *arguments, **options)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        with patch_routing("run_native", side_effect=native):
            state = self.routed(source, max_rounds=1)
        self.assertEqual(state["coupled_pairs"][0]["legs"], [])
        # The second round is that of the other nets.
        self.assertLessEqual({"SIGNAL", "OTHER"}, {*state["last_result"]["nets"]})
        return state

    def test_a_renewed_run_drops_the_time_limit_of_the_last_try(self):
        source = usb_board(self.folder)
        run_id = self.routed(source, stop_after=1)["run_id"]
        record = source.parent / "results" / "autoroute" / f"{run_id}.json"
        state = json.loads(record.read_text("utf-8"))
        # As when the round for the open pads of the connector ran out of time.
        state["coupled_pairs"][0].update(pending=False, retry_above_s=0.01)
        record.write_text(json.dumps(state), encoding="utf-8")
        renewed = self.routed(source, renew=run_id, max_rounds=0)
        (pair,) = renewed["coupled_pairs"]
        self.assertEqual((pair["pending"], pair["retry_above_s"]), (True, None))

    def test_the_first_record_of_a_run_has_the_open_connections(self):
        # The desktop draws them on the saved board while nothing is routed yet.
        records = []

        def progress(record: dict) -> None:
            """Keep a record, and press Ctrl-C when the search of the pair begins."""
            records.append(record)
            if record.get("step") == "pair":
                raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            run_project(usb_board(self.folder).parent, progress=progress)
        search = next(record for record in records if "preview_opens" in record)
        self.assertEqual((search["event"], search["nets"]), ("search", [*PAIR]))
        self.assertEqual(search["preview_opens"], search["saved_opens"])
        self.assertNotIn("round", search)

    def test_an_error_ends_the_turn_of_a_pair_until_the_run_is_resumed(self):
        source = usb_board(self.folder)
        state = self.routed_with(source, RuntimeError("Worker stopped"))
        self.assertEqual(
            state["coupled_pairs"][0]["reason"],
            "its search stopped with an error, so a resumed run tries it again: "
            "Worker stopped",
        )
        state = self.routed(source, resume=state["run_id"], stop_after=1)
        self.assertEqual(len(state["coupled_pairs"][0]["legs"]), 2)

    def test_a_pair_that_kicad_refuses_stays_open_with_the_words_of_its_checks(self):
        clearance = "Clearance violation (netclass 'USB' clearance 0.2 mm; actual 0.1)"
        refused = {
            "status": "rejected",
            "validation": {
                "new_violations": [
                    {"severity": "error", "type": "clearance", "description": text}
                    for text in (clearance, "Clearance violation (another one)")
                ],
                "broken_existing_connections": [{"net": "GND"}],
            },
        }
        state = self.routed_with(usb_board(self.folder), refused)
        self.assertEqual(
            state["coupled_pairs"][0]["reason"],
            f"KiCad's checks refuse its tracks: {clearance}; "
            "the net GND would come apart",
        )

    def test_a_pair_that_the_check_refuses_without_findings_leaves_the_others(self):
        text = "A D- endpoint does not touch existing copper"
        attempt = {"status": "complete", "reason": None}
        refused = {"status": "rejected", "reason": text, "attempts": [attempt]}
        state = self.routed_with(usb_board(self.folder), refused)
        self.assertEqual(
            state["coupled_pairs"][0]["reason"],
            f"KiCad's checks refuse its tracks: {text}",
        )

    def test_a_round_of_a_pair_that_helps_nothing_is_not_built_on(self):
        round_ = PairRound(Mock(state={"best_preview_opens": 5}))
        round_.requests, round_.combined_ordinary = [], False
        round_.parallel_repair = round_.parallel_ordinary = False
        round_.run.protected.differences.return_value = ()
        round_.result = {
            "status": "validated_preview",
            "new_style_issues": (),
            "validation": {
                "status": "no_new_drc_violations",
                "schematic_parity_checked": True,
                "candidate_unconnected": 5,
                "reference_comparison": {"status": "unchanged_sampled"},
            },
        }
        with (
            patch_routing("_validated_board"),
            patch_routing("_neutral_lookahead") as lookahead,
        ):
            round_.judge()
        self.assertFalse(round_.accepted)
        lookahead.assert_not_called()


if __name__ == "__main__":
    unittest.main()
