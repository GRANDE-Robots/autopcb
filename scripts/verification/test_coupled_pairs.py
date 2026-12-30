"""test_coupled_pairs.py: check which pairs of nets a run lists, with which dimensions,
why one is left alone, and that Apply accepts only pairs that the run drew.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import json
import tempfile
import unittest
from pathlib import Path

import pcbnew

from core.kicad_campaign import CampaignPlanner
from core.project import PROFILE_NAME
from pcb.net_routing.controller import (
    conflict_policy,
    encode_checkpoint,
    make_work_plan,
)
from pcb.net_routing.coupled_pairs import CoupledPairs, coupled_pairs, drawn_pairs
from pcb.net_routing.candidate_retention import retain_candidate
from pcb.net_routing.isolation import run_native
from pcb.net_routing.prepare import prepare_project
from pcb.net_routing.rules import RoutingRules
from pcb.route_optimizer import mm
from pcb.net_routing.runner import run_project
from pcb.net_routing.working_save import save_working
from verification import test_class_dimensions as class_fixtures
from verification import test_net_routing as net_fixtures
from verification.test_culprits import PouredBoardCase

PAIR = "D+", "D-"


class PairBoardCase(unittest.TestCase):
    """Builds boards with pairs of nets in KiCad net classes; lengths in mm."""

    SCOPE = ("Default", "CORE_SIGNAL")
    USB = {
        "clearance": 0.2,
        "track_width": 0.25,
        "diff_pair_width": 0.3,
        "diff_pair_gap": 0.15,
    }

    def setUp(self):
        """Make a folder for the projects."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def project(
        self, *pairs, classes=None, assigned=(("D*", "USB"),), scope=SCOPE, minima=None
    ) -> Path:
        """Save a project whose board has a pad at each end of every net of some pairs.

        Inputs:
            pairs: pairs of net names, D+ and D- without any.
            classes: values of net classes by name; one of None is left out.
            assigned: (net name pattern, net class) pairs.
            scope: the net classes of the policy's working scope, {} for an empty one
                and None for a policy without one.
            minima: board design-rule minima.
        Outputs:
            The path of the board.
        """
        source = class_fixtures.ClassDimensionTests().project(
            tempfile.mkdtemp(dir=self.folder), minima=minima, assigned=assigned
        )
        settings = source.with_suffix(".kicad_pro")
        project = json.loads(settings.read_text("utf-8"))
        for one in project["net_settings"]["classes"]:
            one.update((classes or {"USB": self.USB}).get(one["name"], {}))
            for name in [name for name, value in one.items() if value is None]:
                del one[name]
        settings.write_text(json.dumps(project), encoding="utf-8")
        if scope is not None:
            path = source.parent / "config" / "autopcb.json"
            policy = json.loads(path.read_text("utf-8"))
            policy["working_scope"] = scope and {
                "kind": "connectivity",
                "classes": scope,
                "manufacturing_approved": False,
            }
            path.write_text(json.dumps(policy), encoding="utf-8")
        board = pcbnew.LoadBoard(str(source))
        for row, names in enumerate(pairs or [PAIR]):
            for side, name in enumerate(names):
                board.Add(pcbnew.NETINFO_ITEM(board, name))
                for end, x in enumerate((9 + 2 * row, 9.8 + 2 * row)):
                    net_fixtures.NativeNetRoutingTests.add_pad(
                        board, f"P{row}{side}{end}", (x, 6 + side), net_name=name
                    )
        pcbnew.SaveBoard(str(source), board)
        return source


class CoupledPairsTests(PairBoardCase):
    """Tests of the pairs that are found on a board and of their dimensions."""

    def found(self, *pairs, declared=(), rules="", **options):
        """The records of a board that ``project`` builds, with every net open.

        Inputs:
            declared: pairs of net names that the project declares.
            rules: custom rules of the board.
        """
        source = self.project(*pairs, **options)
        if rules:
            source.with_suffix(".kicad_dru").write_text(f"(version 1){rules}")
        board = pcbnew.LoadBoard(str(source))
        return coupled_pairs(
            board,
            self.rules(board),
            declared,
            set(map(str, board.GetNetsByName())),
            set(),
        )

    @staticmethod
    def rules(board) -> RoutingRules:
        """The net classes and custom rules of a loaded board."""
        path = Path(board.GetFileName()).with_suffix(".kicad_dru")
        return RoutingRules.from_board(board, path)

    def test_custom_rules_give_a_pair_its_width_and_gap(self):
        (pair,) = self.found(
            rules="""(rule "pairs" (condition "A.inDiffPair('*')")
              (constraint track_width (min 0.15mm) (opt 0.18mm) (max 0.2mm))
              (constraint diff_pair_gap (min 0.16mm) (opt 0.17mm)))
            (rule "clearance" (constraint clearance (min 0.22mm)))
            (rule "between" (condition "AB.isCoupledDiffPair()")
              (constraint clearance (min 0.12mm)))"""
        )
        self.assertEqual(
            (pair["width_nm"], pair["gap_nm"], pair["between_nm"]),
            (180_000, 170_000, 120_000),
        )
        self.assertIsNone(pair["reason"])

    def test_a_rule_that_may_concern_a_pair_counts_where_it_asks_for_more(self):
        """The numbers of the nets decide it, and only KiCad knows them."""
        for limit, dimensions in (
            ("(constraint clearance (min 0.23mm))", (0.3, 0.23, 0.23)),
            ("(constraint clearance (min 0.12mm))", (0.3, 0.15, 0.15)),
            ("(constraint diff_pair_gap (min 0.24mm))", (0.3, 0.24, 0.15)),
            ("(constraint track_width (max 0.2mm))", (0.2, 0.15, 0.15)),
        ):
            with self.subTest(limit):
                (pair,) = self.found(
                    rules=f"""(rule "a" (condition "A.Net != 7") {limit})"""
                )
                self.assertEqual(
                    [pair[f"{name}_nm"] for name in ("width", "gap", "between")],
                    [mm(value) for value in dimensions],
                )

    def test_the_largest_gap_counts_the_rules_that_may_allow_more(self):
        tight = "(constraint diff_pair_gap (max 0.2mm))"
        near = "(constraint diff_pair_gap (max 1mm))"
        for rules, widest in (
            ("", None),
            (f'(rule "a" {tight})', 0.2),
            (f'(rule "a" (layer F.Cu) {tight})', 0.2),
            (
                f'(rule "a" {tight}) (rule "b" (condition "A.NetName == \'X\'") {near})',
                0.2,
            ),
            (
                f'(rule "a" {tight}) (rule "b" '
                f"(condition \"A.intersectsCourtyard('*')\") {near})",
                1,
            ),
        ):
            with self.subTest(rules):
                source = self.project()
                source.with_suffix(".kicad_dru").write_text(f"(version 1){rules}")
                found = self.rules(pcbnew.LoadBoard(str(source)))
                self.assertEqual(found.widest_gap(("D+", "D-")), widest and mm(widest))
                # KiCad's check knows only the pairs that it finds by their names.
                self.assertIsNone(found.widest_gap(("CANH", "CANL")))

    def test_a_custom_clearance_between_the_nets_widens_the_gap(self):
        (pair,) = self.found(
            rules='(rule "all" (constraint clearance (min 0.21mm)))',
        )
        self.assertEqual((pair["gap_nm"], pair["between_nm"]), (210_000, 210_000))

    def test_a_pair_with_other_sizes_on_the_back_is_left_to_the_user(self):
        (pair,) = self.found(
            rules="""(rule "back" (layer B.Cu)
              (constraint track_width (min 0.4mm)))"""
        )
        self.assertEqual(pair["reason"], CoupledPairs.SIDES)

    def test_another_clearance_on_the_back_alone_does_not_stop_a_pair(self):
        (pair,) = self.found(
            rules='(rule "back" (layer B.Cu) (constraint clearance (min 0.12mm)))'
        )
        self.assertIsNone(pair["reason"])
        self.assertEqual((pair["gap_nm"], pair["between_nm"]), (150_000, 150_000))

    def test_rules_for_vias_and_tracks_are_told_apart(self):
        for rule, between, to_mate, pitch in (
            ("A.Type == 'Track' && B.Type == 'Track'", 0.3, 0.45, 0.8),
            ("A.Type == 'Via' && B.Type == 'Track'", 0.15, 0.6, 0.8),
            ("A.Type == 'Via' && B.Type == 'Via'", 0.15, 0.45, 0.9),
        ):
            with self.subTest(rule):
                (pair,) = self.found(
                    rules=f"""(rule "a" (condition "{rule}")
                    (constraint clearance (min 0.3mm)))"""
                )
                self.assertEqual(
                    [
                        *(pair[f"{name}_nm"] for name in ("between", "mate")),
                        *(pair["vias_nm"][name] for name in ("to_mate", "pitch")),
                    ],
                    [mm(value) for value in (between, 0.15, to_mate, pitch)],
                )

    def test_a_pair_has_the_dimensions_of_its_class(self):
        self.assertEqual(
            self.found(),
            [
                {
                    "nets": ["D+", "D-"],
                    "width_nm": 300000,
                    "gap_nm": 150000,
                    "between_nm": 150000,
                    "mate_nm": 150000,
                    "clearance_nm": 200000,
                    "vias_nm": {
                        "size": 600000,
                        "drill": 300000,
                        "clearance": 200000,
                        "pitch": 800000,
                        "to_mate": 450000,
                    },
                    "reason": None,
                    "pending": True,
                    "retry_above_s": None,
                    "legs": [],
                    "unreached": {},
                }
            ],
        )

    def test_a_class_without_pair_dimensions_takes_them_from_default(self):
        (pair,) = self.found(classes={"USB": {}})
        self.assertEqual((pair["width_nm"], pair["gap_nm"]), (200000, 250000))
        # KiCad allows the gap, though the class asks for a clearance of 0.4 mm.
        self.assertEqual((pair["clearance_nm"], pair["between_nm"]), (400000, 250000))

    def test_a_pair_without_pair_dimensions_has_the_width_and_clearance_of_its_class(
        self,
    ):
        blank = {"diff_pair_width": None, "diff_pair_gap": None}
        (pair,) = self.found(
            classes={"Default": blank, "USB": {**self.USB, **blank, "clearance": 0.18}}
        )
        self.assertEqual((pair["width_nm"], pair["gap_nm"]), (250000, 180000))

    def test_dimensions_are_raised_to_the_board_s_minima(self):
        (pair,) = self.found(minima={"min_track_width": 0.35, "min_clearance": 0.22})
        self.assertEqual(
            [pair[f"{name}_nm"] for name in ("width", "gap", "between", "clearance")],
            [350000, 220000, 220000, 220000],
        )

    def test_the_vias_of_a_pair_keep_the_class_gap_and_the_board_s_minima(self):
        size = {"via_diameter": 0.5, "via_drill": 0.3}
        for values, minima, expected in (
            ({"diff_pair_via_gap": 0.3}, {}, (500000, 300000, 200000, 800000, 400000)),
            (
                {"diff_pair_via_gap": 0.1},
                {"min_hole_to_hole": 0.6, "min_hole_clearance": 0.4},
                (500000, 300000, 300000, 900000, 550000),
            ),
            (
                {},
                {"min_through_hole_diameter": 0.4, "min_via_annular_width": 0.15},
                (700000, 400000, 200000, 900000, 500000),
            ),
        ):
            with self.subTest(values=values, minima=minima):
                classes = {"USB": {**self.USB, **size, **values}}
                (pair,) = self.found(classes=classes, minima=minima)
                self.assertEqual(tuple(pair["vias_nm"].values()), expected)

    def test_nets_of_two_classes_share_the_larger_dimensions(self):
        (pair,) = self.found(
            assigned=(("D+", "USB"), ("D-", "OTHER_USB")),
            classes={
                "USB": self.USB,
                "OTHER_USB": {"diff_pair_width": 0.2, "diff_pair_gap": 0.18},
            },
        )
        self.assertEqual((pair["width_nm"], pair["gap_nm"]), (300000, 180000))
        self.assertEqual(pair["clearance_nm"], 400000)

    def test_a_class_without_pair_dimensions_keeps_its_own_track_width(self):
        (pair,) = self.found(
            ("BAT+", "BAT-"),
            assigned=(("BAT*", "POWER"),),
            classes={"POWER": {"track_width": 0.4}},
        )
        self.assertEqual((pair["width_nm"], pair["gap_nm"]), (400000, 250000))
        self.assertIsNone(pair["reason"])

    def test_the_track_width_of_default_does_not_make_a_pair_a_supply(self):
        (pair,) = self.found(
            classes={
                "Default": {"track_width": 0.25},
                "USB": {"diff_pair_width": 0.11, "diff_pair_gap": 0.13},
            },
            minima={"min_track_width": 0.1},
        )
        self.assertEqual((pair["width_nm"], pair["reason"]), (110000, None))

    def test_a_pair_that_kicad_does_not_know_keeps_the_class_clearance(self):
        names = "USB_DP", "USB_DM"
        (pair,) = self.found(names, declared=[names], assigned=(("USB*", "USB"),))
        self.assertEqual(pair["nets"], list(names))
        self.assertEqual((pair["gap_nm"], pair["between_nm"]), (200000, 200000))

    def test_only_names_that_kicad_knows_make_an_undeclared_pair(self):
        found = self.found(
            ("CLK_N0", "CLK_P0"),
            ("d_p", "d_n"),
            ("USB_DP", "USB_DM"),
            assigned=[(name, "USB") for name in ("CLK*", "d_*", "USB*")],
        )
        self.assertEqual([pair["nets"] for pair in found], [["CLK_P0", "CLK_N0"]])

    def test_a_pair_in_the_scope_is_listed_only_when_it_is_declared(self):
        pairs = ("A+", "A-"), PAIR
        found = self.found(*pairs, assigned=(), declared=[PAIR])
        self.assertEqual([pair["nets"] for pair in found], [list(PAIR)])

    def test_a_declared_pair_is_listed_once(self):
        found = self.found(declared=[PAIR[::-1]])
        self.assertEqual([pair["nets"] for pair in found], [["D-", "D+"]])

    def test_a_policy_without_a_scope_lists_only_declared_pairs(self):
        for scope in (None, {}):
            with self.subTest(scope=scope):
                pairs = ("A+", "A-"), PAIR
                found = self.found(*pairs, scope=scope, declared=[PAIR])
                self.assertEqual([pair["nets"] for pair in found], [list(PAIR)])

    def test_usb_data_is_a_pair_though_the_scope_lists_it(self):
        found = self.found(
            assigned=(("D*", "USB_DATA"),), scope=("Default", "USB_DATA")
        )
        self.assertEqual([pair["nets"] for pair in found], [list(PAIR)])

    def test_nets_that_look_like_a_supply_have_to_be_declared(self):
        supply = {"POWER": {"track_width": 1.0}}
        names = "V+", "V-"
        for declared, reason in (
            ((), CoupledPairs.SUPPLY),
            ([names], None),
        ):
            with self.subTest(declared=declared):
                (pair,) = self.found(
                    names,
                    declared=declared,
                    assigned=(("V*", "POWER"),),
                    classes=supply,
                )
                self.assertEqual(
                    (pair["reason"], pair["pending"]), (reason, bool(declared))
                )

    def test_pairs_that_need_no_route_or_may_have_none_are_left_out(self):
        board = pcbnew.LoadBoard(str(self.project()))
        for opened, left_out, count in (
            ({"D-"}, {"SIGNAL"}, 1),
            ({"SIGNAL"}, set(), 0),
            (set(PAIR), {"D-"}, 0),
        ):
            with self.subTest(opened=opened, left_out=left_out):
                found = coupled_pairs(board, self.rules(board), (), opened, left_out)
                self.assertEqual(len(found), count)

    def test_a_pair_with_copper_of_its_own_stays_as_it_is(self):
        board = pcbnew.LoadBoard(str(self.project()))
        for kind in (pcbnew.PCB_TRACK, pcbnew.PCB_VIA, pcbnew.ZONE):
            with self.subTest(kind=kind):
                item = kind(board)
                item.SetLayer(pcbnew.F_Cu)
                board.Add(item)
                item.SetNetCode(board.FindNet("D-").GetNetCode())
                (pair,) = coupled_pairs(board, self.rules(board), (), set(PAIR), set())
                self.assertEqual(pair["reason"], CoupledPairs.DRAWN)
                board.Remove(item)


class ReportedPairTests(PairBoardCase):
    """Tests of what a run says about its pairs."""

    WAITS = "differential pair D+ / D-: waits for its turn as a coupled pair"
    MATE = (
        "belongs to a differential pair; declare the pair in autopcb.project.json, "
        "with high_speed_reviewed set to true, and let route use both nets"
    )

    @staticmethod
    def declare(source: Path) -> None:
        """Declare D+ and D- in the profile beside a board."""
        (source.parent / PROFILE_NAME).write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "high_speed_reviewed": True,
                    "differential_pairs": [PAIR],
                }
            ),
            encoding="utf-8",
        )

    def test_a_plan_names_the_pair_and_why_it_stays_open(self):
        source = self.project(assigned=())
        self.declare(source)
        prepared = run_native(prepare_project, source.parent)
        self.assertEqual(prepared["reference_copper"]["high_speed_nets"], [*PAIR])
        (pair,) = prepared["coupled_pairs"]
        self.assertEqual(pair["nets"], [*PAIR])
        for change, text in (
            ({}, self.WAITS),
            ({"reason": "no way"}, "differential pair D+ / D-: no way"),
            (
                {"legs": [{}]},
                "differential pair D+ / D-: its tracks are drawn; a pad is still open",
            ),
            (
                {
                    "legs": [{}],
                    "unreached": {"U2": "no way", "J3": "no room", "U4": "no way"},
                },
                "differential pair D+ / D-: its tracks do not reach U2, U4: no way; "
                "J3: no room",
            ),
        ):
            with self.subTest(change=change):
                policy = conflict_policy({}, prepared["drc"], [{**pair, **change}])
                blocked = make_work_plan(prepared, policy)["blocked_nets"]
                self.assertEqual(blocked, dict.fromkeys(PAIR, text))

    def test_a_declared_pair_that_route_may_not_use_keeps_the_true_reason(self):
        source = self.project()
        self.declare(source)
        excluded = "excluded by routing policy"
        file = source.parent / "config" / "autopcb.json"
        for nets, texts in (
            (PAIR, dict.fromkeys(PAIR, excluded)),
            (("D+",), {"D+": excluded, "D-": self.MATE}),
        ):
            with self.subTest(nets=nets):
                policy = json.loads(file.read_text("utf-8"))
                policy["exclude_nets"] = [*nets]
                file.write_text(json.dumps(policy), encoding="utf-8")
                prepared = run_native(prepare_project, source.parent)
                self.assertEqual(prepared["coupled_pairs"], [])
                self.assertEqual(
                    make_work_plan(prepared, policy)["blocked_nets"], texts
                )

    def test_single_tracks_leave_two_parts_alone_that_the_legs_miss_together(self):
        source = self.project()
        prepared = run_native(prepare_project, source.parent)
        (pair,) = prepared["coupled_pairs"]
        pair.update(legs=[{}], unreached={"R1 and R2": "no way", "J3": "no way"})
        policy = conflict_policy({}, prepared["drc"], [pair])
        request = make_work_plan.pair(prepared, policy, pair)
        self.assertEqual(request["leave_open"], ["R1", "R2", "J3"])

    def state(self, project: Path, run_id: str) -> dict:
        """The saved state of a run; its file is ``record``."""
        self.record = project / "results" / "autoroute" / f"{run_id}.json"
        return json.loads(self.record.read_text("utf-8"))

    def test_a_run_keeps_its_pairs_and_their_reasons(self):
        project = self.project().parent
        run_id = run_project(project, max_rounds=0)["run_id"]
        state = self.state(project, run_id)
        self.assertEqual(state["blocked_nets"], dict.fromkeys(PAIR, self.WAITS))

        state["queue"] = []
        state["coupled_pairs"][0].update(reason="no way", pending=False)
        self.record.write_text(json.dumps(state), encoding="utf-8")
        resumed = run_project(project, resume=run_id, max_rounds=0)
        text = "differential pair D+ / D-: no way"
        self.assertEqual(resumed["blocked_nets"], dict.fromkeys(PAIR, text))

        renewed = run_project(project, renew=run_id, max_rounds=0)
        self.assertEqual(renewed["blocked_nets"], dict.fromkeys(PAIR, self.WAITS))

    def test_a_run_from_before_pairs_were_listed_goes_on(self):
        project = self.project().parent
        run_id = run_project(project, max_rounds=0)["run_id"]
        state = self.state(project, run_id)
        del state["coupled_pairs"]
        self.record.write_text(json.dumps(state), encoding="utf-8")
        resumed = run_project(project, resume=run_id, max_rounds=1)
        self.assertLess(resumed["best_preview_opens"], state["best_preview_opens"])

    def drafted(
        self, *nets: str, claimed=(PAIR,), classes=("USB", "USB_DATA"), values=None
    ) -> tuple[Path, str, dict]:
        """Save a run whose preview has a track between the pads of some nets.

        The board has the pair D+ / D-, and the nets X1 and X2 that KiCad does not
        pair, in two classes that the scope leaves out.

        Inputs:
            nets: names of the nets with a track.
            claimed: pairs that the record of the run gives a leg.
            classes: the net class of D+ and D-, and that of X1 and X2.
            values: as ``classes`` for ``project``.
        Outputs:
            The project, the run's ID and its state.
        """
        source = self.project(
            PAIR,
            ("X1", "X2"),
            assigned=tuple(zip(("D*", "X*"), classes)),
            classes=values,
        )
        project = source.parent
        run_id = run_project(project, max_rounds=0)["run_id"]
        state = self.state(project, run_id)
        at = {"D+": (9, 6), "D-": (9, 7), "X1": (11, 6), "X2": (11, 7)}
        tracks = [
            track
            for net in nets
            for track in PouredBoardCase.tracks(
                net, (at[net], (at[net][0] + 0.8, at[net][1]))
            )
        ]
        old, (pair,) = state["checkpoint"], state["coupled_pairs"]
        state.update(
            checkpoint=encode_checkpoint(
                CampaignPlanner(project).plan("pcb", tracks).after,
                old["inputs"],
                old["tools"],
                old["policy"],
            ),
            best_preview_opens=state["best_preview_opens"] - len(nets),
            accepted_preview_batches=1,
            coupled_pairs=[
                {**pair, "nets": [*names], "pending": False, "legs": [{}]}
                for names in claimed
            ],
        )
        self.record.write_text(json.dumps(state), encoding="utf-8")
        return project, run_id, state

    def test_apply_saves_the_tracks_of_a_pair_that_the_run_drew(self):
        # The nets of USB_DATA are high-speed nets, which have checks of their own.
        for classes in (("USB", "USB_DATA"), ("USB_DATA", "USB")):
            with self.subTest(classes=classes):
                project, run_id, _ = self.drafted(*PAIR, classes=classes)
                save_working(project, run_id, apply=True, progress=lambda _: None)
                (saved,) = project.glob("*.kicad_pcb")
                board = pcbnew.LoadBoard(str(saved))
                self.assertEqual({t.GetNetname() for t in board.GetTracks()}, {*PAIR})
                state = self.state(project, run_id)
                self.assertEqual(state["coupled_pairs"], [])
                self.assertEqual({*state["blocked_nets"]}, {"X1", "X2"})

    def test_apply_refuses_other_tracks_of_nets_outside_the_scope(self):
        for nets, claimed in ((("X1",), [PAIR, ("X1", "X2")]), (PAIR, [])):
            with self.subTest(nets=nets, claimed=claimed):
                project, run_id, _ = self.drafted(*nets, claimed=claimed)
                with self.assertRaisesRegex(
                    RuntimeError,
                    f"changed nets: {', '.join(nets)}".replace("+", r"\+"),
                ):
                    save_working(project, run_id, progress=lambda _: None)

    def test_apply_refuses_the_tracks_of_a_pair_that_the_saved_board_leaves_to_you(
        self,
    ):
        supply = {"USB": {"track_width": 1.0}}
        project, run_id, _ = self.drafted(*PAIR, values=supply)
        with self.assertRaisesRegex(RuntimeError, r"changed nets: D\+, D-"):
            save_working(project, run_id, progress=lambda _: None)

    def test_a_retained_candidate_keeps_the_tracks_of_a_pair(self):
        project, run_id, _ = self.drafted(*PAIR)
        (saved,) = project.glob("*.kicad_pcb")
        with self.assertRaisesRegex(RuntimeError, "changed a differential pair"):
            retain_candidate(project, run_id, saved, engine="native-zone-stitch")

    def test_a_renewed_run_keeps_the_pairs_that_it_drew(self):
        project, run_id, state = self.drafted(*PAIR, claimed=[PAIR, ("X1", "X2")])
        # The board no longer lists the pair, whose nets are connected.
        state["coupled_pairs"][1].update(reason="no way", legs=[])
        self.record.write_text(json.dumps(state), encoding="utf-8")
        renewed = run_project(project, renew=run_id, max_rounds=0)
        state = self.state(project, renewed["run_id"])
        (pair,) = state["coupled_pairs"]
        self.assertEqual((pair["nets"], pair["legs"]), ([*PAIR], [{}]))
        self.assertEqual(drawn_pairs(state), {*PAIR})

    def test_an_applied_preview_still_says_why_a_pair_is_open(self):
        project = self.project().parent
        run_id = run_project(project, max_rounds=0)["run_id"]
        state = self.state(project, run_id)
        state["coupled_pairs"][0].update(reason="no way", pending=False)
        self.record.write_text(json.dumps(state), encoding="utf-8")
        run_project(project, resume=run_id, max_rounds=1)
        save_working(project, run_id, apply=True, progress=lambda _: None)
        applied = self.state(project, run_id)
        self.assertEqual(applied["coupled_pairs"], state["coupled_pairs"])
        text = "differential pair D+ / D-: no way"
        self.assertEqual(applied["blocked_nets"], dict.fromkeys(PAIR, text))


if __name__ == "__main__":
    unittest.main()
