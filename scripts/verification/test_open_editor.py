"""test_open_editor.py: check when a board that is open in KiCad may be saved and reloaded.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from core.kicad_editor import EditorBusy, open_boards
from core.paths import CACHE_ENV
from core.toolchain import kicad_cli
from pcb import open_editor
from pcb.net_routing.runner import run_project
from pcb.net_routing.working_save import save_working
from pcb.open_editor import OpenEditor, UnsavedEdits, board_content
from verification.test_autoroute_single import SingleNetSearchTests

BOARD = """(kicad_pcb (version 20260206) (generator "pcbnew") (property "REV" "2")
 (footprint "R" (version 1) (uuid "r") (at 1 2) (property "Reference" "R3" (uuid "f")))
 (segment (start 1 1) (end 2 2) (net "A") (uuid "s"))
 (zone (net "GND") (uuid "z") (filled_polygon (pts (xy 0 0)))))"""


class PretendBoard:
    """A board in an editor whose text and answers a test decides."""

    def __init__(self, file: Path) -> None:
        """Hold the text of a file."""
        self.file, self.busy = file, 0
        self.reload()

    def verify_idle(self) -> None:
        """Raise EditorBusy for as many calls as ``busy`` says."""
        if self.busy:
            self.busy -= 1
            raise EditorBusy("KiCad is busy")

    def text(self) -> str:
        """The text in the editor."""
        return self.held

    def reload(self) -> None:
        """Take the text of the file."""
        self.held = self.file.read_text(encoding="utf-8")


class OpenEditorTests(unittest.TestCase):
    """Checks the guards around a save with a stand-in for KiCad's window."""

    def setUp(self):
        """Open a small board in a stand-in and compare files without KiCad."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / "a.kicad_pcb"
        self.file.write_text(BOARD, encoding="utf-8")
        self.board = PretendBoard(self.file)
        self.editor = OpenEditor(self.board, wait_s=0.1)
        pause = patch.object(OpenEditor, "PAUSE_S", 0.01)
        pause.start()
        self.addCleanup(pause.stop)
        native = patch.object(
            open_editor,
            "run_native",
            lambda _, path: board_content(path.read_text(encoding="utf-8")),
        )
        native.start()
        self.addCleanup(native.stop)

    def test_new_ids_fills_and_order_are_no_edit(self):
        self.board.held = """(kicad_pcb (version 20260206) (generator "autopcb")
         (zone (net "GND") (uuid "z") (filled_polygon (pts (xy 5 5))))
         (segment (start 1 1) (end 2 2) (net "A") (uuid "s"))
         (footprint "R" (uuid "r") (at 1 2) (property "Reference" "R3" (uuid "g"))))"""
        self.editor.verify_saved(self.file)

    def test_an_edit_that_is_not_saved_is_named(self):
        for old, new, name in (
            ("(at 1 2)", "(at 1 3)", "footprint R3"),
            ("(end 2 2)", "(end 2 3)", "segment"),
        ):
            with self.subTest(name=name):
                self.board.held = BOARD.replace(old, new)
                with self.assertRaisesRegex(RuntimeError, rf"\({name}\)"):
                    self.editor.verify_saved(self.file)

    def test_the_new_file_is_shown(self):
        self.editor.verify_saved(self.file)
        self.file.write_text(BOARD.replace("(end 2 2)", "(end 3 3)"), encoding="utf-8")
        self.assertTrue(self.editor.show(self.file))
        self.assertIn("(end 3 3)", self.board.held)

    def test_an_edit_during_the_check_stops_the_save_and_the_reload(self):
        self.editor.verify_saved(self.file)
        self.board.held = edited = BOARD.replace("(at 1 2)", "(at 1 3)")
        with self.assertRaisesRegex(RuntimeError, "was changed in KiCad"):
            self.editor.verify_unchanged()
        self.assertFalse(self.editor.show(self.file))
        self.assertEqual(self.board.held, edited)

    def test_a_short_operation_is_waited_for_and_a_long_one_is_not(self):
        self.board.busy = 3
        self.editor.verify_saved(self.file)
        self.board.busy = 10_000
        with self.assertRaisesRegex(RuntimeError, "Finish it there"):
            self.editor.verify_unchanged()

    def test_a_window_that_does_not_answer_is_not_counted_as_shown(self):
        self.editor.verify_saved(self.file)
        with patch.object(self.board, "reload", side_effect=TimeoutError("timed out")):
            self.assertFalse(self.editor.show(self.file))

    def test_routing_does_not_start_on_a_board_with_edits_that_are_not_saved(self):
        with patch.object(open_editor, "open_boards", return_value=[self.board]):
            OpenEditor.refuse_unsaved(self.file, self.file)
            self.board.held = BOARD.replace("(at 1 2)", "(at 1 3)")
            with self.assertRaisesRegex(UnsavedEdits, r"\(footprint R3\)"):
                OpenEditor.refuse_unsaved(self.file, self.file)
            self.board.busy = 1
            OpenEditor.refuse_unsaved(self.file, self.file)

    def test_two_windows_with_the_board_are_refused(self):
        with patch.object(open_editor, "open_boards", return_value=[1, 2]):
            with self.assertRaisesRegex(RuntimeError, "two KiCad windows"):
                OpenEditor.holding(self.file)
        with patch.object(open_editor, "open_boards", return_value=[]):
            self.assertIsNone(OpenEditor.holding(self.file))


class LiveKiCad:
    """KiCad's real PCB editor with a board, its API on and settings of its own."""

    START_S = 120

    def __init__(self, folder: Path, board: Path) -> None:
        """Start the editor and wait until it reports the board as open."""
        settings = folder / "settings" / "10.0"
        settings.mkdir(parents=True)
        asked = ("data_collection_prompt", "update_check_prompt", "zone_fill_warning")
        (settings / "kicad_common.json").write_text(
            json.dumps(
                {
                    "api": {"enable_server": True},
                    "do_not_show_again": dict.fromkeys(asked, True),
                }
            ),
            encoding="utf-8",
        )
        for table in ("fp_lib_table", "sym_lib_table", "design_block_lib_table"):
            path = settings / table.replace("_", "-")
            path.write_text(f"({table}\n  (version 7)\n)\n", encoding="utf-8")
        self.process = subprocess.Popen(
            [str(self.program()), str(board)],
            env={
                **os.environ,
                "KICAD_CONFIG_HOME": str(settings.parent),
                "KICAD_DOCUMENTS_HOME": str(folder / "documents"),
            },
        )
        end = time.monotonic() + self.START_S
        while not self.boards(board):
            if self.process.poll() is not None or time.monotonic() > end:
                self.close()
                raise RuntimeError("KiCad's PCB editor did not open the board")
            time.sleep(1)

    @staticmethod
    def boards(board: Path) -> list:
        """The windows that have the board open once KiCad takes requests."""
        found = open_boards(board)
        try:
            for item in found:
                item.verify_idle()
        except EditorBusy:
            return []
        return found

    @staticmethod
    def program() -> Path:
        """The PCB editor beside the installed ``kicad-cli``."""
        cli = Path(kicad_cli.locate())
        if sys.platform == "darwin":
            contents = cli.resolve().parents[1]
            return contents / "Applications" / "pcbnew.app/Contents/MacOS/pcbnew"
        return cli.with_name("pcbnew" + cli.suffix)

    def close(self) -> None:
        """End the editor."""
        self.process.kill()
        self.process.wait()


class LiveApplyTests(unittest.TestCase):
    """Applies a real preview while KiCad's real editor has the board open."""

    @unittest.skipIf(
        sys.platform.startswith("linux") and not os.environ.get("DISPLAY"),
        "KiCad's editor needs a display",
    )
    def test_the_open_window_shows_an_applied_preview(self):
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary).resolve() / "project"
            project.mkdir()
            source = SingleNetSearchTests().project(project)
            before = source.read_bytes()
            run_id = run_project(project, max_rounds=1, workers=2)["run_id"]
            with patch.dict(os.environ, {CACHE_ENV: tempfile.gettempdir()}):
                kicad = LiveKiCad(Path(temporary), source)
                self.addCleanup(kicad.close)
                source.write_bytes(before.replace(b"SIGNAL", b"SIGNALS"))
                with self.assertRaisesRegex(UnsavedEdits, "not saved"):
                    run_project(project, max_rounds=1, workers=2)
                source.write_bytes(before)
                saved = save_working(
                    project, run_id, apply=True, progress=lambda _: None
                )
                self.assertTrue(saved["shown_in_kicad"])
                (window,) = open_boards(source)
                self.assertIn('(net "OTHER")', window.text())
                self.assertEqual(
                    window.text().count("(segment"),
                    source.read_text(encoding="utf-8").count("(segment"),
                )
                kicad.close()
