"""test_take_back.py: check which drafted copper goes again, that saved copper stays, and
that a run keeps the result only when it is better.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import json
import multiprocessing
import os
import shutil
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pcbnew

from core.kicad_campaign import CampaignPlanner
from core.native_command import NativeResourceError
from pcb.net_routing import (
    branch_checks,
    controller,
    isolation,
    protection,
    resume_check,
    round_queue,
    run_status,
    runner,
    search_round,
    take_back_round,
)
from pcb.net_routing.controller import encode_checkpoint
from pcb.net_routing.mend import added
from pcb.net_routing.open_ends import OpenEnds
from pcb.net_routing.recovery import RecoveryPolicy
from pcb.net_routing.take_back import (
    DraftedCopper,
    NextConnection,
    TakeBackTurns,
    TrimmedDraft,
    take_back,
)
from verification import test_autoroute_single as single_fixtures
from verification.test_culprits import PouredBoardCase
from verification.routing_patches import patch_routing


class DraftedCopperTests(PouredBoardCase):
    """Tests of a draft on a board with the saved nets SIGNAL, OTHER and GND."""

    def draft(self, *changes: dict) -> Path:
        """Save a draft with some changes in a folder of its own."""
        folder = self.folder / "draft"
        shutil.copytree(self.folder, folder, ignore=lambda *_: ["draft"])
        board = folder / self.source.name
        board.write_bytes(CampaignPlanner(folder).plan("pcb", list(changes)).after)
        return board

    def left(self, draft: Path, *places, reach: float = 1, fixed=()) -> set[str] | None:
        """The UUIDs of the tracks and vias left without the branches near places.

        Inputs:
            places: points in mm.
            reach: distance around them in mm.
            fixed: nets whose drafted copper stays.
        """
        ends = [pcbnew.VECTOR2I_MM(*place) for place in places]
        copper = DraftedCopper(self.source, draft, fixed)
        if not copper.known():
            return None
        board, self.nets = copper.only(copper.outside(copper.around(ends, reach)))
        self.result = self.folder / "result.kicad_pcb"
        self.result.write_bytes(board)
        tracks = pcbnew.LoadBoard(str(self.result)).GetTracks()
        return {item.m_Uuid.AsString() for item in tracks}

    def test_only_the_branches_near_a_place_go(self):
        near = self.tracks("SIGNAL", self.DIRECT)
        beside = self.tracks("OTHER", self.LOOP)
        draft = self.draft(*near, *beside)
        self.assertEqual(self.left(draft, (2, 3)), set(added(beside)))
        self.assertEqual(self.nets, ("SIGNAL",))

    def test_the_reach_grows_until_it_meets_drafted_copper(self):
        near = self.tracks("SIGNAL", self.DIRECT)
        beside = self.tracks("OTHER", self.LOOP)
        draft = self.draft(*near, *beside)
        self.assertEqual(self.left(draft, (3, 7), reach=0.1), set(added(beside)))

    def test_a_board_without_drafted_copper_has_nothing_to_take_back(self):
        self.saved_tracks("SIGNAL", self.DIRECT)
        self.assertIsNone(self.left(self.draft(), (2, 3)))

    def test_a_reach_beyond_the_board_takes_all_drafted_copper_back(self):
        draft = self.draft(*self.tracks("SIGNAL", self.DIRECT))
        self.assertEqual(self.left(draft, (3, 7), reach=2.0**40), set())

    def test_the_drafted_copper_of_a_fixed_net_stays(self):
        beside = self.tracks("OTHER", self.LOOP)
        draft = self.draft(*self.tracks("SIGNAL", self.DIRECT), *beside)
        left = self.left(draft, (3, 7), reach=2.0**40, fixed={"OTHER"})
        self.assertEqual(left, set(added(beside)))
        self.assertEqual(self.nets, ("SIGNAL",))

    def test_a_draft_with_copper_of_fixed_nets_only_has_nothing_to_take_back(self):
        draft = self.draft(*self.tracks("SIGNAL", self.DIRECT))
        self.assertIsNone(self.left(draft, (2, 3), fixed={"SIGNAL"}))

    def test_the_box_spans_both_ends_of_an_open_connection(self):
        draft = self.draft(
            *self.tracks("SIGNAL", self.DIRECT), *self.tracks("OTHER", self.LOOP)
        )
        self.assertEqual(self.left(draft, (3, 7), (14.5, 3), reach=0.1), set())

    def test_a_branch_that_leads_nowhere_without_the_others_goes_too(self):
        self.pads(("J10", (8, 7), "SIGNAL"))
        stem = self.tracks("SIGNAL", ((2, 2), (5, 5)))
        around = ((8, 5), (5, 5), (4, 6), (4, 6.5), (4.5, 7), (8, 7))
        ways = self.tracks("SIGNAL", around)
        draft = self.draft(*stem, *ways)
        self.assertEqual(self.left(draft, (2, 2)), set(added(ways)))
        # Without the way to J10, the stem still joins J1 and J2.
        self.assertEqual(len(self.left(draft, (8, 7))), 2)
        self.assertEqual(self.left(draft, (8, 5), (8, 7), reach=0.1), set())

    def test_tracks_that_join_a_cut_pour_stay_with_the_track_that_cuts_it(self):
        cut = self.tracks("OTHER", self.LOOP)
        under = self.tracks("GND", ((10, 6), (13, 6), (16, 6)), "B.Cu")
        joined = [self.via("GND", (10, 6)), *under, self.via("GND", (16, 6))]
        apart = self.tracks("SIGNAL", self.DIRECT)
        draft = self.draft(*cut, *joined, *apart)
        self.assertEqual(self.left(draft, (2, 3)), set(added([*cut, *joined])))
        # A part of the way that joins the pour is of no use.
        self.assertEqual(
            self.left(draft, (10, 6), reach=0.1), set(added([*cut, *apart]))
        )

    def test_links_through_a_pour_that_touches_no_saved_copper_stay(self):
        board = pcbnew.LoadBoard(str(self.source))
        for zone in board.Zones():
            zone.SetLayer(pcbnew.B_Cu)
        pcbnew.SaveBoard(str(self.source), board)
        links = [
            change
            for x in (12, 17)
            for change in (
                *self.tracks("GND", ((x, 4), (x, 6))),
                self.via("GND", (x, 6)),
            )
        ]
        draft = self.draft(*links, *self.tracks("SIGNAL", self.DIRECT))
        self.assertEqual(self.left(draft, (2, 3)), set(added(links)))
        # A single link to the pour joins nothing.
        self.assertEqual(self.left(draft, (2, 3), (12, 6)), set())

    def test_a_saved_track_that_the_draft_divided_is_whole_again(self):
        (saved,) = self.saved_tracks("SIGNAL", ((2, 2), (5, 5)))
        self.pads(("J10", (4, 7), "SIGNAL"))
        halves = self.tracks("SIGNAL", ((2, 2), (4, 4), (5, 5)))
        way = self.tracks("SIGNAL", ((4, 4), (4, 7)))
        draft = self.draft(self.removal(saved), *halves, *way)
        self.assertEqual(self.left(draft, (4, 7)), {saved})
        self.assertIn(saved, self.result.read_text(encoding="utf-8"))

    def test_a_draft_that_replaced_saved_copper_stays_as_it_is(self):
        (saved,) = self.saved_tracks("SIGNAL", ((2, 2), (5, 5)))
        way = self.tracks("SIGNAL", ((2, 2), (2, 5), (8, 5)))
        draft = self.draft(self.removal(saved), *way)
        self.assertIsNone(self.left(draft, (2, 3)))

    def test_a_draft_with_a_moved_part_stays_as_it_is(self):
        draft = self.draft(*self.tracks("SIGNAL", self.DIRECT))
        board = pcbnew.LoadBoard(str(draft))
        board.FindFootprintByReference("J4").Move(pcbnew.VECTOR2I(100000, 0))
        pcbnew.SaveBoard(str(draft), board)
        self.assertIsNone(self.left(draft, (2, 3)))


class OpenConnectionTests(PouredBoardCase):
    """Tests of the choice of the open connection to plan again next."""

    def uuid(self, reference: str) -> str:
        """The UUID of a part's only pad on the saved board."""
        board = pcbnew.LoadBoard(str(self.source))
        (pad,) = board.FindFootprintByReference(reference).Pads()
        return pad.m_Uuid.AsString()

    def choices(self, *connections, tries=None, blocked=()):
        """The key, the ends in mm and the reach of each choice, the next one first.

        Inputs:
            connections: the UUIDs of the ends of each open connection.
        """
        board = pcbnew.LoadBoard(str(self.source))
        items = [
            [{"uuid": uuid, "pos": {"x": 0, "y": 0}} for uuid in ends]
            for ends in connections
        ]
        choices = NextConnection(OpenEnds(board), blocked)(items, tries or {})
        return [
            (key, [(pcbnew.ToMM(end.x), pcbnew.ToMM(end.y)) for end in ends], reach)
            for key, ends, reach, _tries in choices
        ]

    def test_the_shortest_of_the_connections_tried_least_is_next(self):
        far = self.uuid("J1"), self.uuid("J4")
        near = self.uuid("J1"), self.uuid("J2")
        found = self.choices(far, near)
        self.assertEqual(
            [(set(key.split()) == set(near), reach) for key, _, reach in found[:4]],
            [(True, 2), (False, 2), (True, 4), (False, 4)],
        )
        self.assertEqual(found[0][0], self.choices(near[::-1])[0][0], "one key")
        (first, *_), (second, *_) = found[:2]
        self.assertEqual(self.choices(far, near, tries={first: 1}), found[1:])
        self.assertEqual(
            self.choices(far, near, tries={first: 1, second: 1}), found[2:]
        )

    def test_the_choices_end_with_the_whole_board(self):
        found = self.choices((self.uuid("J1"), self.uuid("J2")))
        self.assertEqual([reach for _, _, reach in found], [2**n for n in range(1, 11)])
        self.assertGreaterEqual(found[-1][2], DraftedCopper.WHOLE_BOARD_MM)

    def test_a_connection_lies_between_the_nearest_ends_of_its_copper(self):
        (track,) = self.saved_tracks("SIGNAL", ((7, 4), (4, 4)))
        _key, ends, _reach = self.choices((self.uuid("J1"), track))[0]
        self.assertEqual(ends, [(2, 2), (4, 4)])

    def test_a_pour_has_no_place_of_its_own(self):
        board = pcbnew.LoadBoard(str(self.source))
        zone = next(iter(board.Zones())).m_Uuid.AsString()
        pad = self.uuid("J1")
        _key, ends, _reach = self.choices((zone, pad))[0]
        self.assertEqual(ends, [(2, 2), (2, 2)])
        self.assertEqual(self.choices((zone, zone)), [])

    def test_nets_that_the_run_may_not_route_are_left_out(self):
        signal = self.uuid("J1"), self.uuid("J2")
        other = self.uuid("J3"), self.uuid("J4")
        found = self.choices(signal, other, blocked=("SIGNAL",))
        self.assertEqual({key for key, *_ in found}, {" ".join(sorted(other))})
        self.assertEqual(self.choices(signal, blocked=("SIGNAL",)), [])


class TakeBackTests(PouredBoardCase):
    """Tests of what is taken back from the same draft again and again."""

    def trims(self, tracks: list[dict], *connections) -> list[TrimmedDraft]:
        """What rounds take back from a draft until there is nothing new.

        Inputs:
            tracks: the drafted copper.
            connections: the parts of the pads, or ZONE, that each open one would join.
        """
        folder = self.folder / "draft"
        shutil.copytree(self.folder, folder, ignore=lambda *_: ["draft"])
        draft = folder / self.source.name
        draft.write_bytes(CampaignPlanner(folder).plan("pcb", tracks).after)
        board = pcbnew.LoadBoard(str(draft))
        uuids = {
            part.GetReference(): next(iter(part.Pads())).m_Uuid.AsString()
            for part in board.GetFootprints()
        }
        uuids.update(ZONE=next(iter(board.Zones())).m_Uuid.AsString())
        items = [[{"uuid": uuids[end]} for end in ends] for ends in connections]
        tries, found = {}, []
        while trims := take_back(
            self.source, draft, items, tries, [one.digest for one in found], (), (), 1
        ):
            tries[trims[0].connection] = trims[0].tries
            found += trims
        together = take_back(self.source, draft, items, {}, (), (), (), len(found) + 1)
        self.assertEqual(
            [one.digest for one in together], [one.digest for one in found]
        )
        blocked = {net for trimmed in found for net in trimmed.beside}
        self.assertEqual(
            take_back(self.source, draft, items, {}, (), blocked, (), 1), ()
        )
        return found

    def test_the_same_copper_is_taken_back_only_once(self):
        tracks = self.tracks("SIGNAL", self.DIRECT)
        tracks += self.tracks("OTHER", self.LOOP)
        found = self.trims(tracks, ("J1", "J2"))
        self.assertEqual(
            [one.nets for one in found], [("SIGNAL",), ("OTHER", "SIGNAL")]
        )

    def test_the_same_copper_goes_again_for_a_net_that_was_not_planned(self):
        self.pads(("N1", (12, 6), "NEAR"), ("N2", (13, 6), "NEAR"))
        self.pads(("F1", (24, 2), "FAR"), ("F2", (24, 7), "FAR"))
        found = self.trims(
            self.tracks("GND", ((11, 5), (25, 5))), ("N1", "N2"), ("F1", "F2")
        )
        self.assertEqual({one.nets for one in found}, {("GND",)})
        self.assertEqual(
            [one.beside for one in found], [("NEAR",), ("FAR",), ("FAR", "NEAR")]
        )

    def test_a_connection_of_two_zones_is_planned_with_every_other(self):
        found = self.trims(
            self.tracks("OTHER", self.LOOP), ("J1", "J2"), ("ZONE", "ZONE")
        )
        self.assertEqual([one.beside for one in found], [("GND", "SIGNAL")])


class TakeBackTurnsTests(unittest.TestCase):
    """Tests of the turns that ordinary and take-back rounds take."""

    def turns(self, **state) -> TakeBackTurns:
        """The turns of a run whose rounds that plan the whole board are over."""
        return TakeBackTurns(
            {
                "best_preview_opens": 2,
                "accepted_preview_batches": 1,
                "queue": [[{"nets": [{"name": "A"}]}]],
                "take_back": TakeBackTurns.begin(False, RecoveryPolicy()),
                **state,
            }
        )

    def test_a_round_that_brings_nothing_gives_the_turn_to_the_other_kind(self):
        turns, kinds = self.turns(), []
        # Ordinary rounds help twice, then those that take copper back once.
        for helps in (True, True, False, True, False, False, False, False, False):
            taken = turns.due()
            kinds.append("back" if taken else "ordinary")
            (turns.helped if helps else turns.failed)(taken)
        self.assertEqual(
            kinds,
            ["ordinary"] * 3 + ["back"] * 2 + ["ordinary", "back", "ordinary", "back"],
        )
        turns.failed(False)
        self.assertFalse(turns.due(), "three tries in a row brought nothing")
        turns.renew()
        self.assertTrue(turns.due())
        turns.helped(False)
        self.assertFalse(turns.due(), "the kind that helped goes on")

    def test_an_accepted_preview_forgets_what_was_taken_back_before(self):
        turns = self.turns()
        turns.tried("x y", 2, "a digest")
        self.assertEqual((turns.tries, turns.seen), ({"x y": 2}, ["a digest"]))
        turns.renew()
        self.assertEqual(turns.seen, ["a digest"])
        turns.helped(True)
        self.assertEqual((turns.tries, turns.seen), ({"x y": 2}, []))

    def test_no_copper_is_taken_back_when_nothing_is_left_to_take(self):
        turns = self.turns()
        turns.failed(False)
        turns.exhausted()
        self.assertFalse(turns.due())

    def test_an_empty_queue_leaves_the_turn_to_the_rounds_that_take_copper_back(self):
        turns, kinds = self.turns(queue=[]), []
        while turns.due():
            kinds.append("back")
            turns.failed(True)
        self.assertEqual(kinds, ["back"] * 3)
        state = {**turns.state, "take_back": {"next": False, "failed": 2}}
        self.assertEqual(run_status.PreviewStatus.stopped(state), "paused")
        self.assertEqual(run_status.PreviewStatus.stopped(turns.state), "stalled")

    def test_copper_goes_back_only_where_a_plan_of_the_whole_board_can_follow(self):
        joint = [{"nets": [{"name": "A"}], "joint": True}]
        for other in (
            {},
            {"queue": [joint]},
            {"best_preview_opens": 0},
            {"accepted_preview_batches": 0},
            {"external_provenance": {"engine": "native-via-prune"}},
            {"take_back": None},
        ):
            with self.subTest(other=other):
                turns = self.turns(**other)
                turns.failed(False)
                self.assertEqual(turns.due(), not other)
        greedy = RecoveryPolicy(rip_up_candidates=0)
        self.assertIsNone(TakeBackTurns.begin(True, RecoveryPolicy()))
        self.assertIsNone(TakeBackTurns.begin(False, greedy))
        self.assertIsNotNone(TakeBackTurns.begin(False, RecoveryPolicy()))


class TakeBackRoundTests(unittest.TestCase):
    """Tests of a run whose drafted track of OTHER shuts the pad J2 of SIGNAL in."""

    RING = (
        *((20, 2), (18.7, 0.7), (5.3, 0.7), (5, 1), (5, 7), (5.3, 7.3)),
        *((23.7, 7.3), (26, 5)),
    )

    def setUp(self):
        """Save the project and a paused run with the draft."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.source = single_fixtures.SingleNetSearchTests().project(self.folder)
        self.run_id = runner.run_project(self.folder, max_rounds=0, workers=2)["run_id"]
        self.path = self.folder / "results" / "autoroute" / f"{self.run_id}.json"
        changes = PouredBoardCase.tracks("OTHER", self.RING)
        self.draft = CampaignPlanner(self.folder).plan("pcb", changes).after
        state = self.state()
        old = state["checkpoint"]
        state.update(
            queue=[batch for batch in state["queue"] if "joint" not in batch[0]],
            checkpoint=encode_checkpoint(
                self.draft, old["inputs"], old["tools"], old["policy"]
            ),
            best_preview_opens=1,
            accepted_preview_batches=1,
        )
        state["take_back"]["next"] = True
        self.path.write_text(json.dumps(state), encoding="utf-8")

    def state(self) -> dict:
        """The saved state of the run."""
        return json.loads(self.path.read_text(encoding="utf-8"))

    def resumed(self) -> dict:
        """The status of the run after one more round."""
        return runner.run_project(
            self.folder, resume=self.run_id, max_rounds=1, workers=2
        )

    def assert_draft_retained(self, reason: str):
        """Check that a round brought nothing, for one reason, and kept the draft."""
        before = self.state()["checkpoint"]["candidate_sha256"]
        result = self.resumed()
        state = self.state()
        self.assertEqual(state["checkpoint"]["candidate_sha256"], before)
        self.assertEqual(result["best_preview_opens"], 1)
        self.assertEqual(result["attempted_rounds"], 1)
        self.assertIn(reason, json.dumps(result["last_result"]))
        self.assertEqual(state["take_back"]["failed"], 1)
        self.assertEqual(list(state["take_back"]["tries"].values()), [1])
        self.assertTrue(state["queue"])

    def test_a_track_in_the_way_is_taken_back_and_routed_anew(self):
        saved = self.source.read_bytes()
        result = self.resumed()
        self.assertEqual(result["last_result"]["outcome"], "accepted_preview")
        self.assertEqual(result["best_preview_opens"], 0)
        self.assertEqual(result["attempted_rounds"], 1)
        self.assertEqual(result["status"], "preview_zero_opens")
        self.assertEqual(self.source.read_bytes(), saved)
        self.assertNotIn("take_back", result)

    def planned(self, nets: tuple[str, ...], beside: tuple[str, ...]):
        """The nets and the result of a round that takes all drafted copper back.

        Inputs:
            nets: nets that lost copper.
            beside: nets with an open end near it.
        """
        trimmed = TrimmedDraft(
            self.source.read_bytes(), nets, beside, "x y", 1, "digest"
        )
        native, plan = isolation.run_native, controller.make_work_plan

        def trim(function, *arguments, **options):
            """Return that draft, and run all else."""
            if function is take_back:
                return (trimmed,)
            return native(function, *arguments, **options)

        with (
            patch_routing("run_native", side_effect=trim),
            patch_routing("make_work_plan", side_effect=plan) as planner,
        ):
            result = self.resumed()
        return planner.call_args_list[0].kwargs["together"], result

    def test_only_nets_that_lost_copper_or_are_open_beside_it_are_planned(self):
        together, result = self.planned(("OTHER",), ("SIGNAL",))
        self.assertEqual(together, {"OTHER", "SIGNAL"})
        self.assertEqual(result["best_preview_opens"], 0)

    def test_a_single_net_gets_a_plan_of_its_own(self):
        together, result = self.planned(("SIGNAL",), ("SIGNAL",))
        self.assertEqual(together, {"SIGNAL"})
        # Its connection is found, and OTHER has lost its own.
        self.assertEqual(result["best_preview_opens"], 1)
        attempts = result["last_result"]["attempts"]
        self.assertEqual(attempts[0]["status"], "geometric_candidate_only")

    def test_a_branch_that_is_no_better_leaves_the_draft(self):
        nothing = {"opening": [], "rounds": [], "island_counts": {}}
        with patch_routing("make_work_plan", return_value=nothing):
            self.assert_draft_retained("no improvement in connectivity")

    def test_a_branch_that_a_check_refuses_leaves_the_draft_and_the_run(self):
        check = resume_check.verify_resume_board

        def refuse(snapshot, *arguments, **options):
            """Refuse every board but the retained draft."""
            if snapshot.board_path.read_bytes() != self.draft:
                raise RuntimeError("a new finding")
            return check(snapshot, *arguments, **options)

        with patch_routing("verify_resume_board", side_effect=refuse):
            self.assert_draft_retained("a new finding")

    def test_a_branch_that_a_plan_refuses_leaves_the_draft_and_the_run(self):
        error = ValueError("an island has no access")
        with patch_routing("make_work_plan", side_effect=error):
            self.assert_draft_retained("an island has no access")

    def test_a_run_out_of_memory_stops(self):
        error = NativeResourceError("no memory")
        with (
            patch_routing("make_work_plan", side_effect=error),
            self.assertRaises(MemoryError),
        ):
            self.resumed()
        self.assertEqual(self.state()["status"], "resource_blocked")

    def prepared(self, errors: list[int], measured=(0, 5, 0)) -> tuple[bytes, dict]:
        """The branch that a round puts trims on, and the state of the run after it.

        Inputs:
            errors: the native errors of the trims, in the order of their choice.
            measured: those of the boards that the run retained, the saved one first.
        Outputs:
            The number of the trim on the branch as its only byte, and the state.
        """
        trims = [
            TrimmedDraft(bytes([n]), ("A",), ("A",), "x y", n, str(n))
            for n in range(len(errors))
        ]
        state = {
            "open_items": [],
            "blocked_nets": {},
            "progress_samples": [{"other_errors": n} for n in measured],
            "take_back": {"next": True, "failed": 0, "tries": {}, "seen": []},
        }
        board = self.folder / "branch.kicad_pcb"
        round_ = take_back_round.TakeBackRound(
            SimpleNamespace(
                state=state,
                snapshot=SimpleNamespace(source=None, board_path=None),
                stage=lambda message: None,
                workers=1,
                resource_limits=None,
            )
        )

        def native(function, *_arguments):
            """Give the next trim, or the errors of the branch."""
            if function is take_back:
                return (trims.pop(0),) if trims else ()
            return {"drc": {"errors": errors[board.read_bytes()[0]]}}

        with patch_routing("run_native", side_effect=native):
            round_.select()
            try:
                round_.tries[0]._prepared(
                    SimpleNamespace(board_path=board, directory=self.folder)
                )
            except RuntimeError as error:
                state["reason"] = str(error)
        return board.read_bytes(), state

    def test_copper_whose_loss_adds_an_error_stays(self):
        board, state = self.prepared([1, 0, 0])
        self.assertEqual(board, b"\x01")
        self.assertEqual(state["take_back"]["seen"], ["0", "1"])
        _, state = self.prepared([1, 2])
        self.assertIn("without an error", state["reason"])
        self.assertFalse(TakeBackTurns(state).due())

    def test_an_error_of_the_saved_board_is_no_error_of_a_trim(self):
        # The preview may lack it, and new rules may find it only now.
        for measured in ((1, 0), (0, 1)):
            with self.subTest(measured=measured):
                board, _ = self.prepared([1, 0], measured)
                self.assertEqual(board, b"\x00")

    def test_a_round_gives_up_after_some_trims_with_errors(self):
        _, state = self.prepared([1] * 50)
        self.assertIn("without an error", state["reason"])
        self.assertEqual(
            len(state["take_back"]["seen"]), take_back_round.TakeBackTry.TRIMS
        )

    def test_a_branch_needs_a_round_that_helped(self):
        trimmed = TrimmedDraft(b"", ("A",), ("A",), "x y", 1, "digest")
        run = SimpleNamespace(policy={}, workers=1, state={"reference": {}})
        one = take_back_round.TakeBackTry(run, trimmed, None)
        prepared = {"drc": {"open_connections": 0}}
        with patch_routing("make_work_plan", return_value={"opening": []}):
            opens = one._planned(SimpleNamespace(directory=None), prepared)
        self.assertGreater(opens, 1000)

    def test_a_small_memory_budget_gets_one_try(self):
        for gib, count in ((2, 1), (3.9, 1), (4, 2), (6, 2)):
            limits = {"job_commit_limit_bytes": int(gib * 1024**3)}
            round_ = take_back_round.TakeBackRound(
                SimpleNamespace(workers=2, resource_limits=limits)
            )
            with (
                self.subTest(gib=gib),
                patch.object(round_, "_take", return_value=()) as take,
            ):
                round_.select()
                take.assert_called_once_with(count)

    def test_the_best_of_the_tries_is_kept(self):
        def result(opens: int, reference: str = "unchanged") -> dict:
            """The result of a try that joined its copper."""
            validation = {
                "candidate_unconnected": opens,
                "reference_comparison": {"status": reference},
            }
            return {"status": "validated_preview", "validation": validation}

        results = {
            "A": {"status": "take_back_failed"},
            "B": result(3),
            "C": result(1, "degraded"),
            "D": result(2),
        }
        tries = {name: 2 for name in results}
        state = {"best_preview_opens": 4, "take_back": {"tries": tries}}
        told = []
        round_ = take_back_round.TakeBackRound(
            SimpleNamespace(state=state, progress=told.append)
        )
        round_.tries = [
            SimpleNamespace(
                trimmed=TrimmedDraft(b"", (name,), (), name, 2, name),
                attempts=[{"status": name}],
            )
            for name in results
        ]
        with patch_routing("side_by_side", return_value=list(results.values())):
            round_.preview()
        self.assertEqual(round_.result["validation"], results["D"]["validation"])
        self.assertEqual(round_.result["nets"], ["D"])
        self.assertEqual(round_.names, list("ABCD"))
        self.assertEqual(len(round_.result["attempts"]), 4)
        # B would have helped too, so it is tried again as it was.
        self.assertEqual(tries, {"A": 2, "B": 1, "C": 2, "D": 2})
        self.assertEqual([(one["step"], one["total"]) for one in told], [("search", 4)])

    def test_only_a_try_on_its_own_tells_its_steps(self):
        run = SimpleNamespace(state={"best_preview_opens": 4})
        for count in (1, 2):
            with self.subTest(tries=count):
                run.progress, run.stage = progress, stage = Mock(), Mock()
                round_ = take_back_round.TakeBackRound(run)
                trimmed = TrimmedDraft(b"", ("A",), (), "x y", 1, "digest")
                round_.tries = [
                    take_back_round.TakeBackTry(run, trimmed, None)
                    for _ in range(count)
                ]
                results = [{"status": "take_back_failed"}] * count
                with patch_routing("side_by_side", return_value=results):
                    round_.announce()
                    self.assertEqual(stage.call_count, count)
                    self.assertFalse(progress.called)
                    round_.preview()
                self.assertEqual(progress.called, count > 1)
                told = {one.progress for one in round_.tries}
                self.assertEqual(told, {progress if count == 1 else None})

    def test_a_worker_stays_open_until_the_thread_that_stops_it_is_done(self):
        join, closed = multiprocessing.process.BaseProcess.join, []

        def sleep() -> dict:
            """Keep a worker busy for longer than the test may last."""
            return isolation.run_native(time.sleep, 600)

        def fail() -> dict:
            """Run out of memory once that worker is there."""
            while not multiprocessing.active_children():
                time.sleep(0.1)
            raise MemoryError("no memory")

        def slowly(process, timeout=None) -> None:
            """Join a worker, and give the thread of its step time to close it."""
            join(process, timeout)
            if threading.current_thread() is threading.main_thread():
                time.sleep(2)
                closed.append(process._closed)

        with (
            patch.object(multiprocessing.process.BaseProcess, "join", slowly),
            self.assertRaisesRegex(MemoryError, "no memory"),
        ):
            take_back_round.side_by_side([sleep, fail])
        # Windows refuses the closed handle of a worker, which would hide the error.
        self.assertEqual(closed, [False])

    def test_an_error_of_one_try_ends_the_others(self):
        def sleep() -> dict:
            """Keep a worker busy for longer than the test may last."""
            return isolation.run_native(time.sleep, 600)

        def fail() -> dict:
            """Run out of memory once that worker is there."""
            while not multiprocessing.active_children():
                time.sleep(0.1)
            raise MemoryError("no memory")

        def end(command: list[str], **_options) -> None:
            """Note a call of Windows' taskkill, which does nothing here."""
            ended.append(command)

        windows = (
            patch.object(isolation, "os", SimpleNamespace(name="nt", _exit=os._exit)),
            patch.object(
                isolation, "subprocess", SimpleNamespace(run=end, CREATE_NO_WINDOW=0)
            ),
        )
        for system, patches in (("this one", ()), ("Windows", windows)):
            started, ended = time.monotonic(), []
            with self.subTest(system=system), ExitStack() as stack:
                for one in patches:
                    stack.enter_context(one)
                with self.assertRaisesRegex(MemoryError, "no memory"):
                    take_back_round.side_by_side([sleep, fail])
                self.assertLess(time.monotonic() - started, 60)
                self.assertEqual(multiprocessing.active_children(), [])
                if patches:
                    # The checks that KiCad runs for the worker end with it.
                    self.assertIn("/T", ended[0])

    def test_a_branch_that_loses_reference_copper_leaves_the_draft(self):
        measured = branch_checks._branch_measurements

        def degraded(*arguments):
            """The measurements of a branch with less reference copper."""
            result = measured(*arguments)
            result["validation"]["reference_comparison"] = {"status": "degraded"}
            return result

        with patch_routing("_branch_measurements", side_effect=degraded):
            self.assert_draft_retained("reference copper degraded")

    def test_reference_copper_is_compared_with_the_retained_preview(self):
        compared = []
        native = isolation.run_native

        def noting(function, *arguments, **options):
            """Note the board that a comparison starts from."""
            if function is branch_checks._verify_cumulative_reference_native:
                compared.append(Path(arguments[0]).read_bytes())
            return native(function, *arguments, **options)

        with patch_routing("run_native", side_effect=noting):
            self.resumed()
        self.assertEqual(compared[-1], self.draft)

    def test_a_branch_that_changes_a_protected_item_ends_the_run(self):
        with (
            patch.object(
                protection.ProtectedState, "differences", return_value=["outline"]
            ),
            self.assertRaisesRegex(RuntimeError, "protected"),
        ):
            self.resumed()

    def test_an_accepted_round_and_a_new_sweep_allow_more_tries(self):
        state = self.state()
        state["take_back"].update(failed=3, seen=["a digest"])
        checks = {
            "candidate_open_items": [],
            "candidate_errors": 0,
            "candidate_warnings": 0,
            "candidate_schematic_parity": 0,
        }
        board = self.folder / "retained.kicad_pcb"
        run = SimpleNamespace(
            state=state,
            policy={},
            snapshot=SimpleNamespace(board_path=board),
            start=0,
            target_attempts={},
            workers=1,
        )
        accepted = search_round.SearchRound(run)
        accepted.result = {
            "candidate_reference": {},
            "candidate_geometry": {},
            "validation": checks,
        }
        with patch_routing("_progress_sample"):
            accepted.accept(b"a board", 1)
        self.assertEqual(state["take_back"]["failed"], 0)
        self.assertEqual(state["take_back"]["seen"], [])
        self.assertFalse(state["take_back"]["next"])
        state.update(queue=[], sweep_start_opens=1)
        state["take_back"].update(failed=3, seen=["a digest"])
        plan = {"rounds": [], "blocked_nets": {}, "island_counts": {}}
        with patch_routing("_replan", return_value=plan):
            accepted.next_sweep()
        self.assertEqual(state["take_back"]["failed"], 0)
        self.assertEqual(state["take_back"]["seen"], ["a digest"])

    def test_a_run_of_single_rounds_changes_turns(self):
        nothing = {"opening": [], "rounds": [], "island_counts": {}}
        queue = self.state()["queue"]
        with patch_routing("make_work_plan", return_value=nothing):
            self.resumed()
        self.assertEqual(self.state()["queue"], queue)
        self.resumed()
        self.assertNotEqual(self.state()["queue"], queue)

    def test_searches_that_were_all_tried_give_the_turn_away(self):
        state = self.state()
        state["take_back"]["next"] = False
        state["attempted_searches"] = ["tried"]
        state["attempted_board_sha256"] = state["checkpoint"]["candidate_sha256"]
        self.path.write_text(json.dumps(state), encoding="utf-8")
        with patch_routing("search_key", return_value="tried"):
            result = self.resumed()
        self.assertEqual(result["best_preview_opens"], 0)
        self.assertEqual(result["attempted_rounds"], 1)

    def test_a_run_ends_only_when_no_copper_is_left_to_take_back(self):
        state = self.state()
        state["queue"] = []
        state["take_back"]["next"] = False
        self.path.write_text(json.dumps(state), encoding="utf-8")
        with patch_routing("resume_stalled", return_value=False):
            result = self.resumed()
        self.assertEqual(result["best_preview_opens"], 0)

    def test_a_renewed_run_with_one_open_net_takes_copper_back(self):
        state = self.state()
        state["queue"] = []
        state["take_back"].update(next=True, failed=3)
        self.path.write_text(json.dumps(state), encoding="utf-8")
        renewed = runner.run_project(
            self.folder, renew=self.run_id, max_rounds=0, workers=2
        )
        path = self.path.with_name(f"{renewed['run_id']}.json")
        state = json.loads(path.read_text(encoding="utf-8"))
        self.assertFalse(any("joint" in r for round_ in state["queue"] for r in round_))
        self.assertEqual(
            state["take_back"], {"next": False, "failed": 0, "tries": {}, "seen": []}
        )

    def test_a_run_goes_on_when_nothing_can_be_taken_back(self):
        state = self.state()
        state["blocked_nets"] = {"SIGNAL": "excluded"}
        self.path.write_text(json.dumps(state), encoding="utf-8")
        result = self.resumed()
        self.assertEqual(result["attempted_rounds"], 1)
        self.assertEqual(self.state()["take_back"]["failed"], 3)
        self.assertEqual(self.state()["take_back"]["tries"], {})

    def test_the_tracks_of_a_coupled_pair_are_not_taken_back(self):
        state = self.state()
        state["coupled_pairs"] = [
            {
                "nets": ["OTHER", "ANOTHER"],
                "reason": None,
                "pending": False,
                "retry_above_s": None,
                "legs": [{}],
                "unreached": {},
            }
        ]
        self.path.write_text(json.dumps(state), encoding="utf-8")
        result = self.resumed()
        # The turn goes to an ordinary round, which finds no way past OTHER.
        self.assertEqual(result["best_preview_opens"], 1)
        self.assertEqual(self.state()["take_back"]["failed"], 3)
        self.assertEqual(self.state()["take_back"]["tries"], {})

    def test_a_failed_search_gives_the_turn_away_and_a_plan_of_the_board_does_not(self):
        for joint in (False, True):
            with self.subTest(joint=joint):
                state = self.state()
                state["take_back"]["next"] = False
                run = SimpleNamespace(
                    state=state, recovery=None, attempted=set(), target_attempts={}
                )
                failed = search_round.SearchRound(run)
                failed.requests = [{"nets": [{"name": "A"}], "joint": joint}]
                failed.parallel_ordinary, failed.result = False, {}
                failed.request_keys, failed.targets = [], []
                with patch.object(round_queue.RoundQueue, "split_failed"):
                    failed.retry_failed()
                self.assertEqual(state["take_back"]["next"], not joint)
                self.assertEqual(state["take_back"]["failed"], 0)

    def test_nets_that_are_open_again_are_queued(self):
        rounds = [[{"nets": [{"name": name}]}] for name in "AB"]
        state = {
            "queue": rounds[:1],
            "reference": {},
            "best_preview_opens": 2,
        }
        run = SimpleNamespace(
            state=state,
            policy={},
            snapshot=SimpleNamespace(board_path=None),
            attempted={"old"},
            target_attempts={"A": 3},
            workers=1,
        )
        accepted = take_back_round.TakeBackRound(run)
        plan = {"rounds": rounds, "blocked_nets": {}, "island_counts": {"A": 2, "B": 2}}
        with (
            patch_routing("_replan", return_value=plan),
            patch_routing("sha", return_value="board"),
        ):
            accepted.requeue_accepted()
        self.assertEqual(state["queue"], rounds)
        self.assertEqual(state["island_counts"], {"A": 2, "B": 2})
        self.assertEqual(state["sweep_start_opens"], 2)
        self.assertEqual((run.attempted, run.target_attempts), (set(), {}))
