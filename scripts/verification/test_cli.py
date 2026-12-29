"""test_cli.py: check the autopcb command line, its reports and its version.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import argparse
import contextlib
import io
import json
import plistlib
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from autopcb import cli
from autopcb.about import About
from autopcb.native import Native
from autopcb.qualification import ReferenceDesign
from autopcb.version import VERSION

ROOT = Path(__file__).resolve().parents[2]


class CommandLineTests(unittest.TestCase):
    """Tests for the options, one-line failures and doctor report of ``autopcb``."""

    def setUp(self):
        """Work in an empty temporary workspace."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def run_command(self, *arguments):
        """Run ``autopcb`` in the workspace; returns its exit status and report."""
        with (
            mock.patch("signal.signal"),
            contextlib.redirect_stdout(io.StringIO()) as printed,
        ):
            status = cli.main(["--workspace", str(self.folder), *arguments])
        return status, json.loads(printed.getvalue())

    def assert_blocked(self, message, *arguments):
        """Assert that a command exits with 2 and one report that names the cause."""
        status, report = self.run_command(*arguments)
        self.assertEqual((status, report["status"]), (2, "blocked"), report)
        self.assertRegex(report["error"], message)

    def test_every_option_has_help(self):
        def undocumented(command):
            """Names of the arguments without help in a parser and its subcommands."""
            for action in command._actions:
                if isinstance(action, argparse._SubParsersAction):
                    for child in action.choices.values():
                        yield from undocumented(child)
                elif not action.help:
                    yield f"{command.prog} {action.option_strings or action.dest}"

        self.assertEqual(list(undocumented(cli.parser())), [])

    def test_a_reader_that_closes_early_is_not_an_error(self):
        code = (
            "from autopcb.cli import main; "
            "raise SystemExit(main._print({'status': 'inspected', 'text': 'x' * 10**6}))"
        )
        with subprocess.Popen(
            [sys.executable, "-B", "-c", code],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=ROOT / "scripts",
        ) as process:
            process.stdout.read(1)
            process.stdout.close()
            self.assertEqual(process.stderr.read(), b"")
        self.assertEqual(process.returncode, 0)

    def test_a_stopped_route_names_the_run_that_can_be_resumed(self):
        # A study routes a private copy, which is gone when the study ends.
        for action, named in (("route", "a" * 32), ("placement-study", None)):
            for error, status in (
                (KeyboardInterrupt(), "cancelled"),
                (RuntimeError("out of memory"), "blocked"),
            ):
                error.resume_run_id = "a" * 32
                with (
                    self.subTest(action=action, status=status),
                    mock.patch.object(cli, "run_action", side_effect=error),
                    contextlib.redirect_stdout(io.StringIO()) as printed,
                ):
                    cli.main([action])
                report = json.loads(printed.getvalue())
                self.assertEqual(
                    (report["status"], report.get("resume_run_id")), (status, named)
                )

    def test_the_version_is_printed_with_the_copyright_and_the_license(self):
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            with self.assertRaises(SystemExit) as stopped:
                cli.parser().parse_args(["--version"])
        self.assertEqual(stopped.exception.code, 0)
        lines = printed.getvalue().splitlines()
        self.assertEqual(lines[0], f"AutoPCB {VERSION}")
        self.assertEqual(
            [line.partition(" ")[0] for line in lines[1:]],
            ["Copyright", "License", "This", "There"],
        )

    def test_the_program_the_package_and_the_apps_have_one_version(self):
        project = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        package = re.search(r'^version = "(.+)"', project, re.MULTILINE).group(1)
        plist = plistlib.loads((ROOT / "apps/ios/Resources/Info.plist").read_bytes())
        self.assertEqual(
            (VERSION, plist["CFBundleShortVersionString"]), (package, package)
        )
        for text in ("android/app/licenses.txt", "ios/Resources/about.txt"):
            lines = (ROOT / "apps" / text).read_text(encoding="utf-8").splitlines()
            self.assertIn(About.SOURCE, lines, text)

    def test_a_proposal_that_is_not_an_object_is_reported(self):
        proposal = self.folder / "proposal.json"
        proposal.write_text("[]", encoding="utf-8")
        self.assert_blocked("no JSON object", "lookup-sources", str(proposal))
        with mock.patch.object(Native, "discover"):
            self.assert_blocked(
                "no JSON object", "create", str(proposal), "--approve", "id"
            )

    def test_a_missing_workspace_or_file_is_reported(self):
        self.assert_blocked("missing.json", "lookup-sources", "missing.json")
        self.folder = self.folder / "none"
        self.assert_blocked("existing AutoPCB workspace", "serve")
        self.assert_blocked("existing AutoPCB workspace", "discover")

    def test_the_desktop_without_pyside_is_reported(self):
        with mock.patch.dict(sys.modules, {"autopcb.desktop": None}):
            self.assert_blocked(r"autopcb\[desktop\]", "desktop")

    def test_a_port_outside_the_range_is_refused(self):
        for port in ("-1", "65536", "http"):
            with (
                self.subTest(port=port),
                contextlib.redirect_stderr(io.StringIO()) as printed,
                self.assertRaises(SystemExit),
            ):
                cli.parser().parse_args(["serve", "--port", port])
            self.assertIn("from 0 to 65535", printed.getvalue())

    def test_doctor_reports_the_toolchain_and_the_pairing_code(self):
        native = mock.Mock()
        native.status.return_value = {"kicad_version": "10.0.9"}
        output = self.folder / "doctor.json"
        for found in (object(), None):
            with (
                self.subTest(segno=found is not None),
                mock.patch.object(Native, "discover", return_value=native),
                mock.patch.object(cli.importlib.util, "find_spec", return_value=found),
            ):
                output.unlink(missing_ok=True)
                status, report = self.run_command("doctor", "--output", str(output))
            self.assertEqual((status, report["kicad_version"]), (0, "10.0.9"))
            self.assertEqual(report["pairing_qr"], found is not None)
            self.assertEqual(json.loads(output.read_text(encoding="utf-8")), report)

    def test_qualify_exits_with_0_when_both_boards_pass(self):
        native = mock.Mock()
        native.status.return_value = {}
        for outcome, expected in (
            ("passed", (0, "reference_checks_passed")),
            ("incomplete", (2, "qualification_incomplete")),
        ):

            def finish(native, workspace, case, *budget):
                """Give the reference project its outcome without running it."""
                case["status"] = outcome

            with (
                self.subTest(outcome=outcome),
                mock.patch.object(Native, "discover", return_value=native),
                mock.patch.object(ReferenceDesign, "run", side_effect=finish),
            ):
                status, report = self.run_command(
                    "qualify", "--output", str(self.folder / outcome)
                )
                self.assertEqual((status, report["status"]), expected)


if __name__ == "__main__":
    unittest.main()
