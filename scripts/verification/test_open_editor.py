"""test_open_editor.py: check when a board that is open in KiCad may be saved and reloaded.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import contextlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from core.kicad_editor import EditorBusy, EditorError, KiCadApi, open_boards
from core.kicad_ipc import IpcLink
from core.paths import CACHE_ENV
from core.toolchain import kicad_cli
from pcb import open_editor
from pcb.net_routing import working_save
from pcb.net_routing.runner import run_project
from pcb.net_routing.undo_apply import undo_apply
from pcb.net_routing.working_save import WorkingSave, save_working
from pcb.open_editor import OpenEditor, UnsavedEdits, board_content
from verification.test_autoroute_single import SingleNetSearchTests

BOARD = """(kicad_pcb (version 20260206) (generator "pcbnew") (property "REV" "2")
 (footprint "R" (version 1) (uuid "r") (at 1 2) (property "Reference" "R3" (uuid "f")))
 (segment (start 1 1) (end 2 2) (net "A") (uuid "s"))
 (gr_circle (center 1 1) (end 2 1) (fill no) (uuid "c"))
 (zone (net "GND") (uuid "z") (fill (thermal_gap 0.5) (island_removal_mode 0))))"""


class PretendBoard:
    """A board in an editor whose text and answers a test decides."""

    def __init__(self, file: Path) -> None:
        """Hold the text of a file."""
        self.path, self.busy = file, 0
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
        self.held = self.path.read_text(encoding="utf-8")


class PretendTime:
    """A clock that moves only when somebody sleeps."""

    def __init__(self) -> None:
        """Start at zero."""
        self.now_s = 0.0

    def monotonic(self) -> float:
        """The seconds slept so far."""
        return self.now_s

    def sleep(self, seconds: float) -> None:
        """Let the seconds pass at once."""
        self.now_s += seconds


class OpenEditorTests(unittest.TestCase):
    """Checks the guards around a save with a stand-in for KiCad's window."""

    def setUp(self):
        """Open a small board in a stand-in and compare files without KiCad."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / "a.kicad_pcb"
        self.file.write_text(BOARD, encoding="utf-8")
        self.board = PretendBoard(self.file)
        self.editor = OpenEditor(self.board)
        clock = patch.object(open_editor, "time", PretendTime())
        clock.start()
        self.addCleanup(clock.stop)
        native = patch.object(
            open_editor,
            "run_native",
            lambda _, path: board_content(path.read_text(encoding="utf-8")),
        )
        native.start()
        self.addCleanup(native.stop)
        opened = patch.object(open_editor, "open_boards", return_value=[self.board])
        self.opened = opened.start()
        self.addCleanup(opened.stop)

    def test_new_ids_fills_and_order_are_no_edit(self):
        self.board.held = """(kicad_pcb (version 20260206) (generator "autopcb")
         (zone (net "GND") (uuid "z") (fill yes (thermal_gap 0.5)
          (island_removal_mode 0)) (filled_polygon (pts (xy 5 5))))
         (gr_circle (center 1 1) (end 2 1) (fill no) (uuid "c"))
         (segment (start 1 1) (end 2 2) (net "A") (uuid "s"))
         (footprint "R" (uuid "r") (at 1 2) (property "Reference" "R3" (uuid "g"))))"""
        self.editor.verify_saved(self.file)

    def test_the_step_models_that_kicad_puts_in_when_it_opens_a_board_are_no_edit(self):
        model = '(model "%s" (offset (xyz 0 0 0))))'
        old = BOARD.replace('"f")))', '"f"))' + model)
        self.file.write_text(old % "${KICAD6_3DMODEL_DIR}/R.3dshapes/R_0402.wrl")
        self.board.held = old % "${KICAD10_3DMODEL_DIR}/R.3dshapes/R_0402.step"
        self.editor.verify_saved(self.file)
        self.board.held = old % "${KICAD10_3DMODEL_DIR}/R.3dshapes/R_0603.step"
        with self.assertRaisesRegex(UnsavedEdits, r"\(footprint R3\)"):
            self.editor.verify_saved(self.file)

    def test_an_edit_that_is_not_saved_is_named(self):
        for old, new, name in (
            ("(at 1 2)", "(at 1 3)", "footprint R3"),
            ("(end 2 2)", "(end 2 3)", "segment"),
            ("(fill no)", "(fill yes)", "gr_circle"),
        ):
            with self.subTest(name=name):
                self.board.held = BOARD.replace(old, new)
                told = rf"\({name}\).* older version\. Save the board there once"
                with self.assertRaisesRegex(RuntimeError, told):
                    self.editor.verify_saved(self.file)

    def test_the_new_file_is_shown(self):
        self.editor.verify_saved(self.file)
        self.file.write_text(BOARD.replace("(end 2 2)", "(end 3 3)"), encoding="utf-8")
        self.assertTrue(self.editor.show())
        self.assertIn("(end 3 3)", self.board.held)

    def test_an_edit_right_after_the_reload_leaves_the_new_board_shown(self):
        self.editor.verify_saved(self.file)
        self.file.write_text(BOARD.replace("(end 2 2)", "(end 3 3)"), encoding="utf-8")
        load = self.board.reload

        def load_and_edit():
            """Load the file; then the user moves a part and starts a track."""
            load()
            self.board.held = self.board.held.replace("(at 1 2)", "(at 1 3)")
            self.board.busy = 10_000

        with patch.object(self.board, "reload", load_and_edit):
            self.assertTrue(self.editor.show())

    def test_an_edit_during_the_check_stops_the_save_and_the_reload(self):
        self.editor.verify_saved(self.file)
        self.board.held = edited = BOARD.replace("(at 1 2)", "(at 1 3)")
        with self.assertRaisesRegex(RuntimeError, "was changed in KiCad"):
            self.editor.verify_unchanged()
        self.assertFalse(self.editor.show())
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
            self.assertFalse(self.editor.show())

    def test_a_window_that_closes_during_the_check_is_named(self):
        self.editor.verify_saved(self.file)
        closed = EditorError("no handler available for request")
        with patch.object(self.board, "verify_idle", side_effect=closed):
            with self.assertRaisesRegex(RuntimeError, "closed the board or does not"):
                self.editor.verify_unchanged()

    def test_routing_does_not_start_on_a_board_with_edits_that_are_not_saved(self):
        OpenEditor.refuse_unsaved(self.file, self.file)
        self.board.held = BOARD.replace("(at 1 2)", "(at 1 3)")
        with self.assertRaisesRegex(UnsavedEdits, r"\(footprint R3\)"):
            OpenEditor.refuse_unsaved(self.file, self.file)
        self.board.busy = 1
        OpenEditor.refuse_unsaved(self.file, self.file)

    def test_a_second_window_with_the_board_is_refused_at_every_check(self):
        self.editor.verify_saved(self.file)
        self.opened.return_value = [self.board, self.board]
        for check in (
            self.editor.verify_unchanged,
            lambda: OpenEditor.holding(self.file),
        ):
            with self.assertRaisesRegex(RuntimeError, "two KiCad windows"):
                check()
        self.opened.return_value = []
        self.assertIsNone(OpenEditor.holding(self.file))

    def test_a_silent_kicad_that_holds_the_board_stops_the_save(self):
        self.opened.return_value = []
        open_editor_of = WorkingSave._open_editor
        self.assertIsNone(open_editor_of(self.file, self.file))
        lock = self.file.with_name(f"~{self.file.name}.lck")
        lock.write_text("", encoding="utf-8")
        for system, hint in (("nt", True), ("posix", False)):
            with (
                self.subTest(system=system),
                patch.object(working_save, "os", SimpleNamespace(name=system)),
                self.assertRaisesRegex(
                    RuntimeError, f"does not answer.*delete {re.escape(lock.name)}"
                ) as caught,
            ):
                open_editor_of(self.file, self.file)
            self.assertEqual("On Windows only" in str(caught.exception), hint)


class LiveKiCad:
    """KiCad's real PCB editor with a board, its API on and settings of its own."""

    START_S = 120
    # KiCad's number for drawing without OpenGL, which GitHub's machines lack.
    CAIRO = 2
    # PowerShell that prints the texts of KiCad's windows, such as a question at start.
    SHOWN = """
        Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
        $ui = [System.Windows.Automation.AutomationElement]
        $all = [System.Windows.Automation.Condition]::TrueCondition
        foreach ($p in Get-Process pcbnew) {
          foreach ($w in $ui::RootElement.FindAll('Children', $all)) {
            if ($w.Current.ProcessId -eq $p.Id) {
              $w.Current.Name
              $w.FindAll('Descendants', $all) | Select-Object -First 40 |
                ForEach-Object { '  ' + $_.Current.Name }
            }
          }
        }
    """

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
                    "graphics": {"canvas_type": self.CAIRO},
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
        try:
            while not self.boards(board):
                if self.process.poll() is not None or time.monotonic() > end:
                    raise RuntimeError(f"KiCad did not open the board: {self.state()}")
                time.sleep(1)
        except BaseException:
            self.close()
            raise

    def state(self) -> str:
        """The exit code of the editor and how KiCad answers at each address."""
        answers = {}
        for address in open_boards._addresses():
            try:
                api = KiCadApi(IpcLink(address, 5))
                answers[address] = [item.path for item in open_boards._saved(api)]
            except (OSError, EditorError) as error:
                answers[address] = repr(error)
        state = f"exit code {self.process.poll()}, answers {answers}"
        if os.name == "nt":
            command = ["powershell", "-NoProfile", "-Command", self.SHOWN]
            shown = subprocess.run(command, capture_output=True, text=True, timeout=60)
            state += f", windows:\n{shown.stdout}{shown.stderr}"
        return state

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
    """Applies and undoes a real preview while KiCad's real editor has the board open."""

    @unittest.skipIf(
        sys.platform.startswith("linux") and not os.environ.get("DISPLAY"),
        "KiCad's editor needs a display",
    )
    def test_the_open_window_shows_an_applied_and_an_undone_preview(self):
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary).resolve() / "project"
            project.mkdir()
            source = SingleNetSearchTests().project(project)
            before = source.read_bytes()
            run_id = run_project(project, max_rounds=1, workers=2)["run_id"]
            with (
                patch.dict(os.environ, {CACHE_ENV: tempfile.gettempdir()}),
                contextlib.closing(LiveKiCad(Path(temporary), source)),
            ):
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
                self.assertTrue(undo_apply(project)["shown_in_kicad"])
                self.assertEqual(source.read_bytes(), before)
                (window,) = open_boards(source)
                self.assertNotIn("(segment", window.text())
