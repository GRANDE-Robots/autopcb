"""test_take_back.py: check which drafted copper goes again, that saved copper stays, and
that a run keeps the result only when it is better.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pcbnew

from core.kicad_campaign import CampaignPlanner
from pcb.net_routing import runner
from pcb.net_routing.controller import encode_checkpoint
from pcb.net_routing.mend import added
from pcb.net_routing.take_back import DraftedCopper, next_connection
from verification import test_autoroute_single as single_fixtures
from verification.test_culprits import PouredBoardCase


class DraftedCopperTests(PouredBoardCase):
    """Tests of a draft on a board with the saved nets SIGNAL, OTHER and GND."""

    def draft(self, *changes: dict) -> Path:
        """Save a draft with some changes in a folder of its own."""
        folder = self.folder / "draft"
        shutil.copytree(self.folder, folder, ignore=lambda *_: ["draft"])
        board = folder / self.source.name
        board.write_bytes(CampaignPlanner(folder).plan("pcb", list(changes)).after)
        return board

    def left(self, draft: Path, *places, reach: float = 1) -> set[str] | None:
        """The UUIDs of the tracks and vias left without the branches near places."""
        left = DraftedCopper(self.source, draft).without(places, reach)
        if left is None:
            return None
        self.nets = left.nets
        self.result = self.folder / "result.kicad_pcb"
        self.result.write_bytes(left.board)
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

    def test_the_box_spans_both_ends_of_an_open_connection(self):
        beside = self.tracks("OTHER", self.LOOP)
        draft = self.draft(*self.tracks("SIGNAL", self.DIRECT), *beside)
        self.assertEqual(
            self.left(draft, (3, 7), (7, 3), reach=0.1), set(added(beside))
        )

    def test_a_branch_that_leads_nowhere_without_the_others_goes_too(self):
        self.pads(("J10", (8, 7), "SIGNAL"))
        stem = self.tracks("SIGNAL", ((2, 2), (5, 5)))
        around = ((8, 5), (5, 5), (4, 6), (4, 6.5), (4.5, 7), (8, 7))
        ways = self.tracks("SIGNAL", around)
        draft = self.draft(*stem, *ways)
        self.assertEqual(self.left(draft, (2, 2)), set(added(ways)))
        # Without the way to J10, the stem still joins J1 and J2.
        self.assertEqual(len(self.left(draft, (8, 7))), 2)
        self.assertEqual(self.left(draft, (2, 2), (8, 7), reach=0.1), set())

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


class NextConnectionTests(unittest.TestCase):
    """Tests of the choice of the open connection to plan again next."""

    def connection(self, name: str, *places) -> list[dict]:
        """An open connection as native checks list it."""
        return [
            {"uuid": f"{name}{index}", "pos": {"x": x, "y": y}}
            for index, (x, y) in enumerate(places)
        ]

    def test_the_shortest_of_the_connections_tried_least_is_next(self):
        far = self.connection("far", (0, 0), (30, 40))
        near = self.connection("near", (5, 5), (5, 6))
        tries = {}
        picked = []
        for _ in range(4):
            key, places, reach = next_connection([far, near], tries)
            tries[key] = tries.get(key, 0) + 1
            picked.append((len(places), places[1][1], reach))
        self.assertEqual(picked, [(2, 6, 2), (2, 40, 2), (2, 6, 4), (2, 40, 4)])

    def test_both_directions_are_the_same_connection(self):
        near = self.connection("near", (5, 5), (5, 6))
        key, _places, _reach = next_connection([near], {})
        self.assertEqual(next_connection([near[::-1]], {})[0], key)

    def test_a_connection_without_a_place_is_left_out(self):
        self.assertIsNone(next_connection([[{"uuid": "a"}, {"uuid": "b"}]], {}))
        self.assertIsNone(next_connection([], {}))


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

    def test_a_branch_that_is_no_better_leaves_the_draft(self):
        nothing = {"opening": [], "rounds": [], "island_counts": {}}
        with patch.object(runner, "make_work_plan", return_value=nothing):
            self.assert_draft_retained("no improvement in connectivity")

    def test_a_branch_that_a_check_refuses_leaves_the_draft_and_the_run(self):
        check = runner.verify_resume_board

        def refuse(snapshot, *arguments, **options):
            """Refuse every board but the retained draft."""
            if snapshot.board_path.read_bytes() != self.draft:
                raise RuntimeError("a new finding")
            return check(snapshot, *arguments, **options)

        with patch.object(runner, "verify_resume_board", side_effect=refuse):
            self.assert_draft_retained("a new finding")

    def test_copper_goes_back_only_between_whole_board_rounds_and_three_failures(self):
        ordinary = [[{"nets": [{"name": "A"}]}]]
        state = {
            "best_preview_opens": 2,
            "accepted_preview_batches": 1,
            "single_net_search": False,
            "queue": ordinary,
        }
        due = runner.TakeBackRound.due
        self.assertTrue(due(state))
        self.assertTrue(due({**state, "take_back": {"failed": 2, "tries": {}}}))
        for other in (
            {"take_back": {"failed": 3, "tries": {}}},
            {"queue": [[{"nets": [{"name": "A"}], "joint": True}], *ordinary]},
            {"best_preview_opens": 0},
            {"accepted_preview_batches": 0},
            {"single_net_search": True},
        ):
            with self.subTest(other=other):
                self.assertFalse(due({**state, **other}))

    def test_nets_that_are_open_again_are_queued(self):
        rounds = [[{"nets": [{"name": name}]}] for name in "AB"]
        state = {
            "queue": rounds[:1],
            "reference": {},
            "best_preview_opens": 2,
            "take_back": {"failed": 0, "tries": {"x y": 1}},
        }
        run = SimpleNamespace(
            state=state,
            policy={},
            snapshot=SimpleNamespace(board_path=None),
            attempted={"old"},
            target_attempts={"A": 3},
            workers=1,
        )
        accepted = runner.TakeBackRound(run)
        accepted.memory, accepted.connection = state["take_back"], "x y"
        plan = {"rounds": rounds, "blocked_nets": {}, "island_counts": {"A": 2, "B": 2}}
        with (
            patch.object(runner, "_replan", return_value=plan),
            patch.object(runner, "sha", return_value="board"),
        ):
            accepted.requeue_accepted()
        self.assertEqual(state["queue"], rounds)
        self.assertEqual(state["island_counts"], {"A": 2, "B": 2})
        self.assertEqual(state["sweep_start_opens"], 2)
        self.assertEqual(state["take_back"]["tries"], {"x y": 2})
        self.assertEqual((run.attempted, run.target_attempts), (set(), {}))
