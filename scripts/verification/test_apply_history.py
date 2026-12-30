"""test_apply_history.py: check which replaced board may come back, and that none is lost.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from pcb.net_routing.apply_history import ApplyHistory


class ApplyHistoryTests(unittest.TestCase):
    """Tests with boards that are only a few bytes, without KiCad."""

    def setUp(self):
        """Start with a project whose board was never replaced."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve() / "autoroute" / "preimages"
        self.history = ApplyHistory(self.folder)

    def keep(self, before: bytes, after: bytes, action: str = "apply") -> Path:
        """Note that one board takes the place of another in a run called r."""
        return self.history.keep(
            action, "amp.kicad_pcb", before, after, run_id="r", run={"best": 1}
        )

    def before(self, board: bytes) -> bytes | None:
        """The board from before the Apply that wrote ``board``, or None."""
        step = self.history.last(hashlib.sha256(board).hexdigest())
        return step and self.history.board_before(step)

    def refusal(self, board: bytes) -> str:
        """Why nothing can be undone on this board."""
        return self.history.refusal(hashlib.sha256(board).hexdigest())

    def test_each_apply_leads_to_the_board_before_it_until_none_is_left(self):
        self.keep(b"A", b"B")
        self.keep(b"B", b"C")
        self.assertEqual(self.before(b"C"), b"B")
        self.assertEqual(self.before(b"B"), b"A")
        self.assertIsNone(self.before(b"A"))
        self.assertIn("nothing more to undo", self.refusal(b"A"))

    def test_an_undo_is_kept_but_is_no_apply_that_can_be_undone(self):
        self.keep(b"A", b"B")
        copy = self.keep(b"B", b"A", "undo")
        self.assertEqual(copy.read_bytes(), b"B")
        self.assertIsNone(self.before(b"A"))
        self.keep(b"A", b"B")
        self.assertEqual(self.before(b"B"), b"A")

    def test_a_board_that_was_changed_since_is_told_with_the_copy(self):
        copy = self.keep(b"A", b"B")
        self.keep(b"B", b"A", "undo")
        self.assertIsNone(self.before(b"B, edited"))
        self.assertIn("was changed after the last Apply", self.refusal(b"B, edited"))
        self.assertIn(str(copy), self.refusal(b"B, edited"))

    def test_a_board_that_was_changed_between_two_applies_is_not_called_the_first(self):
        self.keep(b"A", b"B")
        self.keep(b"B, edited", b"C")
        self.assertNotIn("before AutoPCB routed it", self.refusal(b"B, edited"))

    def test_without_a_record_the_folder_is_named(self):
        self.assertIsNone(self.before(b"A"))
        self.assertIn(str(self.folder), self.refusal(b"A"))
        self.assertFalse(self.folder.exists())

    def test_two_replacements_in_one_second_keep_two_boards(self):
        copies = [self.keep(b"A", b"B"), self.keep(b"B", b"A", "undo")]
        self.assertEqual([copy.read_bytes() for copy in copies], [b"A", b"B"])
        for copy in copies:
            self.assertRegex(copy.name, r"^\d{8}T\d{6}Z-amp\.kicad_pcb$")

    def test_the_way_back_is_on_the_disk_and_names_no_folder(self):
        flush, flushed = os.fsync, []

        def fsync(descriptor):
            """Remember which file is flushed."""
            flushed.append(os.fstat(descriptor).st_size)
            flush(descriptor)

        with mock.patch.object(os, "fsync", fsync):
            copy = self.keep(b"A", b"B")
        record = copy.with_suffix(".json")
        self.assertEqual(flushed, [1, record.stat().st_size])
        self.assertNotIn(self.folder.name, record.read_text(encoding="utf-8"))
        moved = self.folder.parents[1] / "moved"
        self.folder.parent.rename(moved)
        self.history = ApplyHistory(moved / "preimages")
        self.assertEqual(self.before(b"B"), b"A")

    def test_a_full_disk_leaves_neither_file_and_says_so(self):
        flush = os.fsync
        full = OSError(errno.ENOSPC, "No space left on device")
        for answers in ([full], [None, full]):

            def fsync(descriptor):
                """Flush, or fail as a full disk does."""
                if answer := answers.pop(0):
                    raise answer
                flush(descriptor)

            with (
                self.subTest(files=len(answers)),
                mock.patch.object(os, "fsync", fsync),
                self.assertRaisesRegex(
                    OSError,
                    "cannot keep a copy .*because the disk is full. The board was not "
                    "changed. Free some space, then try again.$",
                ),
            ):
                self.keep(b"A", b"B")
            self.assertEqual(list(self.folder.iterdir()), [])

    def test_a_write_protected_place_is_told_with_what_to_do(self):
        for number in (errno.EACCES, errno.EPERM, errno.EROFS):
            denied = OSError(number, os.strerror(number))
            with (
                self.subTest(errno.errorcode[number]),
                mock.patch.object(Path, "open", side_effect=denied),
                self.assertRaisesRegex(
                    OSError,
                    "preimages, because the folder is write-protected. The board was "
                    "not changed. Make it writable, then try again.$",
                ),
            ):
                self.keep(b"A", b"B")

    def test_another_reason_keeps_the_words_of_the_system(self):
        broken = OSError(errno.EIO, "Input/output error")
        with (
            mock.patch.object(Path, "open", side_effect=broken),
            self.assertRaisesRegex(
                OSError, "preimages: Input/output error. The board was not changed.$"
            ),
        ):
            self.keep(b"A", b"B")

    def test_a_copy_that_is_gone_or_changed_is_not_put_back(self):
        copy = self.keep(b"A", b"B")
        for spoil in (lambda: copy.write_bytes(b"other"), copy.unlink):
            spoil()
            with self.assertRaisesRegex(RuntimeError, f"{copy.name} is missing or"):
                self.before(b"B")

    def test_files_that_are_no_record_are_passed_over(self):
        copy = self.keep(b"A", b"B")
        record = json.loads(copy.with_suffix(".json").read_text(encoding="utf-8"))
        for name, text in (
            ("99991231T000000Z-amp.json", "{"),
            ("99991231T000001Z-amp.json", "[]"),
            ("99991231T000002Z-amp.json", json.dumps({**record, "schema": 2})),
            ("net-alias-0.json", "{}"),
            ("99991231T000003Z-amp.kicad_pcb", "a copy of an older AutoPCB"),
        ):
            (self.folder / name).write_text(text, encoding="utf-8")
        self.assertEqual(self.before(b"B"), b"A")


if __name__ == "__main__":
    unittest.main()
