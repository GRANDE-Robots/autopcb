"""test_launcher.py: check the single tools entry point.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import argparse
import contextlib
import importlib
import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import launcher as run
from core.compat import file_sha256

SCRIPTS = Path(__file__).resolve().parents[1]


class LauncherTests(unittest.TestCase):
    """Tests for the core launcher: interruption, action specs and arguments."""

    def test_interruption_does_not_print_a_python_traceback(self):
        messages = io.StringIO()
        with mock.patch.object(run.subprocess, "run", side_effect=KeyboardInterrupt):
            with contextlib.redirect_stderr(messages):
                try:
                    status = run.main(
                        ["--kicad-python", sys.executable, "pcb", "plan-route"]
                    )
                except KeyboardInterrupt:
                    self.fail("Launcher leaked KeyboardInterrupt")
        self.assertEqual(status, 130)
        self.assertIn("stopped", messages.getvalue().lower())
        self.assertNotIn("Traceback", messages.getvalue())

    def args(self, group, action=None):
        """Return launcher arguments for an example project and Python path.

        Inputs:
            group: action group name.
            action: action name or None.
        Outputs:
            An argparse.Namespace with project, kicad_python, group and action.
        """
        return argparse.Namespace(
            project=Path("example-project"),
            kicad_python=Path("kicad-python.exe"),
            group=group,
            action=action,
        )

    def shards(self, folder: Path, count: int) -> list[list[str]]:
        """Return the modules of each of ``count`` shards of a folder."""
        return [
            run.TestShard(f"{part}/{count}").modules(folder)
            for part in range(1, count + 1)
        ]

    def test_every_module_is_in_exactly_one_shard(self):
        folder = SCRIPTS / "verification"
        everything = sorted(
            f"verification.{path.stem}" for path in folder.glob("test_*.py")
        )
        for count in (1, 2, 3, 4):
            with self.subTest(count=count):
                parts = self.shards(folder, count)
                self.assertEqual(sorted(sum(parts, [])), everything)
                self.assertEqual(parts, self.shards(folder, count))
        for value in ("0/2", "3/2", "a/b", "2"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                run.TestShard(value)

    def test_a_new_module_runs_in_one_shard_without_an_entry(self):
        with tempfile.TemporaryDirectory(prefix="autopcb-shard-") as tmp:
            names = ["test_added_later", "test_autoroute_single", "test_cli"]
            for name in names:
                (Path(tmp) / f"{name}.py").touch()
            modules = sum(self.shards(Path(tmp), 2), [])
        self.assertEqual(sorted(modules), [f"verification.{name}" for name in names])

    def test_the_two_halves_of_the_suite_take_about_as_long(self):
        seconds = [
            sum(
                run.SLOW_TEST_MODULES_S.get(
                    name.removeprefix("verification."), run.QUICK_TEST_MODULE_S
                )
                for name in part
            )
            for part in self.shards(SCRIPTS / "verification", 2)
        ]
        self.assertLess(abs(seconds[0] - seconds[1]), sum(seconds) / 10, seconds)

    def test_each_timed_module_is_one_of_the_tests(self):
        modules = {path.stem for path in (SCRIPTS / "verification").glob("test_*.py")}
        self.assertEqual(set(run.SLOW_TEST_MODULES_S) - modules, set())

    def test_a_shard_runs_only_its_modules_and_only_the_first_runs_the_pdf_tests(self):
        commands = []

        def record(command):
            """Keep the command and report success."""
            commands.append(command)
            return 0

        with (
            mock.patch.object(run, "run_test_suite", side_effect=record),
            mock.patch.object(
                run, "resolve_document_python", return_value=Path(sys.executable)
            ),
        ):
            for value in ("2/2", "1/2"):
                commands.clear()
                status = run.main(
                    ["--kicad-python", sys.executable, "test", "--shard", value]
                )
                self.assertEqual(status, 0)
                expected = run.TestShard(value).modules(SCRIPTS / "verification")
                self.assertEqual(commands[0][4:-1], expected)
                self.assertEqual(len(commands), 2 if value == "1/2" else 1)

    def test_named_modules_run_alone(self):
        with mock.patch.object(run, "run_test_suite", return_value=0) as suite:
            self.assertEqual(
                run.main(["--kicad-python", sys.executable, "test", "test_serve"]), 0
            )
        (command,) = suite.call_args.args
        self.assertEqual(command[4:-1], ["verification.test_serve"])
        self.assertEqual(suite.call_count, 1)

    def test_an_installed_program_says_that_it_has_no_tests(self):
        messages = io.StringIO()
        with (
            tempfile.TemporaryDirectory() as engine,
            mock.patch.object(run, "SCRIPTS", Path(engine)),
            mock.patch.object(run, "run_test_suite") as suite,
            contextlib.redirect_stderr(messages),
        ):
            self.assertEqual(run.main(["--kicad-python", sys.executable, "test"]), 2)
        self.assertIn("only in AutoPCB's source tree", messages.getvalue())
        suite.assert_not_called()

    def test_naming_the_pdf_tests_runs_them_with_the_document_python(self):
        with (
            mock.patch.object(run, "run_test_suite", return_value=0) as suite,
            mock.patch.object(run, "resolve_document_python", return_value="document"),
        ):
            run.main(["--kicad-python", sys.executable, "test", "test_pdf_builder"])
        self.assertEqual(suite.call_args.args[0][0], "document")

    def test_a_shard_without_pdf_tests_needs_no_document_python(self):
        with (
            mock.patch.object(run, "run_test_suite", return_value=0) as suite,
            mock.patch.object(
                run, "resolve_document_python", side_effect=ValueError("no markdown")
            ),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(
                run.main(["--kicad-python", sys.executable, "test", "--shard", "2/2"]),
                0,
            )
            self.assertEqual(suite.call_count, 1)
            self.assertEqual(
                run.main(["--kicad-python", sys.executable, "test", "--shard", "1/2"]),
                2,
            )

    def test_action_specs_are_immutable_and_staging_is_not_exposed(self):
        action = run.ACTIONS["check"]["power"]
        self.assertEqual(action.module, "verification.audit_pcb_power_terminals")
        with self.assertRaises(AttributeError):
            action.module = "other"
        self.assertNotIn("qa-stage", run.ACTIONS["pcb"])

    def test_registered_actions_resolve_to_modules(self):
        for group, actions in run.ACTIONS.items():
            for name, action in actions.items():
                with self.subTest(group=group, action=name):
                    self.assertIsNotNone(importlib.util.find_spec(action.module))

    def test_tools_that_need_a_rules_file_name_the_missing_one(self):
        for module, name in (
            ("branch_widths", "branch_widths.json"),
            ("width_repair", "branch_widths.json"),
            ("drc_cleanup", "branch_widths.json"),
            ("silkscreen", "silkscreen.json"),
        ):
            tool = importlib.import_module(f"pcb.{module}")
            with (
                self.subTest(module=module),
                tempfile.TemporaryDirectory() as project,
                contextlib.redirect_stderr(io.StringIO()) as messages,
                self.assertRaises(SystemExit) as stopped,
            ):
                tool.main(["--project", project])
            self.assertEqual(stopped.exception.code, 2)
            self.assertIn(str(Path("config") / name), messages.getvalue())

    def test_invalid_action_spec_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Unsupported action runtime"):
            run.ActionSpec("example", "bad", "none")
        with self.assertRaisesRegex(ValueError, "Unsupported action mode"):
            run.ActionSpec("example", "python", "bad")

    def test_check_net_action_is_read_only(self):
        command = run.command_for(self.args("check", "nets"), [])
        self.assertIn("--dry-run", command)
        self.assertNotIn("--apply", command)
        with self.assertRaisesRegex(ValueError, "read-only"):
            run.command_for(self.args("check", "nets"), ["--apply"])

    def test_an_installed_launcher_runs_modules_from_its_engine_with_kicad_python(self):
        script = (
            "import sys; sys.path.insert(0, sys.argv[1]); sys._MEIPASS = 'bundle'; "
            "from core import launcher; print(launcher.SCRIPTS.as_posix())"
        )
        found = subprocess.check_output(
            [sys.executable, "-B", "-c", script, str(SCRIPTS)], text=True
        )
        self.assertEqual(found.strip(), "bundle/engine")
        args = self.args("check", "code")
        with mock.patch.object(sys, "frozen", True, create=True):
            command = run.command_for(args, [])
        self.assertEqual(command[0], str(args.kicad_python))

    def test_code_health_action_uses_the_project_without_opening_a_design(self):
        command = run.command_for(self.args("check", "code"), [])
        self.assertIn("verification.audit_code_health", command)
        self.assertIn("--project", command)
        self.assertNotIn("--apply", command)

    def test_schematic_actions_default_to_check(self):
        for group in ("schematic", "sch"):
            command = run.command_for(self.args(group, "format"), [])
            self.assertEqual(command[3], "sch.normalize_indentation")
            self.assertTrue(command[4].endswith(".kicad_sch"))
            self.assertIn("--check", command)
            self.assertNotIn("--apply", command)
            command = run.command_for(self.args(group, "format"), ["--apply"])
            self.assertIn("--apply", command)
            self.assertNotIn("--check", command)

    def test_symbol_sync_receives_no_mode_because_it_checks_by_default(self):
        arguments = ["Parts.kicad_sym", "--embedded-name", "L:R", "--library-name", "R"]
        command = run.command_for(self.args("schematic", "sync-one"), arguments)
        self.assertEqual(command[3], "sch.sync_single_symbol")
        self.assertEqual(command[5:], arguments)

    def test_project_after_action_resolves_from_caller_for_router_and_review(self):
        with tempfile.TemporaryDirectory(prefix="autopcb-cwd-") as tmp:
            caller = Path(tmp).resolve()
            with mock.patch.object(Path, "cwd", return_value=caller):
                for group, action in (("pcb", "zone-stitch"), ("review", "render")):
                    for option in (["--project", "."], ["--project=."]):
                        with self.subTest(group=group, option=option):
                            command = run.command_for(self.args(group, action), option)
                            self.assertEqual(command.count("--project"), 1)
                            self.assertEqual(
                                command[command.index("--project") + 1], str(caller)
                            )

    def test_route_configs_resolve_from_the_callers_current_directory(self):
        with tempfile.TemporaryDirectory(prefix="autopcb-cwd-") as tmp:
            caller = Path(tmp)
            config = caller / "config" / "route.json"
            with mock.patch.object(Path, "cwd", return_value=caller):
                for action in ("plan-route", "plan-batch", "plan-nets", "optimize"):
                    with self.subTest(action=action, style="separate"):
                        command = run.command_for(
                            self.args("pcb", action),
                            ["--config", "config/route.json", "--validate"],
                        )
                        self.assertEqual(
                            command[command.index("--config") + 1], str(config)
                        )
                    with self.subTest(action=action, style="equals"):
                        command = run.command_for(
                            self.args("pcb", action), ["--config=config/route.json"]
                        )
                        self.assertIn(f"--config={config}", command)

    def test_absolute_or_incomplete_route_config_arguments_are_preserved(self):
        with tempfile.TemporaryDirectory(prefix="autopcb-config-") as tmp:
            config = str(Path(tmp) / "route.json")
            for forwarded in (
                ["--config", config],
                [f"--config={config}"],
                ["--config"],
                ["--config="],
            ):
                with self.subTest(forwarded=forwarded):
                    command = run.command_for(self.args("pcb", "plan-route"), forwarded)
                    self.assertEqual(command[-len(forwarded) :], forwarded)

    def test_help_and_invalid_action_do_not_execute_modules(self):
        help_result = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS / "run.py"), "--help"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(help_result.returncode, 0)
        self.assertIn("review", help_result.stdout)
        result = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS / "run.py"), "remove-old-versions"],
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(result.returncode, 0)

    def test_test_output_keeps_failures_and_summarizes_only_duplicate_handlers(self):
        output = io.StringIO()
        run.RegressionRun.relay(
            [
                "Adding duplicate image handler for 'PNG file'\n",
                "other warning\n",
                "Adding duplicate image handler for 'JPEG file'\n",
                "FAIL: a test failed\n",
            ],
            output,
        )
        result = output.getvalue()
        self.assertIn("Adding duplicate image handler for 'PNG file'", result)
        self.assertNotIn("JPEG file", result)
        self.assertIn("other warning", result)
        self.assertIn("FAIL: a test failed", result)
        self.assertIn("1 further duplicate image-handler messages", result)

    def test_test_command_defaults_to_quiet_and_accepts_verbose(self):
        with mock.patch.object(run, "run_test_suite", return_value=17) as suite:
            self.assertEqual(run.main(["--kicad-python", sys.executable, "test"]), 17)
            self.assertIn("-q", suite.call_args.args[0])
            self.assertEqual(
                run.main(["--kicad-python", sys.executable, "test", "-v"]), 17
            )
            self.assertIn("-v", suite.call_args.args[0])

    def test_test_command_can_show_all_warnings(self):
        process = mock.Mock(returncode=19)
        with mock.patch.object(run, "run_test_suite") as summarized:
            with mock.patch.object(
                run, "resolve_document_python", return_value=Path(sys.executable)
            ):
                with mock.patch.object(
                    run.subprocess, "run", return_value=process
                ) as raw:
                    result = run.main(
                        ["--kicad-python", sys.executable, "test", "--all-warnings"]
                    )
        self.assertEqual(result, 19)
        summarized.assert_not_called()
        self.assertIn("-q", raw.call_args.args[0])

    def test_test_command_also_runs_pdf_tests_with_document_python(self):
        with mock.patch.object(run, "run_test_suite", side_effect=[0, 17]) as suite:
            self.assertEqual(run.main(["--kicad-python", sys.executable, "test"]), 17)
        self.assertEqual(suite.call_count, 2)
        self.assertIn(
            "verification.test_pdf_builder", " ".join(suite.call_args_list[1].args[0])
        )

    def test_missing_pdf_test_runtime_fails_before_kicad_tests(self):
        with mock.patch.object(run, "run_test_suite", return_value=0) as suite:
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(
                    run.main(
                        [
                            "--kicad-python",
                            sys.executable,
                            "test",
                            "--document-python",
                            "no-python.exe",
                        ]
                    ),
                    2,
                )
        self.assertEqual(suite.call_count, 0)

    def test_document_python_falls_back_to_a_usable_path_interpreter(self):
        with tempfile.TemporaryDirectory() as directory:
            current = Path(directory) / "kicad-python.exe"
            fallback = Path(directory) / "python.exe"
            current.touch()
            fallback.touch()
            with mock.patch.object(run.sys, "executable", str(current)):
                with mock.patch("shutil.which", return_value=str(fallback)):
                    with mock.patch.object(
                        run.DocumentPython,
                        "has_dependency",
                        side_effect=lambda candidate: (
                            candidate.resolve() == fallback.resolve()
                        ),
                    ):
                        self.assertEqual(
                            run.resolve_document_python(None), fallback.resolve()
                        )

    def test_explicit_document_python_does_not_silently_fall_back(self):
        with tempfile.TemporaryDirectory() as directory:
            requested = Path(directory) / "python.exe"
            requested.touch()
            with mock.patch.object(
                run.DocumentPython, "has_dependency", return_value=False
            ):
                with self.assertRaisesRegex(ValueError, "markdown-it-py"):
                    run.resolve_document_python(requested)

    def test_pdf_test_command_reports_a_missing_markdown_dependency(self):
        with mock.patch.object(run, "run_test_suite", side_effect=[0, 0]) as suite:
            self.assertEqual(run.main(["--kicad-python", sys.executable, "test"]), 0)
        document_command = suite.call_args_list[1].args[0]
        result = subprocess.run(
            [document_command[0], "-I", "-S", *document_command[1:]],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("markdown-it-py", result.stderr)

    def test_missing_test_runtime_fails_cleanly(self):
        with mock.patch.object(run, "run_test_suite") as suite:
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(
                    run.main(["--kicad-python", "no-such-python.exe", "test"]), 2
                )
            suite.assert_not_called()

    def test_status_lists_the_saved_files_without_writing(self):
        with tempfile.TemporaryDirectory(prefix="autopcb-status-test-") as tmp:
            project = Path(tmp)
            for suffix in (".kicad_sch", ".kicad_pcb", ".kicad_pro", ".kicad_dru"):
                (project / ("board" + suffix)).write_text("test")
            before = {path: path.read_bytes() for path in project.iterdir()}
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(run.show_status(project, json_mode=True), 0)
            self.assertEqual(
                json.loads(out.getvalue())["source_sha256"],
                {path.name: file_sha256(path) for path in before},
            )
            self.assertEqual(
                {path: path.read_bytes() for path in project.iterdir()}, before
            )
            (project / "board.kicad_sch").unlink()
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(run.show_status(project), 2)


if __name__ == "__main__":
    unittest.main()
