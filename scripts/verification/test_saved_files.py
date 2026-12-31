"""test_saved_files.py: check how the desktop notices that saved files have changed.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import os
from pathlib import Path
import tempfile
import unittest

from autopcb.saved_files import SavedFiles


class SavedFilesTests(unittest.TestCase):
    """Tests of what some files held at one time."""

    def setUp(self):
        """Name a board and a policy, of which only the board exists."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.board = Path(folder.name) / "board.kicad_pcb"
        self.policy = Path(folder.name) / "autopcb.json"
        self.board.write_text("(kicad_pcb)", encoding="utf-8")
        self.files = SavedFiles((self.board, self.policy))

    def test_files_that_were_left_alone_have_not_changed(self):
        self.assertIsNone(self.files.changed())
        self.assertIsNone(SavedFiles().changed())

    def test_saving_the_same_content_again_is_no_change(self):
        os.utime(self.board, (0, 0))
        self.assertIsNone(self.files.changed())
        self.assertIsNone(self.files.changed())

    def test_other_content_of_the_same_size_is_a_change(self):
        self.board.write_text("(kicad_PCB)", encoding="utf-8")
        os.utime(self.board, (0, 0))
        self.assertEqual(self.files.changed(), self.board)

    def test_a_removed_and_an_added_file_are_changes(self):
        self.policy.write_text("{}", encoding="utf-8")
        self.assertEqual(self.files.changed(), self.policy)
        self.policy.unlink()
        self.board.unlink()
        self.assertEqual(self.files.changed(), self.board)


if __name__ == "__main__":
    unittest.main()
