"""test_board_claim.py: a second start finds the desktop window that shows a board.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


@unittest.skipUnless(importlib.util.find_spec("PySide6"), "PySide6 is not installed")
class BoardClaimTests(unittest.TestCase):
    """Tests of the claim that a window has on its board."""

    def setUp(self):
        """Create two projects and a private folder for the lock files."""
        from PySide6.QtWidgets import QApplication

        from autopcb.board_claim import BoardClaim

        self.claims = BoardClaim
        self.app = QApplication.instance() or QApplication(
            ["autopcb-qa", "-platform", "offscreen"]
        )
        folder = tempfile.TemporaryDirectory(prefix="autopcb-claim-")
        self.addCleanup(folder.cleanup)
        home = Path(folder.name)
        self.locks = home / "locks"
        place = patch.object(BoardClaim, "_folder", return_value=self.locks)
        place.start()
        self.addCleanup(place.stop)
        self.first, self.second = home / "first.kicad_pro", home / "second.kicad_pro"
        for project in (self.first, self.second):
            project.touch()
            project.with_suffix(".kicad_pcb").touch()

    def window(self, project: Path):
        """A claim on a project and the list of calls that it answered."""
        calls = []
        claim = self.claims(lambda: calls.append(project))
        claim(project)
        self.addCleanup(claim, self.locks)
        return claim, calls

    def test_a_second_start_calls_the_window_that_shows_the_board(self):
        _claim, calls = self.window(self.first)
        _other, others = self.window(self.second)
        self.assertTrue(self.claims.show_other(self.first.with_suffix(".kicad_pcb")))
        self.assertEqual((calls, others), ([self.first], []))

    def test_a_board_that_no_window_shows_is_free(self):
        self.assertFalse(self.claims.show_other(self.first))
        claim, calls = self.window(self.first)
        claim(self.second)
        self.assertFalse(self.claims.show_other(self.first))
        self.assertTrue(self.claims.show_other(self.second))
        self.assertEqual(len(calls), 1)

    def test_a_second_window_takes_the_board_over_when_the_first_closes(self):
        claim, calls = self.window(self.first)
        _other, others = self.window(self.first)
        self.assertTrue(self.claims.show_other(self.first))
        claim(self.locks)
        self.app.processEvents()
        self.assertTrue(self.claims.show_other(self.first))
        self.assertEqual((len(calls), len(others)), (1, 1))

    def test_a_cache_folder_that_cannot_be_written_only_ends_the_calls(self):
        self.locks.parent.joinpath("file").touch()
        with patch.object(
            self.claims, "_folder", return_value=self.locks.parent / "file" / "locks"
        ):
            self.window(self.first)
            self.assertFalse(self.claims.show_other(self.first))
        _claim, calls = self.window(self.first)
        with patch.object(Path, "touch", side_effect=PermissionError):
            self.assertFalse(self.claims.show_other(self.first))
        self.assertEqual(calls, [])

    def test_a_window_that_does_not_answer_is_not_waited_for(self):
        claim, calls = self.window(self.first)
        claim.watch.removePaths(claim.watch.directories())
        with patch.object(self.claims, "ANSWER_MS", 100):
            self.assertFalse(self.claims.show_other(self.first))
        self.assertEqual(calls, [])
        self.assertEqual([p for p in self.locks.iterdir() if p.suffix == ".call"], [])

    def test_the_lock_of_a_program_that_crashed_does_not_count(self):
        self.locks.mkdir()
        lock, _call = self.claims._files(self.first)
        code = (
            "import os, sys; from PySide6.QtCore import QLockFile; "
            "lock = QLockFile(sys.argv[1]); taken = lock.tryLock(0); "
            "os._exit(0 if taken else 1)"
        )
        subprocess.run([sys.executable, "-c", code, lock.fileName()], check=True)
        self.assertTrue(Path(lock.fileName()).exists())
        self.assertFalse(self.claims.show_other(self.first))
        self.assertEqual(self.window(self.first)[0].lock.fileName(), lock.fileName())


if __name__ == "__main__":
    unittest.main()
