"""test_autoroute_controller.py: check the automatic routing controller.

Board-wide planning includes every net and preserves reference constraints; runs resume,
renew and report correctly.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import unittest

from verification.routing_patches import patch_routing


class AutoControllerTests(unittest.TestCase):
    """Tests for the automatic routing controller and its work queue."""

    def test_runtime_search_budgets_change_only_numerical_limits(self):
        from pcb.net_routing.search_budget import apply_search_budget

        request = {
            "shared": {
                "width_mm": 0.5,
                "clearance_mm": 0.2,
                "layers": ["F.Cu", "B.Cu"],
                "max_cells": 250000,
            },
            "nets": [{"name": "POWER", "max_cells": 100000, "width_mm": 0.6}],
        }
        apply_search_budget(
            [request], {"max_cells": 8000000, "max_expansions": 1000000}
        )
        self.assertEqual(request["shared"]["max_cells"], 8000000)
        self.assertEqual(request["nets"][0]["max_cells"], 8000000)
        self.assertEqual(request["shared"]["width_mm"], 0.5)
        self.assertEqual(request["shared"]["clearance_mm"], 0.2)
        self.assertEqual(request["nets"][0]["width_mm"], 0.6)
        request["mend"] = {"nets": [{"name": "GND"}], "search": {"seconds": 120}}
        apply_search_budget([request], {"max_cells": 100000}, 30)
        for search in (request, request["mend"]):
            self.assertEqual(search["search"]["seconds"], 30)
            self.assertEqual(search["nets"][0]["max_cells"], 100000)
        for limits in (
            {"width_mm": 0.1},
            {"max_cells": -1},
            {"max_cells": True},
            {"max_cells": 9000000},
        ):
            with self.subTest(limits=limits), self.assertRaises(ValueError):
                apply_search_budget([], limits)

    def test_runtime_grid_and_greediness_do_not_change_physical_dimensions_or_costs(
        self,
    ):
        from pcb.net_routing.search_budget import apply_search_budget

        request = {
            "shared": {"width_mm": 0.5, "weights": {"via": 10}},
            "nets": [{"name": "A", "step_mm": 0.1, "width_mm": 0.3}],
        }
        apply_search_budget([request], {"step_mm": 0.05, "heuristic_weight": 8.0})
        self.assertEqual(request["shared"]["step_mm"], 0.05)
        self.assertEqual(request["nets"][0]["heuristic_weight"], 8.0)
        self.assertEqual(request["nets"][0]["step_mm"], 0.05)
        self.assertEqual(request["shared"]["width_mm"], 0.5)
        self.assertEqual(request["nets"][0]["width_mm"], 0.3)
        self.assertEqual(request["shared"]["weights"], {"via": 10})
        for settings in (
            {"step_mm": 0},
            {"step_mm": float("nan")},
            {"step_mm": True},
            {"heuristic_weight": float("inf")},
            {"heuristic_weight": 0.5},
            {"heuristic_weight": 21},
            {"max_cells": 1.5},
        ):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                apply_search_budget([], settings)

    def test_runtime_grid_ceiling_preserves_the_finer_recovery_grid(self):
        from pcb.net_routing.search_budget import apply_search_budget

        request = {
            "recovery_stage": 2,
            "shared": {"step_mm": 0.1},
            "nets": [{"name": "A", "step_mm": 0.05, "width_mm": 0.5}],
        }
        apply_search_budget([request], {"step_mm": 0.1, "max_expansions": 2_000_000})
        self.assertEqual(request["nets"][0]["step_mm"], 0.05)
        self.assertEqual(request["nets"][0]["width_mm"], 0.5)
        self.assertEqual(request["nets"][0]["max_expansions"], 2_000_000)

    def test_native_recovery_never_rips_up_unqualified_neighbors(self):
        from pathlib import Path
        from unittest.mock import patch
        from pcb.net_routing import native_preview

        board = object()
        with (
            patch.object(native_preview.NativePreview, "board", return_value=board),
            patch_routing(
                "unqualified_working_nets", return_value={"POWER", "ENCODER"}
            ),
            patch_routing("compile_reroutes", return_value={}) as compile_reroutes,
        ):
            native_preview.NativePreview.reroutes(Path("."), {"nets": []}, {}, ("USB",))
        self.assertEqual(
            set(compile_reroutes.call_args.args[3]), {"POWER", "ENCODER", "USB"}
        )

    def test_partial_combined_preview_keeps_unfinished_batches(self):
        from pcb.net_routing import round_queue

        requests = [
            {"nets": [{"name": "A"}]},
            {"nets": [{"name": "B"}]},
            {"nets": [{"name": "C"}]},
        ]
        result = {
            "status": "validated_preview",
            "attempts": [
                {"status": "geometric_candidate_only"},
                {"status": "no_complete_candidate_found"},
                {"status": "already_connected"},
            ],
        }
        self.assertEqual(
            round_queue.RoundQueue.unfinished_combined(requests, result), [requests[1]]
        )
        with self.assertRaisesRegex(RuntimeError, "attempt"):
            round_queue.RoundQueue.unfinished_combined(
                requests, {**result, "attempts": []}
            )

    def test_parallel_repair_alternatives_include_distinct_kinds(self):
        from pcb.net_routing import preview_judge

        choose = preview_judge.PreviewJudge.repair_alternatives
        copper1 = {"nets": [{"name": "A"}], "rip_up": {"A": [{"uuid": "one"}]}}
        copper2 = {"nets": [{"name": "A"}], "rip_up": {"A": [{"uuid": "two"}]}}
        placement = {"nets": [{"name": "A"}], "movable": [{"reference": "R1"}]}
        selected, pending = choose([copper1, copper2, placement], 2)
        self.assertEqual(selected, [copper1, placement])
        self.assertEqual(pending, [copper2])
        self.assertEqual(choose([copper1, placement], 1), ([copper1], [placement]))

    def test_parallel_repair_selection_prefers_the_best_validated_improvement(self):
        from pcb.net_routing import preview_judge

        select = preview_judge.PreviewJudge.select_alternative

        def candidate(opens, style=()):
            """Return a validated preview result.

            Inputs:
                opens: number of unconnected items left after the preview.
                style: new style issues the preview introduces.
            """
            return {
                "status": "validated_preview",
                "validation": {
                    "candidate_unconnected": opens,
                    "reference_comparison": {"status": "unchanged"},
                },
                "new_style_issues": style,
                "attempts": [],
            }

        rejected = {"status": "no_candidate_found", "attempts": []}
        worse = candidate(278)
        best = candidate(277)
        bad_style = candidate(276, ("non_octilinear",))
        self.assertIs(select([rejected, worse, bad_style, best], 279), best)

    def test_parallel_selection_does_not_hide_a_usable_neutral_alternative(self):
        from pcb.net_routing.preview_judge import PreviewJudge

        checked = {
            "status": "validated_preview",
            "new_style_issues": (),
            "validation": {
                "status": "no_new_drc_violations",
                "schematic_parity_checked": True,
                "candidate_unconnected": 10,
                "reference_comparison": {"status": "unverified"},
            },
        }
        bad = {**checked, "new_style_issues": ("staircases",)}
        self.assertIs(PreviewJudge.select_alternative([bad, checked], 10), checked)

    def test_parallel_searches_finish_before_sequential_native_validation(self):
        from unittest.mock import patch
        from pathlib import Path
        from pcb.net_routing import native_preview

        calls = []
        requests = [{"nets": [{"name": "A"}]}, {"nets": [{"name": "B"}]}]
        searches = [
            {"status": "geometric_candidate_only", "marker": name}
            for name in ("A", "B")
        ]

        def fake_search(*args):
            """Record that a search ran and return the prepared search results."""
            calls.append("search")
            return searches

        def fake_validate(function, directory, request, result, critical):
            """Record the validation of a search result by its marker.

            Outputs:
                A validated preview result.
            """
            calls.append("validate " + result["marker"])
            return {"status": "validated_preview", "attempts": []}

        with (
            patch.object(
                native_preview.NativePreview,
                "search_alternatives",
                side_effect=fake_search,
            ),
            patch_routing("run_native", side_effect=fake_validate),
        ):
            result = native_preview.NativePreview.preview_alternatives(
                Path("."), requests, 2, ()
            )
        self.assertEqual(calls, ["search", "validate A", "validate B"])
        self.assertEqual(len(result), 2)

    def test_single_net_retries_can_share_workers_on_isolated_boards(self):
        from pcb.net_routing import round_queue

        take = round_queue.RoundQueue.pair_ordinary
        primary = [{"nets": [{"name": "A"}], "recovery_stage": 1}]
        duplicate = [{"nets": [{"name": "A"}], "recovery_stage": 2}]
        repair = [{"nets": [{"name": "B"}], "recovery_stage": 4}]
        other = [{"nets": [{"name": "C"}], "recovery_stage": 0}]
        queue = [duplicate, repair, other]
        selected = take(queue, primary, {}, {}, 2)
        self.assertEqual(selected, [primary[0], other[0]])
        self.assertEqual(queue, [duplicate, repair])
        queue = [other]
        self.assertEqual(take(queue, primary, {}, {}, 1), primary)
        self.assertEqual(queue, [other])

    def test_untried_targets_get_a_turn_before_repeated_repairs(self):
        from pcb.net_routing import round_queue

        selector = round_queue.RoundQueue.pop_fair
        camera = [
            {
                "nets": [{"name": "CAMERA"}, {"name": "GND"}],
                "rip_up": {"GND": [{"kind": "segment", "uuid": "old"}]},
            }
        ]
        timing = [{"nets": [{"name": "TIMING"}]}]
        other = [{"nets": [{"name": "OTHER"}]}]
        retry = [{"nets": [{"name": "CAMERA"}]}]
        queue = [camera, timing, other, retry]
        attempts = {"CAMERA": 3, "TIMING": 1, "GND": 0}
        priorities = {"TIMING": 0}
        self.assertEqual(selector(queue, attempts, priorities), other)
        self.assertEqual(selector(queue, attempts, priorities), timing)
        self.assertEqual(selector(queue, attempts, priorities), camera)
        self.assertEqual(selector(queue, attempts, priorities), retry)

    def test_fair_scheduler_prefers_simpler_searches_at_equal_priority(self):
        from pcb.net_routing.round_queue import RoundQueue

        repair = [{"nets": [{"name": "REPAIR"}], "recovery_stage": 4}]
        wide = [{"nets": [{"name": "WIDE"}], "recovery_stage": 2}]
        local = [{"nets": [{"name": "LOCAL"}], "recovery_stage": 0}]
        queue = [repair, wide, local]
        self.assertEqual(RoundQueue.pop_fair(queue, {}, {}), local)
        self.assertEqual(RoundQueue.pop_fair(queue, {}, {}), wide)
        self.assertEqual(RoundQueue.pop_fair(queue, {}, {}), repair)
        priority_repair = [{"nets": [{"name": "TIMING"}], "recovery_stage": 4}]
        queue = [local, priority_repair]
        self.assertEqual(RoundQueue.pop_fair(queue, {}, {"TIMING": 0}), priority_repair)

    def test_fair_scheduler_keeps_parallel_work_and_ignores_repair_neighbors(self):
        from pcb.net_routing.round_queue import RoundQueue

        repair = [
            {
                "nets": [{"name": "CAMERA"}, {"name": "GND"}],
                "rip_up": {"GND": [{"kind": "segment", "uuid": "old"}]},
            }
        ]
        parallel = [{"nets": [{"name": "DRIVER"}]}, {"nets": [{"name": "OTHER"}]}]
        timing = [{"nets": [{"name": "TIMING"}]}]
        queue = [repair, parallel, timing]
        self.assertEqual(RoundQueue.targets(repair), ("CAMERA",))
        self.assertEqual(RoundQueue.targets(parallel), ("DRIVER", "OTHER"))
        self.assertEqual(
            RoundQueue.pop_fair(queue, {}, {"TIMING": 0, "DRIVER": 2}), timing
        )
        self.assertEqual(
            RoundQueue.pop_fair(queue, {}, {"TIMING": 0, "DRIVER": 2}), parallel
        )
        self.assertEqual(queue, [repair])

    def test_all_ordinary_work_is_scheduled_despite_legacy_include_list(self):
        from pcb.net_routing.controller import make_work_plan

        preparation = {
            "unqualified_nets": [],
            "work": {
                "items": [
                    {
                        "name": "TIMING",
                        "priority": 0,
                        "window": (0.0, 0.0, 10.0, 10.0),
                        "island_count": 2,
                    },
                    {
                        "name": "DRIVER",
                        "priority": 2,
                        "window": (20.0, 0.0, 30.0, 10.0),
                        "island_count": 2,
                    },
                    {
                        "name": "USB_DP",
                        "priority": 3,
                        "window": (40.0, 0.0, 50.0, 10.0),
                        "island_count": 2,
                    },
                    {
                        "name": "OTHER",
                        "priority": 100,
                        "window": (60.0, 0.0, 70.0, 10.0),
                        "island_count": 2,
                    },
                ]
            },
            "reference_copper": {"high_speed_nets": ["USB_DP"]},
        }
        policy = {
            "include_nets": ["TIMING"],
            "exclude_nets": [],
            "route": {
                "layers": ["B.Cu", "In2.Cu", "In1.Cu", "F.Cu"],
                "step_mm": 0.1,
                "max_cells": 250000,
            },
            "net_overrides": {},
            "search": {"seconds": 2},
        }
        plan = make_work_plan(preparation, policy)
        names = [
            entry["name"]
            for round_ in plan["rounds"]
            for req in round_
            for entry in req["nets"]
        ]
        self.assertEqual(set(names), {"TIMING", "DRIVER", "OTHER"})
        self.assertEqual(names[0], "TIMING")
        self.assertEqual(
            plan["blocked_nets"],
            {
                "USB_DP": "belongs to a differential pair; declare the pair in "
                "autopcb.project.json, with high_speed_reviewed set to true, and let "
                "route use both nets",
            },
        )
        for round_ in plan["rounds"]:
            for request in round_:
                self.assertEqual(
                    request["shared"]["layers"], ["B.Cu", "In2.Cu", "In1.Cu", "F.Cu"]
                )
                self.assertEqual(request["max_islands"], 3)

    def test_the_first_request_plans_every_net_over_the_whole_board(self):
        from pcb.net_routing.controller import make_work_plan

        def opening(policy=None, count=3, **options):
            """The opening of a plan for a 50 mm by 40 mm board.

            Inputs:
                policy: routing policy fields to add.
                count: number of nets, of which the last is a high-speed net.
                options: further arguments of the work plan.
            """
            preparation = {
                "unqualified_nets": [],
                "board_bounds_mm": [0.0, 0.0, 50.0, 40.0],
                "work": {
                    "items": [
                        {
                            "name": f"N{index}",
                            "priority": index,
                            "window": (12.0 * index, 0.0, 12.0 * index + 8, 8.0),
                            "island_count": 2,
                        }
                        for index in range(count)
                    ]
                },
                "reference_copper": {"high_speed_nets": [f"N{count - 1}"]},
            }
            return make_work_plan(
                preparation,
                {"route": {"layers": ["F.Cu"], "step_mm": 0.2}, **(policy or {})},
                **options,
            )["opening"]

        ((request,),) = opening()
        self.assertTrue(request["joint"])
        self.assertEqual(request["shared"]["bounds_mm"], [0.0, 0.0, 50.0, 40.0])
        self.assertEqual([net["name"] for net in request["nets"]], ["N0", "N1"])
        self.assertNotIn("max_islands", request)
        # One net, and one net at a time.
        self.assertEqual(opening(count=2), [])
        self.assertEqual(opening(max_batch_nets=1), [])
        ((request,),) = opening(together={"N1", "N2"})
        self.assertEqual([net["name"] for net in request["nets"]], ["N1"])

        def rounds(cells, finest=0.1, larger=9999):
            """The opening rounds when one net has a cell limit.

            Inputs:
                cells: cell limit of the net.
                finest: grid step of the policy in mm.
                larger: cell limit of larger searches.
            """
            return opening(
                {
                    "route": {"layers": ["F.Cu"], "step_mm": finest},
                    "net_overrides": {"N1": {"max_cells": cells}},
                    "recovery": {"max_cells": larger},
                }
            )

        def steps(*limits, **others):
            """Grid steps of those rounds."""
            plan = rounds(*limits, **others)
            for ((one, other),) in ((r["nets"] for r in group) for group in plan):
                self.assertEqual(one["step_mm"], other["step_mm"])
            return [request["nets"][0]["step_mm"] for (request,) in plan]

        # A 0.4 mm track pitch: half of it before a quarter, then the cell limit.
        self.assertEqual(steps(250000), [0.2, 0.1])
        self.assertEqual(steps(250000, finest=0.2), [0.2])
        self.assertEqual(steps(120000), [0.2, 0.133334])
        self.assertEqual(steps(20000), [0.4])
        self.assertEqual(steps(9999), [])
        # A board too large for that gets one round with the limit of larger searches.
        self.assertEqual(steps(9999, larger=250000), [0.2])
        self.assertEqual(steps(9999, larger=20000), [0.4])
        ((request,),) = rounds(9999, larger=20000)
        self.assertEqual([net["max_cells"] for net in request["nets"]], [20000] * 2)
        ((request,),) = rounds(20000)
        self.assertNotIn("max_cells", request["nets"][0])

        for microns in range(100, 310, 5):
            with self.subTest(microns=microns):
                rule = {"width_mm": microns / 1000, "clearance_mm": microns / 1000}
                fitted = opening({"route": {"layers": ["F.Cu"], **rule}})
                self.assertTrue(fitted, "one step to a track pitch fits every rule")

    def test_every_request_carries_a_search_for_the_poured_nets(self):
        from pcb.net_routing.controller import make_work_plan

        preparation = {
            "unqualified_nets": ["SHIELD"],
            "board_bounds_mm": [0.0, 0.0, 50.0, 40.0],
            "work": {
                "items": [
                    {
                        "name": name,
                        "priority": 0,
                        "window": (0.0, 0.0, 8.0, 8.0),
                        "island_count": 2,
                    }
                    for name in ("A", "B")
                ],
                "poured_nets": ["BATT", "GND", "LOOSE", "SHIELD", "USB", "VBUS", "VCC"],
                "unplaced": {"BATT": ("J9",)},
                "blocked_nets": ["LOOSE"],
            },
            "reference_copper": {"high_speed_nets": ["USB"]},
        }
        policy = {
            "route": {"layers": ["F.Cu", "B.Cu"], "step_mm": 0.1},
            "exclude_nets": ["VBUS"],
        }

        def requests():
            """Every request of the work plan."""
            plan = make_work_plan(preparation, policy)
            return [r for round_ in (*plan["opening"], *plan["rounds"]) for r in round_]

        self.assertEqual(len(requests()), 3)
        for request in requests():
            mend = request["mend"]
            self.assertEqual([net["name"] for net in mend["nets"]], ["GND", "VCC"])
            self.assertEqual(mend["shared"]["bounds_mm"], [0.0, 0.0, 50.0, 40.0])
            self.assertEqual({net["step_mm"] for net in mend["nets"]}, {0.133334})
            self.assertTrue(mend["joint"])
        preparation["work"]["poured_nets"] = ["SHIELD"]
        self.assertFalse(any("mend" in request for request in requests()))

    def test_adaptive_step_respects_each_override_cell_limit(self):
        from pcb.net_routing.controller import bounded_step

        step = bounded_step((0.0, 0.0, 100.0, 100.0), 0.05, 4, 250000, 0.2)
        self.assertGreater(step, 0.2)
        self.assertLessEqual((int(100 / step) + 1) ** 2 * 4, 250000)

    def test_the_step_is_raised_to_a_fraction_of_the_track_pitch(self):
        from pcb.net_routing.controller import bounded_step

        def fitted(step, pitch=0.5, cells=250000):
            """The step chosen for one layer of a 10 mm square."""
            return bounded_step((0.0, 0.0, 10.0, 10.0), step, 1, cells, pitch)

        self.assertEqual(fitted(0.15), 0.166667)
        self.assertEqual(fitted(0.25), 0.25)
        self.assertEqual(fitted(0.166667), 0.166667)
        # Halving a fitted step gives half the fraction, not the next coarser one.
        self.assertEqual(fitted(0.083334), 0.083334)
        # The cell limit moves the step to the next coarser fraction.
        self.assertEqual(fitted(0.15, cells=2000), 0.25)
        self.assertEqual(fitted(1.0), 1.0)

    def test_tracks_a_whole_number_of_fitted_steps_apart_are_legal(self):
        from pcb.net_routing.controller import bounded_step
        from pcb.grid.obstacle import Obstacle
        from pcb.grid.points import Point
        from pcb.grid.router import GridRouter
        from pcb.grid.units import mm

        for width, clearance, asked in (
            (0.25, 0.25, 0.15),
            (0.25, 0.2, 0.1),
            (0.127, 0.127, 0.1),
            (0.3333, 0.15, 0.1),
        ):
            pitch = width + clearance
            step = bounded_step((0.0, 0.0, 9.0, 9.0), asked, 1, 250000, pitch)
            parts = round(pitch / step)
            with self.subTest(pitch=pitch, asked=asked):
                self.assertGreaterEqual(step, asked)
                y = 10 * mm(step)
                other = Obstacle(
                    Point(0, y - mm(width) // 2),
                    Point(mm(9), y + mm(width) // 2),
                    ("F.Cu",),
                    "OTHER",
                )
                router = GridRouter(
                    Point(0, 0),
                    Point(mm(9), mm(9)),
                    mm(step),
                    ("F.Cu",),
                    "NET",
                    mm(width),
                    mm(clearance),
                    mm(0.6),
                    mm(0.3),
                    (other,),
                )
                blocked = {row for _, row in router.blocked["F.Cu"]}
                self.assertNotIn(10 + parts, blocked)
                self.assertIn(10 + parts - 1, blocked)

    def test_scheduled_bounds_use_exact_nanometre_coordinates(self):
        from pcb.net_routing.controller import make_work_plan
        from pcb.grid.points import Point

        preparation = {
            "unqualified_nets": [],
            "work": {
                "items": [
                    {
                        "name": "X",
                        "priority": 0,
                        "window": (
                            0.1 + 0.2,
                            1.0000000000000002,
                            10.000000000000002,
                            5.1,
                        ),
                        "island_count": 2,
                    }
                ]
            },
            "reference_copper": {"high_speed_nets": []},
        }
        policy = {"route": {"layers": ["B.Cu"], "step_mm": 0.1}, "search": {}}
        request = make_work_plan(preparation, policy)["rounds"][0][0]
        left, top, right, bottom = request["shared"]["bounds_mm"]
        Point.from_mm([left, top])
        Point.from_mm([right, bottom])

    def test_new_style_violations_are_not_accepted_as_progress(self):
        from pcb.net_routing.controller import new_style_issues
        from pcb.net_routing.style import Joint, StyleReport

        old = StyleReport(("old",), (), (), (), (), (), (), ())
        changed = StyleReport(
            ("old", "new"),
            (),
            (Joint("N", "B.Cu", (1, 2), ("new",)),),
            (),
            (),
            (),
            (),
            (),
        )
        self.assertEqual(
            set(new_style_issues(old, changed)), {"non_octilinear", "invalid_bends"}
        )
        self.assertEqual(new_style_issues(old, old), ())

    def test_resumption_rejects_changed_inputs_or_tampered_candidate(self):
        import hashlib
        from pcb.net_routing.controller import decode_checkpoint, encode_checkpoint

        board = b"synthetic native board"
        checkpoint = encode_checkpoint(
            board, {"source": "first"}, {"router": "original"}, "policy"
        )
        self.assertEqual(
            decode_checkpoint(
                checkpoint, {"source": "first"}, {"router": "original"}, "policy"
            ),
            board,
        )
        first, more = {"source": "first"}, dict.fromkeys("abcd", "new")
        for source, tools, policy, told in (
            ({"source": "edited"}, {"router": "original"}, "policy", "source has ch"),
            ({**first, "a": "1"}, {"router": "original"}, "policy", "^a has changed"),
            ({}, {"router": "original"}, "policy", "^source has changed"),
            (more, {"router": "original"}, "policy", "a, b, c and 2 more have changed"),
            (first, {"router": "edited"}, "policy", "tools changed"),
            (first, {"router": "original"}, "other", "routing settings have changed"),
        ):
            with (
                self.subTest(told=told),
                self.assertRaisesRegex(RuntimeError, told),
            ):
                decode_checkpoint(checkpoint, source, tools, policy)
        checkpoint["candidate_sha256"] = hashlib.sha256(b"tampered").hexdigest()
        with self.assertRaisesRegex(RuntimeError, "candidate"):
            decode_checkpoint(
                checkpoint, {"source": "first"}, {"router": "original"}, "policy"
            )

    def test_native_preview_run_is_resumable_and_never_edits_the_saved_board(self):
        import json
        import tempfile
        from pathlib import Path

        from pcb.net_routing.runner import run_project
        from verification.test_autoroute_batch import CombinedBatchTests
        from verification.test_net_routing import NativeNetRoutingTests

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            source = CombinedBatchTests().project(project)
            (project / "v4.1.kicad_sch").write_text(
                '(kicad_sch (version 20250114) (generator "eeschema") '
                '(uuid "6b6b7707-0425-4195-9c79-1824e2f1a24e") (paper "A4") '
                '(lib_symbols) (sheet_instances (path "/" (page "1"))) (embedded_fonts no))',
                encoding="utf-8",
            )
            config = NativeNetRoutingTests.config()
            (project / "config").mkdir()
            policy = {
                "schema": 1,
                "max_pins": 3,
                "route": config["shared"],
                "search": config["search"],
            }
            (project / "config" / "autopcb.json").write_text(
                json.dumps(policy), encoding="utf-8"
            )
            before = source.read_bytes()
            initialized = run_project(project, max_rounds=0, workers=1)
            self.assertEqual(initialized["attempted_rounds"], 0)
            self.assertEqual(source.read_bytes(), before)
            result = run_project(project, max_rounds=1, workers=1)
            self.assertIn(
                result["status"],
                {
                    "paused",
                    "preview_zero_opens"
                    if result["best_preview_opens"] == 0
                    else "stalled",
                },
            )
            self.assertEqual(source.read_bytes(), before)
            self.assertTrue(
                (
                    project / "results" / "autoroute" / (result["run_id"] + ".json")
                ).is_file()
            )
            resumed = run_project(
                project, resume=result["run_id"], max_rounds=1, workers=1
            )
            self.assertIn(
                resumed["status"],
                {
                    "paused",
                    "preview_zero_opens"
                    if resumed["best_preview_opens"] == 0
                    else "stalled",
                },
            )
            self.assertEqual(source.read_bytes(), before)
            # A changed native source must invalidate resumption before any search.
            (project / "v4.1.kicad_sch").write_text("changed", encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "changed"):
                run_project(project, resume=result["run_id"], max_rounds=1, workers=1)
            self.assertEqual(source.read_bytes(), before)

    def test_a_run_tells_that_include_nets_has_no_effect(self):
        import json
        import tempfile
        from io import StringIO
        from pathlib import Path

        from core.console import Console
        from pcb.net_routing.presentation import show_run
        from pcb.net_routing.runner import run_project
        from verification.test_autoroute_batch import CombinedBatchTests
        from verification.test_net_routing import NativeNetRoutingTests

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            CombinedBatchTests().project(project)
            (project / "v4.1.kicad_sch").write_text(
                '(kicad_sch (version 20250114) (generator "eeschema") '
                '(uuid "6b6b7707-0425-4195-9c79-1824e2f1a24e") (paper "A4") '
                '(lib_symbols) (sheet_instances (path "/" (page "1"))) (embedded_fonts no))'
            )
            config = NativeNetRoutingTests.config()
            (project / "config").mkdir()
            for names in (["SIGNAL"], []):
                policy = {
                    "schema": 1,
                    "max_pins": 3,
                    "route": config["shared"],
                    "search": config["search"],
                    "include_nets": names,
                    "max_nets": 1,
                    "max_checkpoints": 1,
                }
                (project / "config" / "autopcb.json").write_text(json.dumps(policy))
                result = run_project(project, max_rounds=0, workers=1)
                output = StringIO()
                show_run(Console(stream=output), result)
                with self.subTest(names=names):
                    told = "include_nets in the routing policy is ignored"
                    self.assertEqual(output.getvalue().count(told), len(names))

    def test_resume_uses_saved_target_attempts_to_avoid_retry_starvation(self):
        import json
        import tempfile
        from pathlib import Path
        from pcb.net_routing import isolation, native_preview, runner
        from verification.test_autoroute_batch import CombinedBatchTests
        from verification.test_net_routing import NativeNetRoutingTests

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            source = CombinedBatchTests().project(project)
            (project / "v4.1.kicad_sch").write_text(
                '(kicad_sch (version 20250114) (generator "eeschema") '
                '(uuid "6b6b7707-0425-4195-9c79-1824e2f1a24e") (paper "A4") '
                '(lib_symbols) (sheet_instances (path "/" (page "1"))) (embedded_fonts no))',
                encoding="utf-8",
            )
            config = NativeNetRoutingTests.config()
            (project / "config").mkdir()
            policy = {
                "schema": 1,
                "max_pins": 3,
                "route": config["shared"],
                "search": config["search"],
                "search_margin_mm": 0.1,
                "priorities": {"SIGNAL": 0},
            }
            (project / "config" / "autopcb.json").write_text(
                json.dumps(policy), encoding="utf-8"
            )
            before = source.read_bytes()
            original_native = isolation.run_native
            searched = []

            def native(function, *args, **kwargs):
                """Record each preview round's first net and report no candidate.

                Stand-in for run_native; every other operation runs unchanged.
                """
                if function is native_preview.NativePreview.preview_round:
                    searched.append(args[1][0]["nets"][0]["name"])
                    return {"status": "no_candidate_found", "attempts": []}
                return original_native(function, *args, **kwargs)

            with patch_routing("run_native", side_effect=native):
                first = runner.run_project(
                    project, max_rounds=1, workers=1, single_net_search=True
                )
                state_path = (
                    project / "results" / "autoroute" / (first["run_id"] + ".json")
                )
                state = json.loads(state_path.read_text(encoding="utf-8"))
                self.assertEqual(state["target_attempts"], {"SIGNAL": 1})
                signal = next(
                    batch
                    for batch in state["queue"]
                    if batch[0]["nets"][0]["name"] == "SIGNAL"
                )
                other = next(
                    batch
                    for batch in state["queue"]
                    if batch[0]["nets"][0]["name"] == "OTHER"
                )
                state["queue"] = [signal, other]
                state_path.write_text(json.dumps(state), encoding="utf-8")
                runner.run_project(
                    project, resume=first["run_id"], max_rounds=1, workers=1
                )
            self.assertEqual(searched, ["SIGNAL", "OTHER"])
            self.assertEqual(source.read_bytes(), before)
            state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(state["target_attempts"], {"SIGNAL": 1, "OTHER": 1})

    def test_renew_preserves_attempt_fairness_on_the_same_preview(self):
        import json
        import tempfile
        from pathlib import Path
        from pcb.net_routing import isolation, native_preview, runner
        from verification.test_autoroute_batch import CombinedBatchTests
        from verification.test_net_routing import NativeNetRoutingTests

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            source = CombinedBatchTests().project(project)
            (project / "v4.1.kicad_sch").write_text(
                '(kicad_sch (version 20250114) (generator "eeschema") '
                '(uuid "6b6b7707-0425-4195-9c79-1824e2f1a24e") (paper "A4") '
                '(lib_symbols) (sheet_instances (path "/" (page "1"))) (embedded_fonts no))',
                encoding="utf-8",
            )
            config = NativeNetRoutingTests.config()
            (project / "config").mkdir()
            policy = {
                "schema": 1,
                "max_pins": 3,
                "route": config["shared"],
                "search": config["search"],
                "search_margin_mm": 0.1,
                "priorities": {"SIGNAL": 0},
            }
            (project / "config" / "autopcb.json").write_text(
                json.dumps(policy), encoding="utf-8"
            )
            before = source.read_bytes()
            original_native = isolation.run_native
            searched = []

            def native(function, *args, **kwargs):
                """Record each preview round's first net and report no candidate.

                Stand-in for run_native; every other operation runs unchanged.
                """
                if function is native_preview.NativePreview.preview_round:
                    searched.append(args[1][0]["nets"][0]["name"])
                    return {"status": "no_candidate_found", "attempts": []}
                return original_native(function, *args, **kwargs)

            with patch_routing("run_native", side_effect=native):
                first = runner.run_project(
                    project, max_rounds=1, workers=1, single_net_search=True
                )
                old_path = (
                    project / "results" / "autoroute" / (first["run_id"] + ".json")
                )
                old_bytes = old_path.read_bytes()
                renewed = runner.run_project(
                    project, renew=first["run_id"], max_rounds=1, workers=1
                )
            self.assertEqual(searched, ["SIGNAL", "OTHER"])
            self.assertEqual(source.read_bytes(), before)
            self.assertEqual(old_path.read_bytes(), old_bytes)
            state = json.loads(
                (old_path.parent / (renewed["run_id"] + ".json")).read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(state["target_attempts"], {"SIGNAL": 1, "OTHER": 1})

    def test_renew_retries_rejected_checkpoint_without_old_geometry(self):
        import json
        import tempfile
        from pathlib import Path
        from pcb.net_routing import isolation, native_preview, runner
        from verification.test_autoroute_batch import CombinedBatchTests
        from verification.test_net_routing import NativeNetRoutingTests

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            source = CombinedBatchTests().project(project)
            (project / "v4.1.kicad_sch").write_text(
                '(kicad_sch (version 20250114) (generator "eeschema") '
                '(uuid "6b6b7707-0425-4195-9c79-1824e2f1a24e") (paper "A4") '
                '(lib_symbols) (sheet_instances (path "/" (page "1"))) (embedded_fonts no))',
                encoding="utf-8",
            )
            config = NativeNetRoutingTests.config()
            (project / "config").mkdir()
            policy = {
                "schema": 1,
                "max_pins": 3,
                "route": config["shared"],
                "search": config["search"],
                "search_margin_mm": 0.1,
                "priorities": {"SIGNAL": 0},
            }
            (project / "config" / "autopcb.json").write_text(
                json.dumps(policy), encoding="utf-8"
            )
            before = source.read_bytes()
            original_native = isolation.run_native
            searched = []

            def native(function, *args, **kwargs):
                """Record each preview round and report no candidate.

                Stand-in for run_native; every other operation runs unchanged.
                """
                if function is native_preview.NativePreview.preview_round:
                    searched.append(args[1])
                    return {"status": "no_candidate_found", "attempts": []}
                return original_native(function, *args, **kwargs)

            with patch_routing("run_native", side_effect=native):
                first = runner.run_project(
                    project, max_rounds=1, workers=1, single_net_search=True
                )
                old_path = (
                    project / "results" / "autoroute" / (first["run_id"] + ".json")
                )
                state = json.loads(old_path.read_text(encoding="utf-8"))
                signal = next(
                    req
                    for group in state["queue"]
                    for req in group
                    if req["nets"][0]["name"] == "SIGNAL"
                )
                signal.update(
                    recovery_stage=4, rip_up={"SIGNAL": [{"uuid": "obsolete"}]}
                )
                state["queue"] = [[signal]]
                state["last_result"] = {
                    "outcome": "rejected",
                    "attempts": [
                        {
                            "status": "geometric_candidate_only",
                            "checkpoints": [
                                {
                                    "net": "SIGNAL",
                                    "stage": 3,
                                    "index": 0,
                                    "bounds_mm": [99, 99, 100, 100],
                                },
                            ],
                        },
                        {"status": "native_validation_rejected"},
                    ],
                }
                state["target_attempts"] = {"SIGNAL": 8}
                old_path.write_text(json.dumps(state), encoding="utf-8")
                old_bytes = old_path.read_bytes()
                runner.run_project(
                    project, renew=first["run_id"], max_rounds=1, workers=1
                )
            self.assertEqual(searched[-1][0]["nets"][0]["name"], "SIGNAL")
            self.assertEqual(searched[-1][0]["recovery_stage"], 3)
            self.assertNotIn("obsolete", str(searched[-1]))
            self.assertNotEqual(
                searched[-1][0]["shared"]["bounds_mm"], [99, 99, 100, 100]
            )
            self.assertEqual(source.read_bytes(), before)
            self.assertEqual(old_path.read_bytes(), old_bytes)

    def test_controller_dispatches_repair_alternatives_to_two_workers(self):
        import copy
        import json
        import tempfile
        from pathlib import Path
        from pcb.net_routing import isolation, native_preview, runner
        from verification.test_autoroute_batch import CombinedBatchTests
        from verification.test_net_routing import NativeNetRoutingTests

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            source = CombinedBatchTests().project(project)
            (project / "v4.1.kicad_sch").write_text(
                '(kicad_sch (version 20250114) (generator "eeschema") '
                '(uuid "6b6b7707-0425-4195-9c79-1824e2f1a24e") (paper "A4") '
                '(lib_symbols) (sheet_instances (path "/" (page "1"))) (embedded_fonts no))',
                encoding="utf-8",
            )
            config = NativeNetRoutingTests.config()
            (project / "config").mkdir()
            policy = {
                "schema": 1,
                "max_pins": 3,
                "route": config["shared"],
                "search": config["search"],
                "search_margin_mm": 0.1,
            }
            (project / "config" / "autopcb.json").write_text(
                json.dumps(policy), encoding="utf-8"
            )
            before = source.read_bytes()
            original_native = isolation.run_native
            dispatched = []
            progress = []

            def native(function, *args, **kwargs):
                """Answer the repair searches with fixed results.

                Stand-in for run_native. Preview rounds report no candidate. The reroute
                search returns one copper rip-up request and one part move request. The
                requests dispatched as preview alternatives are recorded and each is
                rejected. Every other operation runs unchanged.
                """
                if function is native_preview.NativePreview.preview_round:
                    return {"status": "no_candidate_found", "attempts": []}
                if function is native_preview.NativePreview.reroutes:
                    marker = args[1]
                    self.assertNotIn("early_rework", marker)
                    copper = {
                        **copy.deepcopy(marker),
                        "rip_up": {"SIGNAL": [{"kind": "segment", "uuid": "old"}]},
                    }
                    move = {
                        **copy.deepcopy(marker),
                        "movable": [{"reference": "R1", "positions_mm": [[2, 2]]}],
                    }
                    return {
                        "requests": [copper, move],
                        "candidates": [],
                        "blockers": [],
                    }
                if function is native_preview.NativePreview.preview_alternatives:
                    dispatched.extend(args[1])
                    return [
                        {"status": "no_candidate_found", "attempts": []}
                        for _ in args[1]
                    ]
                return original_native(function, *args, **kwargs)

            with patch_routing("run_native", side_effect=native):
                first = runner.run_project(project, max_rounds=1, workers=1)
                path = project / "results" / "autoroute" / (first["run_id"] + ".json")
                state = json.loads(path.read_text(encoding="utf-8"))
                marker = next(
                    request
                    for batch in state["queue"]
                    for request in batch
                    if request["nets"][0]["name"] == "SIGNAL"
                )
                marker.update(recovery_stage=4, checkpoint_offset=0, early_rework=True)
                state["queue"] = [[marker]]
                state["attempted_searches"] = []
                state["target_attempts"] = {}
                path.write_text(json.dumps(state), encoding="utf-8")
                runner.run_project(
                    project,
                    resume=first["run_id"],
                    max_rounds=1,
                    workers=2,
                    progress=progress.append,
                )
            self.assertEqual(len(dispatched), 2)
            self.assertEqual(
                {bool(req.get("movable")) for req in dispatched}, {False, True}
            )
            self.assertTrue(
                any(event.get("alternative_count") == 2 for event in progress)
            )
            self.assertEqual(source.read_bytes(), before)

    def test_controller_retains_both_failed_independent_retries(self):
        import json
        import tempfile
        from pathlib import Path
        from pcb.net_routing import isolation, native_preview, runner
        from verification.test_autoroute_batch import CombinedBatchTests
        from verification.test_net_routing import NativeNetRoutingTests

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            source = CombinedBatchTests().project(project)
            (project / "v4.1.kicad_sch").write_text(
                '(kicad_sch (version 20250114) (generator "eeschema") '
                '(uuid "6b6b7707-0425-4195-9c79-1824e2f1a24e") (paper "A4") '
                '(lib_symbols) (sheet_instances (path "/" (page "1"))) (embedded_fonts no))',
                encoding="utf-8",
            )
            config = NativeNetRoutingTests.config()
            (project / "config").mkdir()
            policy = {
                "schema": 1,
                "max_pins": 3,
                "route": config["shared"],
                "search": config["search"],
                "search_margin_mm": 0.1,
            }
            (project / "config" / "autopcb.json").write_text(
                json.dumps(policy), encoding="utf-8"
            )
            before = source.read_bytes()
            original_native = isolation.run_native
            dispatched = []

            def native(function, *args, **kwargs):
                """Reject every dispatched retry.

                Stand-in for run_native. Preview rounds report no candidate. The
                requests dispatched as ordinary retries are recorded and each is
                rejected. Every other operation runs unchanged.
                """
                if function is native_preview.NativePreview.preview_round:
                    return {"status": "no_candidate_found", "attempts": []}
                if function is native_preview.NativePreview.preview_ordinary:
                    dispatched.extend(args[1])
                    alternatives = [
                        {"status": "no_candidate_found", "attempts": []}
                        for _ in args[1]
                    ]
                    return {
                        "result": alternatives[0],
                        "combined": False,
                        "alternatives": alternatives,
                        "selected_index": 0,
                    }
                return original_native(function, *args, **kwargs)

            with patch_routing("run_native", side_effect=native):
                first = runner.run_project(project, max_rounds=1, workers=1)
                path = project / "results" / "autoroute" / (first["run_id"] + ".json")
                state = json.loads(path.read_text(encoding="utf-8"))
                signal = next(
                    req
                    for batch in state["queue"]
                    for req in batch
                    if req["nets"][0]["name"] == "SIGNAL"
                )
                other = next(
                    req
                    for batch in state["queue"]
                    for req in batch
                    if req["nets"][0]["name"] == "OTHER"
                )
                signal.update(recovery_stage=0, checkpoint_offset=0)
                other.update(recovery_stage=0, checkpoint_offset=0)
                state.update(
                    queue=[[signal], [other]], attempted_searches=[], target_attempts={}
                )
                path.write_text(json.dumps(state), encoding="utf-8")
                runner.run_project(
                    project, resume=first["run_id"], max_rounds=1, workers=2
                )
            self.assertEqual(
                {req["nets"][0]["name"] for req in dispatched}, {"SIGNAL", "OTHER"}
            )
            state = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(set(state["target_attempts"]), {"SIGNAL", "OTHER"})
            self.assertEqual(
                {req["nets"][0]["name"] for batch in state["queue"] for req in batch},
                {"SIGNAL", "OTHER"},
            )
            self.assertEqual(source.read_bytes(), before)

    def test_controller_requeues_unselected_retry_after_accepting_one(self):
        import json
        import tempfile
        from pathlib import Path
        from pcb.net_routing import isolation, native_preview, runner
        from verification.test_autoroute_batch import CombinedBatchTests
        from verification.test_net_routing import NativeNetRoutingTests

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            source = CombinedBatchTests().project(project)
            schematic = project / "v4.1.kicad_sch"
            schematic.write_text(
                '(kicad_sch (version 20250114) (generator "eeschema") '
                '(uuid "6b6b7707-0425-4195-9c79-1824e2f1a24e") (paper "A4") '
                '(lib_symbols) (sheet_instances (path "/" (page "1"))) (embedded_fonts no))',
                encoding="utf-8",
            )
            config = NativeNetRoutingTests.config()
            (project / "config").mkdir()
            policy = {
                "schema": 1,
                "max_pins": 3,
                "route": config["shared"],
                "search": config["search"],
                "search_margin_mm": 0.1,
            }
            (project / "config" / "autopcb.json").write_text(
                json.dumps(policy), encoding="utf-8"
            )
            before, sch_before = source.read_bytes(), schematic.read_bytes()
            original_native = isolation.run_native

            def native(function, *args, **kwargs):
                """Report no candidate for preview rounds.

                Stand-in for run_native; every other operation runs unchanged.
                """
                if function is native_preview.NativePreview.preview_round:
                    return {"status": "no_candidate_found", "attempts": []}
                return original_native(function, *args, **kwargs)

            with patch_routing("run_native", side_effect=native):
                first = runner.run_project(project, max_rounds=1, workers=1)
            path = project / "results" / "autoroute" / (first["run_id"] + ".json")
            state = json.loads(path.read_text(encoding="utf-8"))
            signal = next(
                req
                for batch in state["queue"]
                for req in batch
                if req["nets"][0]["name"] == "SIGNAL"
            )
            other = next(
                req
                for batch in state["queue"]
                for req in batch
                if req["nets"][0]["name"] == "OTHER"
            )
            signal.update(recovery_stage=0, checkpoint_offset=0)
            other.update(recovery_stage=0, checkpoint_offset=0)
            # Overlapping windows exercise the individual-preview fallback.
            signal["shared"]["bounds_mm"] = [0, 0, 30, 8]
            other["shared"]["bounds_mm"] = [0, 0, 30, 8]
            attempts = {"SIGNAL": 2, "OTHER": 3, "TIMING": 8}
            state.update(
                queue=[[signal], [other]],
                attempted_searches=[],
                target_attempts=attempts,
            )
            path.write_text(json.dumps(state), encoding="utf-8")
            result = runner.run_project(
                project, resume=first["run_id"], max_rounds=1, workers=2
            )
            self.assertEqual(result["best_preview_opens"], 1, result)
            state = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(state["accepted_preview_batches"], 1)
            remaining = {
                req["nets"][0]["name"] for batch in state["queue"] for req in batch
            }
            self.assertEqual(len(remaining), 1)
            self.assertTrue(remaining <= {"SIGNAL", "OTHER"})
            self.assertEqual(state["target_attempts"], attempts)
            self.assertEqual(state["attempted_searches"], [])
            self.assertEqual(source.read_bytes(), before)
            self.assertEqual(schematic.read_bytes(), sch_before)

    def test_accepted_preview_drops_queued_work_for_the_nets_it_connected(self):
        import copy
        import json
        import tempfile
        from pathlib import Path
        from pcb.net_routing import isolation, native_preview, runner
        from verification.test_autoroute_batch import CombinedBatchTests
        from verification.test_net_routing import NativeNetRoutingTests

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            CombinedBatchTests().project(project)
            (project / "v4.1.kicad_sch").write_text(
                '(kicad_sch (version 20250114) (generator "eeschema") '
                '(uuid "6b6b7707-0425-4195-9c79-1824e2f1a24e") (paper "A4") '
                '(lib_symbols) (sheet_instances (path "/" (page "1"))) (embedded_fonts no))',
                encoding="utf-8",
            )
            config = NativeNetRoutingTests.config()
            (project / "config").mkdir()
            policy = {
                "schema": 1,
                "max_pins": 3,
                "route": config["shared"],
                "search": config["search"],
                "search_margin_mm": 0.1,
            }
            (project / "config" / "autopcb.json").write_text(
                json.dumps(policy), encoding="utf-8"
            )
            original_native = isolation.run_native

            def native(function, *args, **kwargs):
                """Report no candidate for preview rounds.

                Stand-in for run_native; every other operation runs unchanged.
                """
                if function is native_preview.NativePreview.preview_round:
                    return {"status": "no_candidate_found", "attempts": []}
                return original_native(function, *args, **kwargs)

            with patch_routing("run_native", side_effect=native):
                first = runner.run_project(project, max_rounds=1, workers=1)
            path = project / "results" / "autoroute" / (first["run_id"] + ".json")
            state = json.loads(path.read_text(encoding="utf-8"))
            signal, other = (
                next(
                    req
                    for batch in state["queue"]
                    for req in batch
                    if req["nets"][0]["name"] == name
                )
                for name in ("SIGNAL", "OTHER")
            )
            signal.update(recovery_stage=0, checkpoint_offset=0)
            other.update(recovery_stage=0, checkpoint_offset=0)
            later = {**copy.deepcopy(signal), "recovery_stage": 1}
            state.update(
                queue=[[signal], [later], [other]],
                attempted_searches=[],
                target_attempts={"OTHER": 5},
            )
            path.write_text(json.dumps(state), encoding="utf-8")
            runner.run_project(project, resume=first["run_id"], max_rounds=1, workers=1)
            state = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(state["accepted_preview_batches"], 1)
            self.assertEqual(
                [batch[0]["nets"][0]["name"] for batch in state["queue"]], ["OTHER"]
            )
            self.assertEqual(set(state["island_counts"]), {"OTHER"})

    def test_controller_accepts_two_disjoint_ordinary_retries_together(self):
        import json
        import tempfile
        from pathlib import Path
        from pcb.net_routing import isolation, native_preview, runner
        from verification.test_autoroute_batch import CombinedBatchTests
        from verification.test_net_routing import NativeNetRoutingTests

        with tempfile.TemporaryDirectory(prefix="autopcb-combined-controller-") as tmp:
            project = Path(tmp)
            source = CombinedBatchTests().project(project)
            schematic = project / "v4.1.kicad_sch"
            schematic.write_text(
                '(kicad_sch (version 20250114) (generator "eeschema") '
                '(uuid "6b6b7707-0425-4195-9c79-1824e2f1a24e") (paper "A4") '
                '(lib_symbols) (sheet_instances (path "/" (page "1"))) (embedded_fonts no))',
                encoding="utf-8",
            )
            config = NativeNetRoutingTests.config()
            (project / "config").mkdir()
            policy = {
                "schema": 1,
                "max_pins": 3,
                "route": config["shared"],
                "search": config["search"],
                "search_margin_mm": 0.1,
            }
            (project / "config" / "autopcb.json").write_text(
                json.dumps(policy), encoding="utf-8"
            )
            before, sch_before = source.read_bytes(), schematic.read_bytes()
            original_native = isolation.run_native

            def native(function, *args, **kwargs):
                """Report no candidate for preview rounds.

                Stand-in for run_native; every other operation runs unchanged.
                """
                if function is native_preview.NativePreview.preview_round:
                    return {"status": "no_candidate_found", "attempts": []}
                return original_native(function, *args, **kwargs)

            with patch_routing("run_native", side_effect=native):
                first = runner.run_project(project, max_rounds=1, workers=1)
            path = project / "results" / "autoroute" / (first["run_id"] + ".json")
            state = json.loads(path.read_text(encoding="utf-8"))
            signal = next(
                req
                for group in state["queue"]
                for req in group
                if req["nets"][0]["name"] == "SIGNAL"
            )
            other = next(
                req
                for group in state["queue"]
                for req in group
                if req["nets"][0]["name"] == "OTHER"
            )
            signal.update(recovery_stage=0, checkpoint_offset=0)
            other.update(recovery_stage=0, checkpoint_offset=0)
            signal["shared"]["bounds_mm"] = [0, 0, 11, 8]
            other["shared"]["bounds_mm"] = [17, 0, 30, 8]
            state.update(
                queue=[[signal], [other]], attempted_searches=[], target_attempts={}
            )
            path.write_text(json.dumps(state), encoding="utf-8")
            result = runner.run_project(
                project, resume=first["run_id"], max_rounds=1, workers=2
            )
            self.assertEqual(result["best_preview_opens"], 0, result)
            state = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(state["accepted_preview_batches"], 1)
            remaining = {
                req["nets"][0]["name"] for group in state["queue"] for req in group
            }
            self.assertTrue(
                {"SIGNAL", "OTHER"}.isdisjoint(remaining),
                (remaining, state["last_result"], state["status"]),
            )
            self.assertEqual(source.read_bytes(), before)
            self.assertEqual(schematic.read_bytes(), sch_before)

    def test_partial_combined_preview_requeues_the_failed_batch(self):
        import json
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from pcb.net_routing import batch, isolation, native_preview, runner
        from verification.test_autoroute_batch import CombinedBatchTests
        from verification.test_net_routing import NativeNetRoutingTests

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            source = CombinedBatchTests().project(project)
            schematic = project / "v4.1.kicad_sch"
            schematic.write_text(
                '(kicad_sch (version 20250114) (generator "eeschema") '
                '(uuid "6b6b7707-0425-4195-9c79-1824e2f1a24e") (paper "A4") '
                '(lib_symbols) (sheet_instances (path "/" (page "1"))) (embedded_fonts no))',
                encoding="utf-8",
            )
            config = NativeNetRoutingTests.config()
            (project / "config").mkdir()
            policy = {
                "schema": 1,
                "max_pins": 3,
                "route": config["shared"],
                "search": config["search"],
                "search_margin_mm": 0.1,
            }
            (project / "config" / "autopcb.json").write_text(
                json.dumps(policy), encoding="utf-8"
            )
            before, sch_before = source.read_bytes(), schematic.read_bytes()
            original_native, original_search = isolation.run_native, batch._search

            def seed_native(function, *args, **kwargs):
                """Report no candidate for preview rounds.

                Stand-in for run_native in the seeding run; every other operation runs
                unchanged.
                """
                if function is native_preview.NativePreview.preview_round:
                    return {"status": "no_candidate_found", "attempts": []}
                return original_native(function, *args, **kwargs)

            with patch_routing("run_native", side_effect=seed_native):
                first = runner.run_project(project, max_rounds=1, workers=1)
            path = project / "results" / "autoroute" / (first["run_id"] + ".json")
            state = json.loads(path.read_text(encoding="utf-8"))
            signal = next(
                req
                for group in state["queue"]
                for req in group
                if req["nets"][0]["name"] == "SIGNAL"
            )
            other = next(
                req
                for group in state["queue"]
                for req in group
                if req["nets"][0]["name"] == "OTHER"
            )
            signal.update(recovery_stage=0, checkpoint_offset=0)
            other.update(recovery_stage=0, checkpoint_offset=0)
            state.update(
                queue=[[signal, other]], attempted_searches=[], target_attempts={}
            )
            path.write_text(json.dumps(state), encoding="utf-8")

            def partial_search(args):
                """Replace the batch search so that net OTHER has no complete candidate.

                Every other net is searched normally.
                """
                if args[1]["nets"][0]["name"] == "OTHER":
                    return {"status": "no_complete_candidate_found", "search": {}}
                return original_search(args)

            def local_preview(function, *args, progress=None, **kwargs):
                """Run preview rounds in this process.

                Stand-in for run_native in the resumed run; every other operation goes
                through the original run_native.
                """
                if function is native_preview.NativePreview.preview_round:
                    return function(*args, **kwargs)
                return original_native(function, *args, progress=progress, **kwargs)

            with (
                patch_routing("run_native", side_effect=local_preview),
                patch.object(batch, "_search", side_effect=partial_search),
            ):
                result = runner.run_project(
                    project, resume=first["run_id"], max_rounds=1, workers=1
                )
            self.assertEqual(result["best_preview_opens"], 1, result)
            state = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(state["accepted_preview_batches"], 1)
            self.assertEqual(
                {req["nets"][0]["name"] for group in state["queue"] for req in group},
                {"OTHER"},
            )
            self.assertEqual(source.read_bytes(), before)
            self.assertEqual(schematic.read_bytes(), sch_before)

    def test_memory_ceiling_uses_half_available_with_six_gib_cap(self):
        from pcb.net_routing.resources import MemoryBudget

        gib = 1024**3
        self.assertEqual(MemoryBudget.ceiling(20 * gib), 6 * gib)
        self.assertEqual(MemoryBudget.ceiling(4 * gib), 2 * gib)
        for value in (0, -1, None, True):
            with self.assertRaises(ValueError):
                MemoryBudget.ceiling(value)

    def test_job_limit_rounds_down_to_an_operating_system_page(self):
        from pcb.net_routing.resources import MemoryBudget

        self.assertEqual(MemoryBudget.job_ceiling(2 * 4097, 4096), 4096)
        self.assertEqual(MemoryBudget.job_ceiling(2 * 8192, 4096), 8192)
        with self.assertRaises(ValueError):
            MemoryBudget.job_ceiling(1000, 4096)

    def test_reference_repairs_follow_unfinished_connectivity_sections(self):
        from pcb.net_routing.branch_checks import insert_reference_repairs

        def round_for(name):
            """Return a round of one request for the named net."""
            return [{"nets": [{"name": name}]}]

        plan = {
            "rounds": [round_for("TIMING"), round_for("DRIVER"), round_for("OTHER")],
            "island_counts": {},
        }
        repairs = {
            "rounds": [round_for("REPAIR")],
            "island_counts": {"REPAIR": 2},
            "blockers": [],
        }
        insert_reference_repairs(plan, repairs)
        self.assertEqual(
            [r[0]["nets"][0]["name"] for r in plan["rounds"]],
            ["TIMING", "DRIVER", "OTHER", "REPAIR"],
        )
        self.assertEqual(plan["island_counts"]["REPAIR"], 2)

    def test_splitting_a_repair_batch_keeps_only_the_matching_removals(self):
        from pcb.net_routing.round_queue import RoundQueue

        request = {
            "nets": [{"name": "A"}, {"name": "B"}],
            "rip_up": {
                "A": [{"uuid": "a", "kind": "segment"}],
                "B": [{"uuid": "b", "kind": "via"}],
            },
        }
        queue = []
        RoundQueue.split_failed(queue, [request], {"A": 2, "B": 2})
        self.assertEqual(set(queue[0][0]["rip_up"]), {"A"})
        self.assertEqual(set(queue[1][0]["rip_up"]), {"B"})

    def test_a_failed_plan_for_the_whole_board_is_not_retried(self):
        from pcb.net_routing.round_queue import RoundQueue

        ordinary = [{"nets": [{"name": "A"}]}]
        queue = [ordinary]
        RoundQueue.split_failed(
            queue,
            [{"nets": [{"name": "A"}, {"name": "B"}], "joint": True}],
            {"A": 2, "B": 2},
        )
        self.assertEqual(queue, [ordinary])

    def test_a_plan_for_the_whole_board_that_helped_is_repeated(self):
        from types import SimpleNamespace
        from pcb.net_routing import search_round
        from pcb.net_routing.recovery import RecoveryPolicy

        def queue_after(open_nets, joint=True):
            """The nets and kind of each queued round after an accepted one."""
            nets = [{"name": name} for name in "ABC"]
            state = {"queue": [[{"nets": [net]}] for net in nets], "reference": {}}
            run = SimpleNamespace(
                state=state,
                policy={},
                snapshot=SimpleNamespace(board_path=None),
                recovery=RecoveryPolicy(),
                attempted=set(),
                workers=1,
            )
            accepted = search_round.SearchRound(run)
            accepted.requests = [{"nets": nets, "joint": joint}]
            accepted.parallel_ordinary = accepted.combined_ordinary = False
            accepted.unfinished_combined = []
            plan = {"island_counts": dict.fromkeys(open_nets, 2), "blocked_nets": {}}
            with (
                patch_routing("_replan", return_value=plan),
                patch_routing("sha", return_value=""),
            ):
                accepted.requeue_accepted()
            return [
                ("".join(net["name"] for net in request["nets"]), "joint" in request)
                for (request,) in state["queue"]
            ]

        self.assertEqual(queue_after("AC"), [("AC", True), ("A", False), ("C", False)])
        self.assertEqual(queue_after("A"), [("A", True), ("A", False)])
        self.assertEqual(queue_after("AC", joint=False), [("A", False), ("C", False)])

    def test_reference_repairs_stay_queued_after_an_accepted_round(self):
        from copy import deepcopy
        from types import SimpleNamespace
        from pcb.net_routing import search_round, take_back_round
        from pcb.net_routing.recovery import RecoveryPolicy

        def repair(name, uuid):
            """A round that replaces copper of a connected net."""
            removal = {name: [{"kind": "segment", "uuid": uuid}]}
            return [{"nets": [{"name": name}], "rip_up": removal, "recovery_stage": 0}]

        ordinary = [{"nets": [{"name": "A"}]}]
        # A search for A that would replace copper of the board before.
        marker = {"nets": [{"name": "A"}], "recovery_stage": 4, "checkpoint_offset": 0}
        compiled = {**marker, "rip_up": {"B": [{"kind": "via", "uuid": "gone"}]}}
        plan = {
            "rounds": [ordinary],
            "blocked_nets": {},
            "island_counts": {"A": 2, "CLOCK": 2},
        }
        for kind, left in (
            (search_round.SearchRound, [ordinary, [marker]]),
            (take_back_round.TakeBackRound, [ordinary]),
        ):
            with self.subTest(kind=kind.__name__):
                state = {
                    "queue": [ordinary, repair("CLOCK", "old"), [compiled]],
                    "reference": {},
                    "best_preview_opens": 1,
                }
                run = SimpleNamespace(
                    state=state,
                    policy={},
                    snapshot=SimpleNamespace(directory=None, board_path=None),
                    recovery=RecoveryPolicy(),
                    attempted=set(),
                    target_attempts={},
                    workers=1,
                )
                accepted = kind(run)
                accepted.requests, accepted.unfinished_combined = [], []
                accepted.parallel_ordinary = accepted.combined_ordinary = False
                # The round divided the track of CLOCK.
                repairs = {
                    "rounds": [repair("CLOCK", "new")],
                    "island_counts": {"CLOCK": 2},
                    "blockers": [],
                }
                with (
                    patch_routing("_replan", return_value=deepcopy(plan)),
                    patch_routing("run_native", return_value=repairs),
                    patch_routing("sha", return_value=""),
                ):
                    accepted.requeue_accepted()
                self.assertEqual(state["queue"], [*left, repair("CLOCK", "new")])
                self.assertEqual(state["island_counts"], {"A": 2, "CLOCK": 2})

    def test_a_queue_of_repeated_searches_goes_on_to_the_next_sweep(self):
        from types import SimpleNamespace
        from pcb.net_routing import search_round
        from pcb.net_routing.recovery import search_key

        def work():
            """A queue with one search that was tried before."""
            return [[{"nets": [{"name": "A"}], "shared": {}}]]

        state = {
            "queue": work(),
            "reference": {},
            "best_preview_opens": 6,
            "sweep_start_opens": 6,
            "failed_sweeps": 0,
        }
        run = SimpleNamespace(
            state=state,
            policy={},
            snapshot=None,
            attempted={search_key(work()[0][0])},
            target_attempts={},
            search_limits={},
            seconds_per_batch=None,
            workers=1,
            check_sources=lambda: None,
        )
        sweeps = []

        def replan(_snapshot, _policy, _reference, single, offset, **_options):
            """Record the kind of sweep and plan the same search again."""
            sweeps.append((single, offset))
            return {"rounds": work(), "blocked_nets": {}, "island_counts": {"A": 2}}

        with patch_routing("_replan", side_effect=replan):
            while state["queue"]:
                search_round.SearchRound(run).execute()
        self.assertEqual(sweeps, [(True, 1), (True, 2)])
        self.assertEqual(state["skipped_duplicate_batches"], 3)

    def test_failed_checkpoint_tries_distinct_island_combinations_then_stops(self):
        from pcb.net_routing.round_queue import RoundQueue
        from pcb.net_routing.recovery import RecoveryPolicy

        queue = []
        request = {"nets": [{"name": "BUS"}], "checkpoint_offset": 0}
        RoundQueue.split_failed(
            queue, [request], {"BUS": 5}, recovery=RecoveryPolicy(stages=0)
        )
        self.assertEqual(queue[0][0]["checkpoint_offset"], 1)
        next_request = queue.pop(0)[0]
        RoundQueue.split_failed(
            queue, [next_request], {"BUS": 5}, recovery=RecoveryPolicy(stages=0)
        )
        self.assertEqual(queue[0][0]["checkpoint_offset"], 2)
        last_request = queue.pop(0)[0]
        RoundQueue.split_failed(
            queue, [last_request], {"BUS": 5}, recovery=RecoveryPolicy(stages=0)
        )
        self.assertEqual(queue, [])
        RoundQueue.split_failed(
            queue, [request], {"BUS": 2}, recovery=RecoveryPolicy(stages=0)
        )
        self.assertEqual(queue, [])

    def test_unchanged_net_evidence_requires_all_copper_and_pads_to_match(self):
        from pcb import route_validation

        helper = route_validation.stable_connection_items
        board = (
            '(kicad_pcb (footprint "x" (layer "B.Cu") (uuid "fp") (at 1 2) '
            '(pad "1" smd rect (net "P") (uuid "pad"))) '
            '(segment (start 0 0) (end 1 0) (width .2) (layer "B.Cu") '
            '(net "P") (uuid "s1")))'
        ).encode()
        stable = helper(board, board)
        self.assertEqual(stable.get("pad"), "P")
        self.assertIn("P", stable.values())
        changed_copper = board.replace(b"(width .2)", b"(width .3)")
        self.assertEqual(helper(board, changed_copper), {})
        changed_pad = board.replace(b"(at 1 2)", b"(at 1 3)")
        self.assertEqual(helper(board, changed_pad), {})
        zone_added = board[:-1] + b'(zone (net "P") (uuid "zone")))'
        self.assertEqual(helper(board, zone_added), {})

    def test_warning_anchor_can_change_only_when_the_net_is_proven_unchanged(self):
        from pcb.net_routing.report_check import verify_resume_reports

        baseline = {
            "open_connections": 2,
            "ignored_checks": [],
            "violation_keys": [["connection_width", "warning", ["a", "b"]]],
            "parity_keys": [],
        }
        candidate = {
            **baseline,
            "open_connections": 1,
            "violation_keys": [["connection_width", "warning", ["a", "pad"]]],
        }
        stable = {"a": "POWER", "b": "POWER", "pad": "POWER"}
        verify_resume_reports(
            baseline, candidate, expected_opens=1, stable_connection_items=stable
        )
        disjoint = {
            **candidate,
            "violation_keys": [["connection_width", "warning", ["c", "pad"]]],
        }
        verify_resume_reports(
            baseline,
            disjoint,
            expected_opens=1,
            stable_connection_items={**stable, "c": "POWER"},
        )
        for unsafe in (
            {"a": "POWER", "b": "POWER"},
            {"a": "POWER", "b": "POWER", "pad": "OTHER"},
        ):
            with self.assertRaisesRegex(RuntimeError, "violations"):
                verify_resume_reports(
                    baseline,
                    candidate,
                    expected_opens=1,
                    stable_connection_items=unsafe,
                )
        extra = {**candidate, "violation_keys": candidate["violation_keys"] * 2}
        with self.assertRaisesRegex(RuntimeError, "violations"):
            verify_resume_reports(
                baseline, extra, expected_opens=1, stable_connection_items=stable
            )

    def test_net_reconciliation_may_expose_opens_but_never_new_violations(self):
        from pcb.net_routing.report_check import verify_resume_reports

        baseline = {
            "open_connections": 2,
            "errors": 0,
            "warnings": 0,
            "ignored_checks": [],
            "violation_keys": [],
            "error_details": [],
            "parity_keys": [["net_conflict", "warning", ["pad"]]],
        }
        candidate = {**baseline, "open_connections": 3, "parity_keys": []}
        with self.assertRaisesRegex(RuntimeError, "open-connection"):
            verify_resume_reports(baseline, candidate, expected_opens=3)
        verify_resume_reports(
            baseline, candidate, expected_opens=3, allow_open_increase=True
        )
        with self.assertRaisesRegex(RuntimeError, "violations"):
            verify_resume_reports(
                baseline,
                {
                    **candidate,
                    "violation_keys": [["shorting_items", "error", ["a"]]],
                    "errors": 1,
                    "error_details": [],
                },
                expected_opens=3,
                allow_open_increase=True,
            )
        with self.assertRaises(ValueError):
            verify_resume_reports(
                baseline, candidate, expected_opens=3, allow_open_increase=1
            )
        with self.assertRaisesRegex(RuntimeError, "open-connection"):
            verify_resume_reports(
                {
                    key: value
                    for key, value in baseline.items()
                    if key != "open_connections"
                },
                candidate,
                expected_opens=3,
                allow_open_increase=True,
            )

    def test_identical_source_reports_allow_only_equivalent_warning_anchors(self):
        from pcb.net_routing.report_check import verify_resume_reports

        baseline = {
            "open_connections": 2,
            "errors": 0,
            "warnings": 1,
            "exclusions": 0,
            "parity_findings": 0,
            "ignored_checks": [],
            "violation_keys": [["connection_width", "warning", ["pad", "a"]]],
            "parity_keys": [],
        }
        candidate = {
            **baseline,
            "violation_keys": [["connection_width", "warning", ["pad", "b"]]],
        }
        with self.assertRaisesRegex(RuntimeError, "violations"):
            verify_resume_reports(baseline, candidate, expected_opens=2)
        verify_resume_reports(
            baseline, candidate, expected_opens=2, identical_inputs=True
        )
        changed = {
            **candidate,
            "violation_keys": [["clearance", "error", ["pad", "b"]]],
        }
        with self.assertRaises(RuntimeError):
            verify_resume_reports(
                baseline, changed, expected_opens=2, identical_inputs=True
            )
        with self.assertRaises(RuntimeError):
            verify_resume_reports(
                baseline,
                {**candidate, "warnings": 2},
                expected_opens=2,
                identical_inputs=True,
            )

    def test_identical_source_detection_includes_settings_and_libraries(self):
        import hashlib
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from pcb.net_routing import resume_check

        helper = resume_check._same_snapshot_inputs
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            copied = root / "copy"
            source.mkdir()
            copied.mkdir()
            files = {
                "Board.kicad_pcb": b"board",
                "Board.kicad_dru": b"rules",
                "Board.kicad_pro": b"settings",
                "libraries/custom.kicad_sym": b"symbols",
            }
            for name, data in files.items():
                (source / name).parent.mkdir(parents=True, exist_ok=True)
                (copied / name).parent.mkdir(parents=True, exist_ok=True)
                (source / name).write_bytes(data)
                (copied / name).write_bytes(data)
            copies = {
                source / name: hashlib.sha256((source / name).read_bytes()).hexdigest()
                for name in files
            }
            snapshot = SimpleNamespace(
                source=source / "Board.kicad_pcb",
                directory=copied,
                board_path=copied / "Board.kicad_pcb",
                copies=copies,
                input_name=lambda path: path.relative_to(source),
            )
            self.assertTrue(helper(snapshot, b"board"))
            for name, data in files.items():
                (copied / name).write_bytes(b"changed")
                self.assertFalse(helper(snapshot, b"board"), name)
                (copied / name).write_bytes(data)

    def test_resume_rechecks_native_drc_and_does_not_trust_saved_counts(self):
        from pcb.net_routing.report_check import verify_resume_reports

        baseline = {
            "open_connections": 10,
            "ignored_checks": [],
            "violation_keys": [["warning_a", "warning", ["a"]]],
            "parity_keys": [],
        }
        candidate = {
            "open_connections": 9,
            "ignored_checks": [],
            "violation_keys": [["warning_a", "warning", ["a"]]],
            "parity_keys": [],
        }
        verify_resume_reports(baseline, candidate, expected_opens=9)
        with self.assertRaisesRegex(RuntimeError, "open"):
            verify_resume_reports(baseline, candidate, expected_opens=8)
        altered = {**candidate, "violation_keys": [["warning_b", "warning", ["b"]]]}
        with self.assertRaisesRegex(RuntimeError, "violations"):
            verify_resume_reports(baseline, altered, expected_opens=9)
        with self.assertRaisesRegex(RuntimeError, "ignored"):
            verify_resume_reports(
                baseline,
                {**candidate, "ignored_checks": ["shorting_items"]},
                expected_opens=9,
            )

    def test_resume_preserves_an_exact_replacement_warning_but_not_changed_copper(self):
        from pcb.net_routing.prepare import summarize_drc
        from pcb.net_routing.report_check import verify_resume_reports
        from pcb.route_validation import _segment_identities

        def summary(identifier, width, opens):
            """Return the DRC summary of a board with one segment.

            Inputs:
                identifier: uuid of the segment, which carries a dangling-track warning.
                width: segment width in mm.
                opens: number of unconnected items in the report.
            Outputs:
                The summarized report, bound to the segment identities of that board.
            """
            source = (
                f"(kicad_pcb (segment (start 1 2) (end 3 2) (width {width}) "
                f'(layer "F.Cu") (net "N") (uuid "{identifier}")))'
            ).encode()
            report = {
                "violations": [
                    {
                        "type": "track_dangling",
                        "severity": "warning",
                        "items": [{"uuid": identifier}],
                    }
                ],
                "unconnected_items": [{}] * opens,
                "schematic_parity": [],
                "included_severities": ["error", "warning", "exclusion"],
                "ignored_checks": [],
            }
            return summarize_drc(report, segment_identities=_segment_identities(source))

        baseline = summary("old", ".2", 10)
        candidate = summary("new", ".2", 9)
        verify_resume_reports(baseline, candidate, expected_opens=9)
        with self.assertRaisesRegex(RuntimeError, "violations"):
            verify_resume_reports(baseline, summary("new", ".21", 9), expected_opens=9)

    def test_resume_rejects_worsened_existing_error_even_with_same_item_ids(self):
        from pcb.net_routing.prepare import summarize_drc
        from pcb.net_routing.report_check import verify_resume_reports

        def summary(actual, opens, place=0):
            """Return the DRC summary of a report with one copper-edge clearance error.

            Inputs:
                actual: measured clearance in mm named in the error description.
                opens: number of unconnected items in the report.
                place: position of the pad.
            Outputs:
                The summarized report.
            """
            finding = {
                "type": "copper_edge_clearance",
                "severity": "error",
                "description": f"required 0.5 mm, actual {actual} mm",
                "items": [{"uuid": "pad", "pos": place}, {"uuid": "hole"}],
            }
            return summarize_drc(
                {
                    "violations": [finding],
                    "unconnected_items": [{}] * opens,
                    "schematic_parity": [],
                    "included_severities": ["error", "warning", "exclusion"],
                    "ignored_checks": [],
                }
            )

        baseline = summary("0.4214", 10)
        verify_resume_reports(baseline, summary("0.4214", 9), expected_opens=9)
        # A part that moved along the edge keeps its error at another place.
        verify_resume_reports(baseline, summary("0.45", 9, place=3), expected_opens=9)
        with self.assertRaisesRegex(RuntimeError, "actual 0.3000 mm"):
            verify_resume_reports(baseline, summary("0.3000", 9), expected_opens=9)

    def test_resume_with_existing_errors_requires_detailed_evidence(self):
        from pcb.net_routing.report_check import verify_resume_reports

        baseline = {
            "open_connections": 10,
            "ignored_checks": [],
            "violation_keys": [["clearance", "error", ["pad", "hole"]]],
            "parity_keys": [],
        }
        candidate = {**baseline, "open_connections": 9}
        with self.assertRaisesRegex(RuntimeError, "error"):
            verify_resume_reports(baseline, candidate, expected_opens=9)

    def test_resume_never_hides_a_second_new_dangling_endpoint(self):
        from pcb.net_routing.report_check import verify_resume_reports

        def report(opens, warnings):
            """Return a saved DRC report with one dangling-track violation per warning.

            Inputs:
                opens: number of open connections.
                warnings: list of [severity, item identifiers] pairs.
            Outputs:
                The report in the form the resume check reads.
            """
            return {
                "open_connections": opens,
                "ignored_checks": [],
                "violation_keys": [
                    ["track_dangling", level, [f"track-{index}"]]
                    for index, (level, _) in enumerate(warnings)
                ],
                "dangling_warnings": warnings,
                "parity_keys": [],
            }

        baseline = report(10, [["warning", ["a", "b"]]])
        verify_resume_reports(
            baseline, report(9, [["warning", ["a"]]]), expected_opens=9
        )
        with self.assertRaisesRegex(RuntimeError, "violations"):
            verify_resume_reports(
                baseline, report(9, [["warning", ["a", "new"]]]), expected_opens=9
            )
        with self.assertRaisesRegex(RuntimeError, "violations"):
            verify_resume_reports(
                baseline,
                report(9, [["warning", ["a"]], ["warning", ["b"]]]),
                expected_opens=9,
            )
        with self.assertRaisesRegex(RuntimeError, "violations"):
            verify_resume_reports(
                baseline, report(9, [["error", ["a"]]]), expected_opens=9
            )
        previous = report(10, [["warning", ["a"]], ["warning", ["b"]]])
        verify_resume_reports(
            previous, report(9, [["warning", ["a", "b"]]]), expected_opens=9
        )

    def test_empty_work_queue_reports_measured_opens_and_retains_historical_checkpoint(
        self,
    ):
        import json
        from pathlib import Path
        import tempfile
        from pcb.net_routing.run_status import PreviewStatus, read_status

        self.assertEqual(
            PreviewStatus.stopped(
                {"queue": ["reference-repair"], "best_preview_opens": 0}
            ),
            "paused",
        )
        for pending, status in ((True, "paused"), (False, "stalled")):
            pairs = [
                {"pending": False, "legs": [], "unreached": {}},
                {"pending": pending, "legs": [], "unreached": {}},
            ]
            state = {"queue": [], "best_preview_opens": 2, "coupled_pairs": pairs}
            self.assertEqual(PreviewStatus.stopped(state), status)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            record = root / "results" / "autoroute" / ("a" * 32 + ".json")
            record.parent.mkdir(parents=True)
            for opens, expected in (
                (0, "preview_zero_opens"),
                (2, "stalled"),
                (None, "stalled"),
                (False, "stalled"),
            ):
                with self.subTest(opens=opens):
                    state = {
                        "schema": 1,
                        "run_id": record.stem,
                        "status": "stalled",
                        "queue": [],
                        "best_preview_opens": opens,
                    }
                    original = json.dumps(state).encode()
                    record.write_bytes(original)
                    report = read_status(root, record.stem)
                    self.assertEqual(PreviewStatus.stopped(state), expected)
                    self.assertEqual(report["status"], expected)
                    self.assertEqual(record.read_bytes(), original)

    def test_stalled_checkpoint_can_be_resumed_with_a_new_plan(self):
        from pcb.net_routing.run_restore import resume_stalled

        state = {
            "status": "stalled",
            "best_preview_opens": 7,
            "failed_sweeps": 3,
            "take_back": {"failed": 3},
        }
        plan = {
            "rounds": [[{"nets": [{"name": "N"}]}]],
            "blocked_nets": {},
            "island_counts": {"N": 2},
        }
        self.assertTrue(resume_stalled(state, plan))
        self.assertEqual(state["status"], "running")
        self.assertEqual(state["sweep_start_opens"], 7)
        self.assertEqual(state["resume_count"], 1)
        self.assertEqual(state["queue"], plan["rounds"])
        self.assertEqual(state["take_back"]["failed"], 0)

    def test_reference_repair_is_progress_only_when_coverage_improves_without_new_opens(
        self,
    ):
        from pcb.net_routing.preview_judge import PreviewJudge

        self.assertTrue(PreviewJudge.is_improvement(10, 9, {}))
        self.assertTrue(
            PreviewJudge.is_improvement(
                10, 10, {"status": "unverified", "comparable_missing_samples": [9, 3]}
            )
        )
        self.assertFalse(
            PreviewJudge.is_improvement(
                10, 11, {"status": "unverified", "comparable_missing_samples": [9, 0]}
            )
        )
        self.assertFalse(
            PreviewJudge.is_improvement(
                10, 10, {"status": "degraded", "comparable_missing_samples": [9, 3]}
            )
        )
        self.assertFalse(
            PreviewJudge.is_improvement(
                10, 9, {"status": "degraded", "comparable_missing_samples": [9, 3]}
            )
        )
        self.assertFalse(
            PreviewJudge.is_improvement(
                10, 10, {"status": "unverified", "comparable_missing_samples": None}
            )
        )

    def test_unsupported_search_stops_instead_of_moving_on(self):
        from unittest import mock
        from pcb.net_routing import batch
        from pcb.net_routing.checkpoint import UnsupportedRoutingRequest

        with mock.patch.object(
            batch,
            "plan_nets",
            side_effect=UnsupportedRoutingRequest("repair needs more fragments"),
        ):
            with self.assertRaisesRegex(UnsupportedRoutingRequest, "fragments"):
                batch._search((".", {}))
        with mock.patch.object(
            batch, "plan_nets", side_effect=RuntimeError("sources changed")
        ):
            with self.assertRaisesRegex(RuntimeError, "sources changed"):
                batch._search((".", {}))

    def test_unexpected_value_error_is_not_misreported_as_an_unsupported_request(self):
        from unittest import mock
        from pcb.net_routing import batch

        with mock.patch.object(
            batch, "plan_nets", side_effect=ValueError("unexpected rule failure")
        ):
            with self.assertRaisesRegex(ValueError, "unexpected rule failure"):
                batch._search((".", {}))

    def test_missing_search_statistics_are_not_reported_as_zero(self):
        from io import StringIO
        from core.console import Console
        from pcb.net_routing.presentation import RoutingDisplay
        from pcb.net_routing.attempt_summary import summarize_attempts

        attempts = summarize_attempts({"attempts": [{"status": "already_connected"}]})
        self.assertIsNone(attempts[0]["path_calls"])
        self.assertIsNone(attempts[0]["elapsed_seconds"])
        output = StringIO()
        display = RoutingDisplay(Console(verbose=True, stream=output))
        display(
            {
                "event": "round",
                "saved_opens": 5,
                "preview_opens": 4,
                "result": {"outcome": "accepted_preview", "attempts": attempts},
            }
        )
        self.assertEqual(output.getvalue().count("Not recorded"), 2)

    def test_failed_search_reports_why_without_emitting_large_candidates(self):
        from pcb.net_routing.attempt_summary import summarize_attempts

        result = {
            "attempts": [
                {
                    "status": "no_complete_candidate_found",
                    "search": {
                        "limits_hit": ["seconds"],
                        "failures": {"blocked": 5},
                        "path_calls": 4,
                        "elapsed_seconds": 2,
                    },
                    "trials": [
                        {
                            "joint_plan": {"status": "not_converged"},
                            "cut_off": ["SIGNAL"],
                        }
                    ],
                    "unvalidated_campaign_changes": ["large private data"],
                }
            ]
        }
        summary = summarize_attempts(result)
        self.assertEqual(summary[0]["limits_hit"], ["seconds"])
        self.assertEqual(summary[0]["joint_plan"], {"status": "not_converged"})
        self.assertEqual(summary[0]["failures"], {"blocked": 5})
        self.assertEqual(summary[0]["cut_off"], ["SIGNAL"])
        self.assertNotIn("unvalidated_campaign_changes", summary[0])

    def test_rejection_summary_preserves_broken_net_and_parity_details(self):
        from pcb.net_routing.attempt_summary import summarize_attempts

        result = {
            "status": "rejected",
            "attempts": [],
            "validation": {
                "new_violations": [],
                "new_schematic_parity": [
                    {"type": "pin_to_pin", "description": "Connection differs"}
                ],
                "broken_existing_connections": [
                    {
                        "net": "GND",
                        "representative": "pad-a",
                        "disconnected_items": ["via-b", "pad-c"],
                    }
                ],
                "unjoined_nets": ["VDD"],
            },
        }
        diagnostic = summarize_attempts(result)[-1]
        self.assertIn("leave parts of their net apart: VDD", diagnostic["reason"])
        self.assertIn("new schematic parity", diagnostic["reason"])
        self.assertIn("broken existing connections", diagnostic["reason"])
        self.assertTrue(
            any("GND" in item["reason"] for item in diagnostic["rejected_candidates"])
        )
        broken = next(
            item
            for item in diagnostic["rejected_candidates"]
            if item.get("net") == "GND"
        )
        self.assertEqual(broken["representative"], "pad-a")
        self.assertEqual(broken["disconnected_items"], ["via-b", "pad-c"])
        self.assertTrue(
            any(
                "Connection differs" in item["reason"]
                for item in diagnostic["rejected_candidates"]
            )
        )

    def test_rejection_summary_includes_distinct_violation_types(self):
        from pcb.net_routing.attempt_summary import summarize_attempts

        violations = [
            {"type": "clearance", "severity": "error", "description": "copper"}
        ] * 4
        violations += [
            {"type": "hole_clearance", "severity": "error", "description": "hole"},
            {
                "type": "courtyards_overlap",
                "severity": "error",
                "description": "courtyard",
            },
            {"type": "track_dangling", "severity": "warning", "description": "tail"},
        ]
        summary = summarize_attempts(
            {
                "status": "rejected",
                "attempts": [],
                "validation": {"new_violations": violations},
            }
        )[-1]
        reasons = [item["reason"] for item in summary["rejected_candidates"]]
        for kind in (
            "clearance",
            "hole_clearance",
            "courtyards_overlap",
            "track_dangling",
        ):
            self.assertTrue(
                any(reason.startswith(kind + ":") for reason in reasons), kind
            )

    def test_failed_run_is_not_reported_as_running(self):
        import json
        import tempfile
        from pathlib import Path
        from pcb.net_routing.run_store import RunState

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "state.json"
            state = {"status": "running", "queue": ["pending"]}
            target.write_text(json.dumps(state), encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "example"):
                with RunState.record_failures(target, state):
                    state["queue"].clear()
                    raise RuntimeError("example")
            saved = json.loads(target.read_text())
            self.assertEqual(saved["status"], "failed")
            self.assertEqual(saved["queue"], ["pending"])

    def test_status_detects_a_run_terminated_without_a_final_save(self):
        import json
        import tempfile
        from pathlib import Path
        from pcb.net_routing.run_status import read_status

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "results" / "autoroute"
            output.mkdir(parents=True)
            run_id = "a" * 32
            target = output / f"{run_id}.json"
            state = {
                "schema": 1,
                "run_id": run_id,
                "status": "running",
                "checkpoint": {"unchanged": True},
                "queue": ["pending"],
            }
            target.write_text(json.dumps(state), encoding="utf-8")
            (output / "active.lock").write_bytes(b"0")
            before = target.read_bytes()
            result = read_status(root, run_id)
            self.assertEqual(result["status"], "interrupted")
            self.assertIn("checkpoint", result["failure"].lower())
            self.assertEqual(target.read_bytes(), before)

    def test_status_keeps_running_when_the_active_lock_is_held(self):
        import json
        import tempfile
        from pathlib import Path
        from pcb.net_routing.run_status import read_status
        from pcb.net_routing.run_store import _exclusive

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "results" / "autoroute"
            output.mkdir(parents=True)
            run_id = "a" * 32
            (output / f"{run_id}.json").write_text(
                json.dumps({"schema": 1, "run_id": run_id, "status": "running"}),
                encoding="utf-8",
            )
            with _exclusive(output / "active.lock"):
                self.assertEqual(read_status(root, run_id)["status"], "running")

    def test_resume_recommendation_requires_renewal_when_tools_change(self):
        from pcb.net_routing.run_status import RunStatus

        checkpoint = {
            "inputs": {"board": "original"},
            "policy": "p",
            "tools": {"planner": "old"},
        }
        self.assertEqual(
            RunStatus.resume_action(
                checkpoint, {"board": "original"}, "p", {"planner": "new"}
            ),
            "renew",
        )
        self.assertEqual(
            RunStatus.resume_action(
                checkpoint, {"board": "changed"}, "p", {"planner": "new"}
            ),
            "restart",
        )
        self.assertEqual(
            RunStatus.resume_action(
                checkpoint, {"board": "original"}, "p", {"planner": "old"}
            ),
            "resume",
        )

    def test_status_displays_the_required_resume_action(self):
        from io import StringIO
        from core.console import Console
        from pcb.net_routing.presentation import show_run

        output = StringIO()
        show_run(
            Console(stream=output),
            {
                "status": "interrupted",
                "run_id": "a" * 32,
                "resume_action": "renew",
            },
        )
        self.assertIn("--renew " + "a" * 32, output.getvalue())
        self.assertNotIn("--resume ", output.getvalue())

    def test_verbose_status_aggregates_repeated_reference_blockers_without_changing_evidence(
        self,
    ):
        from io import StringIO
        from core.console import Console
        from pcb.net_routing.presentation import show_run

        reasons = [
            "Reference conflict a: no editable track or via",
            "Reference conflict b: no editable track or via",
            "Reference conflict c: net requires separate review",
        ]
        output = StringIO()
        report = {"status": "paused", "reference_repair_blockers": list(reasons)}
        show_run(Console(verbose=True, stream=output), report)
        self.assertIn("no editable track or via (2)", output.getvalue())
        self.assertIn("net requires separate review (1)", output.getvalue())
        self.assertNotIn("Reference conflict a", output.getvalue())
        self.assertEqual(report["reference_repair_blockers"], reasons)

    def test_the_summary_names_the_connections_that_stay_open(self):
        from io import StringIO
        from core.console import Console
        from pcb.net_routing.presentation import show_run

        report = {
            "status": "stalled",
            "open_items": [
                [{"description": f"Pad 1 of R{i}"}, {"description": f"Pad 2 of C{i}"}]
                for i in range(12)
            ],
        }
        for verbose, named in ((False, 10), (True, 12)):
            output = StringIO()
            show_run(Console(verbose=verbose, stream=output), report)
            with self.subTest(verbose=verbose):
                text = output.getvalue()
                self.assertIn("Open: Pad 1 of R0 to Pad 2 of C0", text)
                self.assertEqual(text.count("Pad 1 of R"), named)
                self.assertEqual("Open: 2 more" in text, not verbose)

    def test_the_summary_tells_where_the_tracks_of_a_pair_run(self):
        from io import StringIO
        from core.console import Console
        from pcb.net_routing.presentation import show_run

        ends = {"from": "J1", "to": "U2", "lengths_mm": [14.0721, 14.575]}
        report = {
            "status": "paused",
            "coupled_pairs": [
                {"nets": ["D+", "D-"], "legs": [{**ends, "vias": 0}]},
                {"nets": ["TX+", "TX-"], "legs": [{**ends, "vias": 1}]},
                {"nets": ["RX+", "RX-"], "legs": []},
            ],
        }
        output = StringIO()
        show_run(Console(stream=output), report)
        text = " ".join(output.getvalue().split())
        self.assertIn("Side by side: D+ / D- from J1 to U2, 14.07 and 14.57 mm", text)
        self.assertIn("TX- from J1 to U2, 14.07 and 14.57 mm, 1 via(s) in each", text)
        self.assertNotIn("RX", text)

    def test_heartbeat_reports_during_a_long_search_and_stops(self):
        from queue import Queue
        from threading import current_thread
        from core.console import ProgressHeartbeat

        reports = Queue()

        def record(event):
            """Queue the calling thread together with the event it received."""
            reports.put((current_thread(), event))

        with ProgressHeartbeat(record, interval=0.01):
            worker, event = reports.get(timeout=5)
            self.assertEqual(event["event"], "heartbeat")
        self.assertFalse(worker.is_alive())

    def test_cli_enforces_and_records_the_aggregate_memory_limit(self):
        from contextlib import contextmanager, redirect_stdout
        from io import StringIO
        from unittest import mock
        from pcb.net_routing import autoroute_cli

        @contextmanager
        def bounded(**kwargs):
            """Replace limit_resources with a job commit limit of 1234 bytes."""
            yield {"job_commit_limit_bytes": 1234}

        with (
            mock.patch.object(autoroute_cli, "limit_resources", bounded),
            mock.patch.object(
                autoroute_cli, "run_project", return_value={"status": "paused"}
            ) as run,
            redirect_stdout(StringIO()),
        ):
            self.assertEqual(
                autoroute_cli.main(["--project", ".", "run", "--max-rounds", "1"]), 0
            )
        self.assertEqual(
            run.call_args.kwargs["resource_limits"]["job_commit_limit_bytes"], 1234
        )

    def test_an_explicit_exclusion_remains_visible_as_a_blocker(self):
        from pcb.net_routing.controller import make_work_plan

        preparation = {
            "unqualified_nets": [],
            "work": {
                "items": [
                    {
                        "name": "X",
                        "priority": 1,
                        "window": (0.0, 0.0, 1.0, 1.0),
                        "island_count": 2,
                    }
                ]
            },
            "reference_copper": {"high_speed_nets": []},
        }
        policy = {
            "exclude_nets": ["X"],
            "route": {"layers": ["B.Cu"], "step_mm": 0.1},
            "search": {},
        }
        plan = make_work_plan(preparation, policy)
        self.assertEqual(plan["rounds"], [])
        self.assertIn("X", plan["blocked_nets"])

    def test_nets_the_schematic_contradicts_are_left_alone_and_explained(self):
        from pcb.net_routing.controller import conflict_policy, make_work_plan

        preparation = {
            "unqualified_nets": [],
            "work": {
                "items": [
                    {
                        "name": name,
                        "priority": 1,
                        "window": (0.0, 0.0, 1.0, 1.0),
                        "island_count": 2,
                    }
                    for name in ("X", "Y", "Z")
                ]
            },
        }
        policy = {
            "exclude_nets": ["X"],
            "route": {"layers": ["B.Cu"], "step_mm": 0.1},
            "search": {},
        }
        for unknown in ([], None):
            checks = {"parity_blocked_nets": unknown}
            self.assertEqual(conflict_policy(policy, checks), policy)
        run = conflict_policy(policy, {"parity_blocked_nets": ["NEW", "Y"]})
        self.assertEqual(run["exclude_nets"], ["NEW", "X", "Y"])
        plan = make_work_plan(preparation, run)
        self.assertEqual(plan["island_counts"], {"Z": 2})
        self.assertEqual(plan["blocked_nets"]["X"], "excluded by routing policy")
        self.assertIn("schematic", plan["blocked_nets"]["Y"])

    def test_nets_of_unplaced_parts_share_one_reason_with_all_the_parts(self):
        from pcb.net_routing.controller import make_work_plan

        plan = make_work_plan(
            {
                "unqualified_nets": [],
                "work": {
                    "items": [],
                    "unplaced": {"GND": ("C20", "C21"), "VDD": ("C20", "U1")},
                },
            },
            {},
        )
        self.assertEqual(
            plan["blocked_nets"],
            dict.fromkeys(
                ("GND", "VDD"), "place these parts on the board first: C20, C21, U1"
            ),
        )

    def test_unqualified_nets_remain_visible_but_are_not_scheduled(self):
        from pcb.net_routing.controller import make_work_plan

        preparation = {
            "unqualified_nets": ["POWER"],
            "work": {
                "items": [
                    {
                        "name": "POWER",
                        "priority": 0,
                        "window": (0.0, 0.0, 1.0, 1.0),
                        "island_count": 2,
                    },
                    {
                        "name": "SIGNAL",
                        "priority": 1,
                        "window": (2.0, 0.0, 3.0, 1.0),
                        "island_count": 2,
                    },
                ]
            },
            "reference_copper": {"high_speed_nets": []},
        }
        plan = make_work_plan(
            preparation, {"route": {"layers": ["B.Cu"], "step_mm": 0.1}, "search": {}}
        )
        self.assertEqual(
            [
                net["name"]
                for group in plan["rounds"]
                for request in group
                for net in request["nets"]
            ],
            ["SIGNAL"],
        )
        self.assertIn("POWER", plan["blocked_nets"])
        with self.assertRaisesRegex(ValueError, "qualification"):
            make_work_plan(
                {
                    key: value
                    for key, value in preparation.items()
                    if key != "unqualified_nets"
                },
                {},
            )


if __name__ == "__main__":
    unittest.main()
