"""test_requirements_file.py: check how the desktop keeps the requirements text.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from pathlib import Path
import tempfile
import unittest
from unittest import mock

from autopcb.requirements_file import RequirementsDraft, RequirementsFile


class RequirementsFileTests(unittest.TestCase):
    """Tests of the requirements file of a workspace."""

    def setUp(self):
        """Name a file in a folder that does not exist yet."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "data" / "requirements.txt"
        self.file = RequirementsFile(self.path)

    def test_a_saved_text_is_read_again(self):
        self.assertEqual(self.file.read(), "")
        self.file.save(" A 5 V board, 20 °C\n\n")
        self.assertEqual(self.path.read_bytes(), "A 5 V board, 20 °C\n".encode())
        self.assertEqual(RequirementsFile(self.path).read(), "A 5 V board, 20 °C\n")

    def test_a_new_file_can_be_read_by_whoever_can_read_the_others(self):
        self.file.save("Two relays")
        other = self.path.with_name("other.txt")
        other.write_text("Three relays", encoding="utf-8")
        self.assertEqual(self.path.stat().st_mode, other.stat().st_mode)

    def test_a_full_disk_leaves_the_old_text_and_nothing_else(self):
        self.file.save("The old text")
        with (
            mock.patch("os.fsync", side_effect=OSError(28, "No space left on device")),
            self.assertRaises(OSError),
        ):
            self.file.save("The new text")
        self.assertEqual(self.path.read_text(encoding="utf-8"), "The old text\n")
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        self.assertTrue(self.file.unsaved("The new text"))

    def test_only_a_text_that_the_file_lacks_is_unsaved(self):
        self.assertFalse(self.file.unsaved(" \n"))
        self.assertTrue(self.file.unsaved("Two relays"))
        self.file.save("Two relays")
        self.assertFalse(self.file.unsaved("Two relays\n"))
        self.assertTrue(self.file.unsaved("Three relays"))
        self.path.write_text("Written by hand", encoding="utf-8")
        again = RequirementsFile(self.path)
        again.read()
        self.assertFalse(again.unsaved("Written by hand"))

    def test_a_draft_keeps_what_is_not_saved_and_leaves_the_saved_file_alone(self):
        self.file.save("The saved text")
        draft = RequirementsDraft(self.file, self.path.with_name("draft.txt"))
        draft.keep("The saved text, and a relay")
        self.assertEqual(draft.read(), "The saved text, and a relay\n")
        self.assertEqual(self.path.read_text(encoding="utf-8"), "The saved text\n")
        for text in ("The saved text\n\n", " "):
            with self.subTest(text=text):
                draft.keep("Two relays")
                draft.keep(text)
                self.assertEqual(draft.read(), "")
                self.assertFalse(self.path.with_name("draft.txt").exists())


if __name__ == "__main__":
    unittest.main()
