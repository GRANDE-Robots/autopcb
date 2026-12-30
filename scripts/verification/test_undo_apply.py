"""test_undo_apply.py: check that an undone Apply gives the old board back and loses nothing.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import contextlib
import errno
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import Mock, patch

import pcbnew

from autopcb import cli
from autopcb.kept_preview import KeptPreview
from autopcb.layout import Layout
from autopcb.workspace import Workspace
from core.paths import ProjectStorage
from core import pcb_io
from core.pcb_io import BoardSaveGuard
from core.project import ProjectPaths
from pcb import open_editor
from pcb.net_routing import undo_apply as undoing
from pcb.net_routing.apply_history import ApplyHistory
from pcb.net_routing.run_store import _exclusive
from pcb.net_routing.runner import run_project
from pcb.net_routing.undo_apply import undo_apply
from pcb.net_routing.working_save import save_working
from pcb.open_editor import UnsavedEdits
from verification import test_autoroute_single as route_fixtures
from verification import test_open_editor as editor_fixtures


class UndoApplyTests(unittest.TestCase):
    """Takes real Applies of a small board back.

    One run connected the two nets of the board one after the other, and each result was
    applied. Every test works on a copy of that project, so on one that was moved.
    """

    @classmethod
    def setUpClass(cls):
        """Route and apply twice, and remember the board before and after each time."""
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.made = Path(folder.name).resolve() / "made"
        cls.made.mkdir()
        board = route_fixtures.SingleNetSearchTests().project(cls.made)
        cls.boards, cls.run_id = [board.read_bytes()], None
        with patch.object(open_editor, "open_boards", return_value=[]):
            for single in ({"single_net_search": True}, {}):
                cls.run_id = run_project(
                    cls.made, resume=cls.run_id, max_rounds=1, workers=1, **single
                )["run_id"]
                cls.apply(cls.made)
                cls.boards.append(board.read_bytes())

    def setUp(self):
        """Copy the project, and pretend that no KiCad runs."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.project = Path(folder.name).resolve() / "moved"
        shutil.copytree(self.made, self.project)
        self.paths = ProjectPaths(self.project)
        self.board = self.paths.board
        runs = self.project / "results" / "autoroute"
        self.record, self.lock = runs / f"{self.run_id}.json", runs / "active.lock"
        self.copies = runs / "preimages"
        opened = patch.object(open_editor, "open_boards", return_value=[])
        self.opened = opened.start()
        self.addCleanup(opened.stop)

    @classmethod
    def apply(cls, project: Path) -> dict:
        """Apply the preview of the run."""
        return save_working(project, cls.run_id, apply=True, progress=lambda _: None)

    def files(self) -> dict[Path, bytes]:
        """Every file of the project with its content, but for the lock."""
        return {
            path: path.read_bytes()
            for path in self.project.rglob("*")
            if path.is_file() and path != self.lock
        }

    def assert_refused(self, reason: str, *arguments, error=RuntimeError):
        """Assert that an undo stops for a reason and leaves every file as it was."""
        before = self.files()
        with self.assertRaisesRegex(error, reason):
            undo_apply(self.project, *arguments)
        self.assertEqual(self.files(), before)

    def command(self, after=lambda: None) -> Layout:
        """The layout of the command and the window, with its KiCad job run here.

        Inputs:
            after: Called when the job has done its work, before it reports.
        """

        def worker(operation, _entry, _report, *arguments, output, **_):
            """Do the job and report it, a refusal as the native worker does."""
            try:
                if operation == "undo":
                    result = undo_apply(self.project, *arguments)
                else:
                    result = self.apply(self.project)
                after()
            except (OSError, RuntimeError, ValueError) as error:
                raise RuntimeError(str(error)) from error
            output.write_text(json.dumps(result), encoding="utf-8")

        native = Mock(worker=worker)
        return Layout(native, self.paths, ProjectStorage(self.project))

    @staticmethod
    def disk_full_after(writes: int):
        """A disk that takes ``writes`` files and is full at the next one."""
        flush, answers = os.fsync, [None] * writes
        answers.append(OSError(errno.ENOSPC, "No space left on device"))

        def fsync(descriptor):
            """Flush, or fail as a full disk does."""
            if answers and (answer := answers.pop(0)):
                raise answer
            flush(descriptor)

        return patch.object(os, "fsync", fsync)

    def told(self, action) -> str:
        """What the user reads when an Apply or Undo stops."""
        with self.assertRaises(RuntimeError) as stopped:
            action()
        return str(stopped.exception)

    def test_a_full_disk_is_told_in_plain_words_by_undo_and_apply(self):
        layout = self.command()
        undo_apply(self.project)  # so that there is also something to apply
        saved = self.board.read_bytes()
        for name, action in (
            ("undo", layout.undo),
            ("apply", lambda: layout.apply(self.run_id)),
        ):
            # The first write is the copy that is kept, the third one the board.
            for writes, what in (
                (0, "cannot keep a copy of the board in .*preimages"),
                (2, "^AutoPCB could not save"),
            ):
                with self.subTest(name, writes=writes), self.disk_full_after(writes):
                    told = self.told(action)
                    self.assertRegex(
                        told,
                        what + ", because the disk is full. The board was not changed. "
                        "Free some space, then try again.$",
                    )
                    self.assertNotRegex(told, "Errno|No space left")
                    self.assertEqual(self.board.read_bytes(), saved)

    def test_a_write_protected_folder_gets_advice_that_works(self):
        layout = self.command()
        denied = PermissionError(errno.EACCES, "Permission denied")
        for action, board in (
            (layout.undo, self.boards[1]),
            (lambda: layout.apply(self.run_id), self.boards[2]),
        ):
            saved = self.board.read_bytes()
            with patch.object(Path, "touch", side_effect=denied):
                told = self.told(action)
            self.assertEqual(
                told,
                f"AutoPCB cannot save in {self.project}, because the folder is "
                "write-protected. The board was not changed. Make it writable, then "
                "try again.",
            )
            self.assertEqual(self.board.read_bytes(), saved)
            action()  # the folder takes new files again
            self.assertEqual(self.board.read_bytes(), board)

    def test_a_locked_board_file_gets_advice_that_works(self):
        layout = self.command()

        def locked(staged, target):
            """Refuse as Windows and macOS do for a board that is locked."""
            raise PermissionError(
                errno.EPERM,
                "Operation not permitted",
                str(staged),
                None,
                str(target),
            )

        with (
            patch.object(pcb_io, "replace_file", locked),
            patch.object(os, "access", return_value=False),
        ):
            self.assertEqual(
                self.told(layout.undo),
                f"AutoPCB cannot save {self.board}, because the file is "
                "write-protected. The board was not changed. Make it writable, then "
                "try again.",
            )
        self.assertEqual(self.board.read_bytes(), self.boards[2])
        layout.undo()  # the file can be replaced again
        self.assertEqual(self.board.read_bytes(), self.boards[1])

    def test_a_disk_that_fills_after_the_save_is_not_called_unchanged(self):
        def full():
            """Fail as the report of the finished job does on a full disk."""
            raise OSError(errno.ENOSPC, "No space left on device")

        told = self.told(self.command(after=full).undo)
        self.assertEqual(self.board.read_bytes(), self.boards[1])
        # "Try again" would undo a second Apply.
        self.assertEqual(
            told,
            "AutoPCB could not finish, because the disk is full. The saved board has "
            "changed. Free some space, then load the board again and check it.",
        )

    def test_a_disk_without_room_for_a_temporary_file_is_called_full(self):
        layout = self.command()
        # What Python raises when the one disk has not even four bytes left.
        none = FileNotFoundError(
            errno.ENOENT, "No usable temporary directory found in ['/tmp', '/var/tmp']"
        )
        for name, action in (
            ("undo", layout.undo),
            ("apply", lambda: layout.apply(self.run_id)),
        ):
            with self.subTest(name), patch.object(tempfile, "gettempdir") as folder:
                folder.side_effect = none
                self.assertEqual(
                    self.told(action),
                    "AutoPCB could not save, because the disk is full. The board was "
                    "not changed. Free some space, then try again.",
                )
                self.assertEqual(self.board.read_bytes(), self.boards[2])

    def test_undo_goes_back_step_by_step_and_apply_forward_again(self):
        first, second, third = self.boards
        kept = KeptPreview(self.paths, ProjectStorage(self.project))
        self.assertIsNone(kept())
        undone = undo_apply(self.project)
        self.assertEqual(self.board.read_bytes(), second)
        self.assertEqual(
            {name: undone[name] for name in ("status", "run_id", "shown_in_kicad")},
            {"status": "undone", "run_id": self.run_id, "shown_in_kicad": None},
        )
        self.assertIsNone(undone["record_error"])
        self.assertEqual(Path(undone["restored"]).read_bytes(), second)
        self.assertEqual(Path(undone["preimage"]).read_bytes(), third)
        offered = kept()
        self.assertEqual(
            [offered[n] for n in ("run_id", "saved_board_opens", "best_preview_opens")],
            [self.run_id, 1, 0],
        )

        os.utime(self.record, (1_000_000_000, 1_000_000_000))
        left = kept()
        self.apply(self.project)
        self.assertEqual(self.board.read_bytes(), third)
        self.assertIsNone(kept())
        undo_apply(self.project)
        self.assertEqual(self.board.read_bytes(), second)
        # The preview is as old as before, also in what the window says about it.
        self.assertEqual(kept(), left)
        undo_apply(self.project)
        self.assertEqual(self.board.read_bytes(), first)
        self.assert_refused("nothing more to undo")

    def test_a_board_that_was_changed_since_stays_as_it_is(self):
        self.board.write_bytes(self.boards[2] + b"\n")
        self.assert_refused("was changed after the last Apply.*is kept as .*moved")

    def test_a_project_without_an_apply_gets_no_file(self):
        shutil.rmtree(self.project / "results")
        self.assert_refused("no record of an Apply")

    def test_only_the_named_apply_is_undone_when_two_windows_ask(self):
        name = max(self.copies.glob("*.kicad_pcb")).name
        undo_apply(self.project, name)
        self.assertEqual(self.board.read_bytes(), self.boards[1])
        self.assert_refused("no longer the one that this Apply wrote", name)

    def test_an_undo_waits_for_no_other_job(self):
        with _exclusive(self.lock):
            self.assert_refused("Another AutoPCB run is active")

    def test_the_open_window_shows_the_board_from_before(self):
        window = editor_fixtures.PretendBoard(self.board)
        self.opened.return_value = [window]
        self.assertTrue(undo_apply(self.project)["shown_in_kicad"])
        self.assertEqual(self.board.read_bytes(), self.boards[1])
        self.assertEqual(window.held, self.board.read_text(encoding="utf-8"))

    def test_changes_that_only_kicad_has_stop_an_undo(self):
        window = editor_fixtures.PretendBoard(self.board)
        self.opened.return_value = [window]
        window.held = edited = window.held.replace("(segment", "(gr_line", 1)
        self.assert_refused("not saved.*Undo would lose them", error=UnsavedEdits)
        self.assertEqual(window.held, edited)
        self.opened.return_value = []
        lock = self.board.with_name(f"~{self.board.name}.lck")
        lock.write_text("", encoding="utf-8")
        self.assert_refused("does not answer AutoPCB")

    def test_a_change_in_kicad_during_the_undo_stops_it(self):
        window = editor_fixtures.PretendBoard(self.board)
        self.opened.return_value = [window]
        keep = ApplyHistory.keep

        def edit(*arguments, **options):
            """Let the user draw while the copy is written."""
            window.held = window.held.replace("(segment", "(gr_line", 1)
            return keep(*arguments, **options)

        with (
            patch.object(ApplyHistory, "keep", edit),
            self.assertRaisesRegex(RuntimeError, "changed in KiCad.*Undo would lose"),
        ):
            undo_apply(self.project)
        self.assertEqual(self.board.read_bytes(), self.boards[2])

    def undo_without_power_at(self, step, left: bytes, following: bytes) -> None:
        """Assert which board a power loss leaves, and which one the next undo gives.

        Inputs:
            step: Patch of the step at which the power is lost.
            left: The board after that.
            following: The board after another undo.
        """
        with step as reached:
            reached.side_effect = KeyboardInterrupt
            with self.assertRaises(KeyboardInterrupt):
                undo_apply(self.project)
        self.assertEqual(self.board.read_bytes(), left)
        undo_apply(self.project)
        self.assertEqual(self.board.read_bytes(), following)

    def test_a_power_loss_before_the_board_is_replaced_changes_nothing(self):
        step = patch.object(BoardSaveGuard, "save")
        self.undo_without_power_at(step, self.boards[2], self.boards[1])

    def test_a_power_loss_after_the_board_is_replaced_keeps_the_way_back(self):
        step = patch.object(undoing, "_save")
        self.undo_without_power_at(step, self.boards[1], self.boards[0])

    def test_a_full_disk_or_a_protected_folder_leaves_the_board(self):
        flush, record = os.fsync, self.record.read_bytes()
        full = OSError(errno.ENOSPC, "No space left on device")
        for number in range(3):
            answers = [None] * number + [full]

            def fsync(descriptor):
                """Flush, or fail as a full disk does."""
                if answer := answers.pop(0):
                    raise answer
                flush(descriptor)

            with (
                self.subTest(full_at=number),
                patch.object(os, "fsync", fsync),
                self.assertRaisesRegex(OSError, "No space left|the disk is full"),
            ):
                undo_apply(self.project)
        denied = PermissionError(errno.EACCES, "Permission denied")
        with (
            patch.object(Path, "touch", side_effect=denied),
            self.assertRaisesRegex(OSError, "cannot save in .*Permission denied"),
        ):
            undo_apply(self.project)
        self.assertEqual(self.board.read_bytes(), self.boards[2])
        self.assertEqual(self.record.read_bytes(), record)
        self.assertEqual(list(self.project.glob(".board-write-*")), [])

    def test_the_project_file_stays_as_it_was_changed_since(self):
        settings = self.paths.settings
        settings.write_text(settings.read_text("utf-8") + "\n", encoding="utf-8")
        changed = settings.read_bytes()
        undo_apply(self.project)
        self.assertEqual(settings.read_bytes(), changed)
        self.assertEqual(self.board.read_bytes(), self.boards[1])
        self.assertIsNone(KeptPreview(self.paths, ProjectStorage(self.project))())

    def test_the_command_undoes_and_inspect_names_what_is_left_to_undo(self):
        results = Workspace(self.project).storage(self.paths.entry).results
        results.mkdir(parents=True)
        self.record.parent.rename(results / "autoroute")

        def run(*arguments) -> tuple[int, dict]:
            """Run ``autopcb`` on the project; its exit status and report."""
            chosen = ("--workspace", self.project, "--project", self.paths.entry)
            with (
                patch("signal.signal"),
                contextlib.redirect_stdout(io.StringIO()) as printed,
            ):
                status = cli.main([*map(str, (*chosen, *arguments))])
            return status, json.loads(printed.getvalue())

        _, inspected = run("inspect")
        last = Path(inspected["undo"]["preimage"])
        self.assertEqual(last.read_bytes(), self.boards[1])
        status, undone = run("undo", last)
        self.assertEqual((status, undone["kind"]), (0, "layout_undo"), undone)
        self.assertEqual(undone["applied_at"], inspected["undo"]["applied_at"])
        self.assertEqual(self.board.read_bytes(), self.boards[1])
        status, refused = run("undo", last.name)
        self.assertEqual((status, refused["status"]), (2, "blocked"))
        self.assertIn("no longer the one that this Apply wrote", refused["error"])
        self.assertEqual(run("undo")[0], 0)
        self.assertEqual(self.board.read_bytes(), self.boards[0])
        self.assertIsNone(run("inspect")[1]["undo"])

    def test_a_run_that_went_on_keeps_its_record(self):
        state = json.loads(self.record.read_text(encoding="utf-8"))
        state["checkpoint"]["candidate_sha256"] = "a better board"
        self.record.write_text(json.dumps(state), encoding="utf-8")
        went_on = self.record.read_bytes()
        self.assertIsNone(undo_apply(self.project)["record_error"])
        self.assertEqual(self.record.read_bytes(), went_on)
        self.record.unlink()
        self.assertRegex(
            undo_apply(self.project)["record_error"], "could not be updated: No such"
        )
        self.assertEqual(self.board.read_bytes(), self.boards[0])

    def test_a_moved_part_goes_back_to_its_place(self):
        part = next(iter(pcbnew.LoadBoard(str(self.board)).GetFootprints()))
        reference, place = part.GetReference(), part.GetPosition()
        board = pcbnew.LoadBoard(str(self.board))
        board.FindFootprintByReference(reference).Move(pcbnew.VECTOR2I_MM(1, 2))
        other = self.project / "results" / "moved.kicad_pcb"
        pcbnew.SaveBoard(str(other), board)
        ApplyHistory(self.copies).keep(
            "apply",
            self.board.name,
            self.board.read_bytes(),
            other.read_bytes(),
            run_id=self.run_id,
        )
        shutil.copyfile(other, self.board)
        undo_apply(self.project)
        back = pcbnew.LoadBoard(str(self.board)).FindFootprintByReference(reference)
        self.assertEqual(back.GetPosition(), place)


if __name__ == "__main__":
    unittest.main()
