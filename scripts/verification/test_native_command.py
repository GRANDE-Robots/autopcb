"""test_native_command.py: check that native crashes and stale or missing reports never
pass validation.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core.native_command import NativeCommandError, NativeResourceError, run_checked


class NativeCommandTests(unittest.TestCase):
    """Checks how checked native commands report failures and outputs."""

    def test_silent_failure_retains_exit_status(self):
        with mock.patch(
            "core.native_command.subprocess.run",
            return_value=subprocess.CompletedProcess(["tool"], 7, "", ""),
        ):
            with self.assertRaisesRegex(NativeCommandError, "exit 7.*no diagnostic"):
                run_checked(["tool"], operation="Native check")

    def test_both_output_streams_are_retained(self):
        with mock.patch(
            "core.native_command.subprocess.run",
            return_value=subprocess.CompletedProcess(["tool"], 1, "why", "what"),
        ):
            with self.assertRaises(NativeCommandError) as caught:
                run_checked(["tool"], operation="Native check")
        self.assertIn("what\nwhy", str(caught.exception))

    def test_a_refused_operation_gives_its_reason_without_a_traceback(self):
        from autopcb.native_worker import NativeWorker

        with tempfile.TemporaryDirectory() as folder:
            record = Path(folder) / "record.json"
            for operation, told in (("apply", True), ("generate", False)):
                worker = NativeWorker([operation, "board.kicad_pro", str(record)])
                record.write_text("{}", encoding="utf-8")
                with (
                    self.subTest(operation=operation),
                    mock.patch.object(
                        worker, "_result", side_effect=RuntimeError("locked")
                    ),
                    contextlib.redirect_stderr(io.StringIO()) as printed,
                ):
                    self.assertEqual(worker.run(), 1)
                    self.assertEqual(printed.getvalue(), "locked\n")
                    self.assertEqual(
                        json.loads(record.read_text(encoding="utf-8")),
                        {"error": "locked"} if told else {},
                    )

    def test_a_refusal_reaches_the_caller_without_the_words_of_a_crash(self):
        from autopcb.native import Native

        native = Native(Path("kicad-cli"), Path("python"), "10.0.9")
        with tempfile.TemporaryDirectory() as folder:
            record = Path(folder) / "record.json"
            for written, expected in (
                ('{"error": "locked"}', "^locked$"),
                (None, "KiCad native apply failed.*crash"),
                ("[1]", "KiCad native apply failed.*crash"),
            ):

                def run(*_args, **_options):
                    """Leave a record, or none, and fail."""
                    if written:
                        record.write_text(written, encoding="utf-8")
                    return subprocess.CompletedProcess(["python"], 1, "", "crash")

                record.unlink(missing_ok=True)
                with (
                    self.subTest(written=written),
                    mock.patch("core.native_command.subprocess.run", run),
                    self.assertRaisesRegex(RuntimeError, expected),
                ):
                    native.worker("apply", "board", record, output=record)

    def test_native_commit_exhaustion_is_distinct_from_a_design_failure(self):
        with mock.patch(
            "core.native_command.subprocess.run",
            return_value=subprocess.CompletedProcess(
                ["tool"], 3221226505, "", "error 1455: paging file is too small"
            ),
        ):
            with self.assertRaises(NativeResourceError) as caught:
                run_checked(["tool"], operation="KiCad DRC")
        self.assertIsInstance(caught.exception, MemoryError)

    def test_timeout_keeps_partial_diagnostics(self):
        error = subprocess.TimeoutExpired(
            ["tool"], 3, output=b"loading", stderr=b"slow"
        )
        with mock.patch("core.native_command.subprocess.run", side_effect=error):
            with self.assertRaisesRegex(
                NativeCommandError, "timed out after 3"
            ) as caught:
                run_checked(["tool"], operation="Native check", timeout=3)
        self.assertIn("slow\nloading", str(caught.exception))

    def test_success_requires_a_new_report_and_cannot_reuse_a_stale_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "check.json"
            success = subprocess.CompletedProcess(["tool"], 0, "", "")
            with mock.patch("core.native_command.subprocess.run", return_value=success):
                with self.assertRaisesRegex(NativeCommandError, "did not produce"):
                    run_checked(["tool"], operation="Native check", output=output)
            output.write_text("old")
            with mock.patch("core.native_command.subprocess.run") as process:
                with self.assertRaisesRegex(NativeCommandError, "existing output"):
                    run_checked(["tool"], operation="Native check", output=output)
                process.assert_not_called()
            output.unlink()

            def produce(*args, **kwargs):
                """Stand in for the process: write the report it must produce.

                The call fails the test unless stdin is closed.
                """
                output.write_text("new")
                self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
                return success

            with mock.patch("core.native_command.subprocess.run", side_effect=produce):
                self.assertEqual(
                    run_checked(["tool"], operation="Native check", output=output),
                    success,
                )

    @unittest.skipUnless(sys.platform == "linux", "the locales of Linux")
    def test_a_locale_that_is_not_installed_is_replaced(self):
        show = [sys.executable, "-c", "import os; print(os.environ.get('LC_ALL'))"]
        for language, used in (("xx_XX.UTF-8", "C.UTF-8"), ("C.UTF-8", "None")):
            environment = {**os.environ, "LANG": language}
            for name in ("LC_ALL", "LC_CTYPE"):
                environment.pop(name, None)
            with (
                self.subTest(language),
                mock.patch.dict(os.environ, environment, clear=True),
            ):
                done = run_checked(show, operation="Native check")
                self.assertEqual(done.stdout.strip(), used)

    def test_missing_executable_is_actionable(self):
        with mock.patch(
            "core.native_command.subprocess.run", side_effect=FileNotFoundError("tool")
        ):
            with self.assertRaisesRegex(NativeCommandError, "could not start"):
                run_checked(["tool"], operation="Native check")

    def test_process_creation_memory_failure_keeps_its_category(self):
        with mock.patch(
            "core.native_command.subprocess.run",
            side_effect=OSError(12, "memory exhausted"),
        ):
            with self.assertRaises(NativeResourceError):
                run_checked(["tool"], operation="Native check")
