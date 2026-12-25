"""test_replace_file.py: check that a replaced file stays readable for the same people.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core.replace_file import replace_file


class ReplaceFileTests(unittest.TestCase):
    """Checks the content and permissions of replaced files."""

    def setUp(self):
        """Prepare a private finished file beside the path of the file to replace."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.target = Path(folder.name) / "board.kicad_pcb"
        self.staged = Path(folder.name) / "staged.tmp"
        self.staged.write_text("new", encoding="utf-8")
        self.staged.chmod(0o600)

    @unittest.skipIf(os.name == "nt", "Windows has no group permissions")
    def test_the_file_keeps_its_permissions(self):
        self.target.write_text("old", encoding="utf-8")
        self.target.chmod(0o664)
        replace_file(self.staged, self.target)
        self.assertEqual(self.target.read_text(encoding="utf-8"), "new")
        self.assertEqual(self.target.stat().st_mode & 0o777, 0o664)

    def test_a_drive_that_refuses_permission_changes_still_gets_the_file(self):
        self.target.write_text("old", encoding="utf-8")
        with mock.patch("os.chmod", side_effect=PermissionError):
            replace_file(self.staged, self.target)
        self.assertEqual(self.target.read_text(encoding="utf-8"), "new")

    def test_a_missing_file_is_created(self):
        replace_file(self.staged, self.target)
        self.assertEqual(self.target.read_text(encoding="utf-8"), "new")


if __name__ == "__main__":
    unittest.main()
