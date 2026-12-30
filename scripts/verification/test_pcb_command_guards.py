"""test_pcb_command_guards.py: check that PCB editing commands require explicit,
source-bound in-place writes, and say in one message why they stop.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import argparse
import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pcbnew

from core.console import RefusalMessage
from core.paths import required_policy
from pcb import (
    drag_routed_footprints,
    reconcile_named_nets,
    replace_connector_footprint,
)


class RefusalMessageTests(unittest.TestCase):
    """Checks how a command that refuses its work ends."""

    @staticmethod
    def ending(error: Exception) -> tuple[int, str]:
        """The status and the error output of a command that raises an error."""
        command = RefusalMessage("Width repair", mock.Mock(side_effect=error))
        with contextlib.redirect_stderr(io.StringIO()) as printed:
            return command(["--apply"]), printed.getvalue()

    def test_a_refusal_is_one_message_and_a_failure_status(self):
        for error in (RuntimeError("why"), ValueError("why"), OSError("why")):
            with self.subTest(error=error):
                self.assertEqual(self.ending(error), (1, "Width repair stopped: why\n"))

    def test_a_fault_of_the_program_keeps_its_traceback(self):
        with self.assertRaises(KeyError):
            self.ending(KeyError("name"))


class RequiredPolicyTests(unittest.TestCase):
    """Checks what a command says about the rules file that it needs."""

    def test_a_rules_file_that_is_missing_or_not_json_is_named(self):
        with tempfile.TemporaryDirectory(prefix="autopcb-rules-") as folder:
            path = Path(folder).resolve() / "config" / "branch_widths.json"
            path.parent.mkdir()
            for text, reason in ((None, "has no"), ('{"schema": 1,}', "not a JSON")):
                if text:
                    path.write_text(text, encoding="utf-8")
                with self.subTest(text=text), self.assertRaises(SystemExit) as stopped:
                    with contextlib.redirect_stderr(io.StringIO()) as printed:
                        required_policy(
                            argparse.ArgumentParser(), Path(folder), path.name
                        )
                self.assertEqual(stopped.exception.code, 2)
                self.assertIn(reason, printed.getvalue())
                self.assertIn(str(path), printed.getvalue())
            path.write_text('{"schema": 1}', encoding="utf-8")
            self.assertEqual(
                required_policy(argparse.ArgumentParser(), Path(folder), path.name),
                path,
            )


class PcbCommandGuardTests(unittest.TestCase):
    """Checks the write guards of the PCB editing commands."""

    def test_reconcile_requires_board_hash_before_loading(self):
        with tempfile.TemporaryDirectory(prefix="autopcb-pcb-args-") as directory:
            root = Path(directory)
            board, schematic = root / "board.kicad_pcb", root / "board.kicad_sch"
            board.write_bytes(b"original")
            schematic.write_bytes(b"schematic")
            args = [
                "reconcile",
                "--board",
                str(board),
                "--schematic",
                str(schematic),
                "--apply",
            ]
            with (
                mock.patch.object(sys, "argv", args),
                mock.patch.object(pcbnew, "LoadBoard") as load,
                contextlib.redirect_stderr(io.StringIO()),
            ):
                with self.assertRaises(SystemExit):
                    reconcile_named_nets.main()
            load.assert_not_called()
            self.assertEqual(board.read_bytes(), b"original")

    def test_drag_in_place_requires_board_hash_before_loading(self):
        with tempfile.TemporaryDirectory(prefix="autopcb-pcb-args-") as directory:
            board = Path(directory) / "board.kicad_pcb"
            board.write_bytes(b"original")
            args = [
                "drag",
                str(board),
                "--move",
                "J1=1,2",
                "--apply",
                "--output",
                str(board),
                "--allow-in-place",
            ]
            with (
                mock.patch.object(sys, "argv", args),
                mock.patch.object(pcbnew, "LoadBoard") as load,
                contextlib.redirect_stderr(io.StringIO()),
            ):
                with self.assertRaises(SystemExit):
                    drag_routed_footprints.main()
            load.assert_not_called()
            self.assertEqual(board.read_bytes(), b"original")

    def test_connector_in_place_requires_board_hash_before_loading(self):
        with tempfile.TemporaryDirectory(prefix="autopcb-pcb-args-") as directory:
            root = Path(directory)
            board = root / "board.kicad_pcb"
            board.write_bytes(b"original")
            args = [
                "connector",
                str(board),
                "--reference",
                "J1",
                "--footprint-library",
                str(root),
                "--footprint-name",
                "candidate",
                "--pad-map",
                "1=1",
                "--apply",
                "--output",
                str(board),
                "--allow-in-place",
            ]
            with (
                mock.patch.object(sys, "argv", args),
                mock.patch.object(pcbnew, "LoadBoard") as load,
                contextlib.redirect_stderr(io.StringIO()),
            ):
                with self.assertRaises(SystemExit):
                    replace_connector_footprint.main()
            load.assert_not_called()
            self.assertEqual(board.read_bytes(), b"original")

    def test_existing_output_is_not_overwritten(self):
        with tempfile.TemporaryDirectory(prefix="autopcb-pcb-args-") as directory:
            root = Path(directory)
            board, output = root / "board.kicad_pcb", root / "existing.kicad_pcb"
            board.write_bytes(b"original")
            output.write_bytes(b"unrelated")
            cases = [
                (drag_routed_footprints, ["drag", str(board), "--move", "J1=1,2"]),
                (
                    replace_connector_footprint,
                    [
                        "connector",
                        str(board),
                        "--reference",
                        "J1",
                        "--footprint-library",
                        str(root),
                        "--footprint-name",
                        "candidate",
                        "--pad-map",
                        "1=1",
                    ],
                ),
            ]
            for module, args in cases:
                with (
                    self.subTest(command=args[0]),
                    mock.patch.object(
                        sys, "argv", [*args, "--apply", "--output", str(output)]
                    ),
                    mock.patch.object(pcbnew, "LoadBoard") as load,
                    contextlib.redirect_stderr(io.StringIO()),
                ):
                    with self.assertRaises(SystemExit):
                        module.main()
                    load.assert_not_called()
                self.assertEqual(output.read_bytes(), b"unrelated")
                self.assertEqual(board.read_bytes(), b"original")


if __name__ == "__main__":
    unittest.main()
