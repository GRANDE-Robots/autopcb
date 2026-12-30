"""requirements_file.py: the text files that keep the requirements of a workspace.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import os
from pathlib import Path
from uuid import uuid4

from core.replace_file import replace_file


class RequirementsFile:
    """Reads and saves the requirements, and knows which text is saved."""

    def __init__(self, path: Path):
        """Name the file, which may be missing."""
        self.path = path
        self.text = ""

    def read(self) -> str:
        """The saved text, or an empty text without a file.

        Outputs:
            The text. Raises OSError or UnicodeError for a file that cannot be read.
        """
        if not self.path.is_file():
            return ""
        text = self.path.read_text(encoding="utf-8-sig")
        self.text = text.strip()
        return text

    def save(self, text: str) -> None:
        """Save a text. The file keeps its old text until the new one is complete.

        Outputs:
            None. Raises OSError when the file cannot be written.
        """
        self.path.parent.mkdir(parents=True, exist_ok=True)
        staged = self.path.with_name(f".{self.path.name}-{uuid4().hex}")
        try:
            with staged.open("x", encoding="utf-8", newline="\n") as file:
                file.write(text.strip() + "\n")
                file.flush()
                os.fsync(file.fileno())
            replace_file(staged, self.path)
        except BaseException:
            staged.unlink(missing_ok=True)
            raise
        self.text = text.strip()

    def unsaved(self, text: str) -> bool:
        """Whether a text would be lost, which an empty one is not."""
        return text.strip() not in ("", self.text)


class RequirementsDraft:
    """What was typed in the window and not saved yet, in a file of its own."""

    def __init__(self, saved: RequirementsFile, path: Path):
        """Name the file that keeps the text beside the saved one, never writing that."""
        self.saved, self.file = saved, RequirementsFile(path)

    def read(self) -> str:
        """The kept text, or an empty text without one; fails as ``RequirementsFile``."""
        return self.file.read()

    def keep(self, text: str) -> None:
        """Keep a text that the saved file lacks, or drop the kept one without such.

        Outputs:
            None. Raises OSError when the file cannot be written or removed.
        """
        if self.saved.unsaved(text):
            self.file.save(text)
        else:
            self.file.path.unlink(missing_ok=True)
