"""requirements_file.py: the text file that keeps the requirements of a workspace.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import os
from pathlib import Path
import tempfile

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
        number, name = tempfile.mkstemp(
            prefix=f".{self.path.name}-", dir=self.path.parent
        )
        try:
            with open(number, "w", encoding="utf-8", newline="\n") as file:
                file.write(text.strip() + "\n")
                file.flush()
                os.fsync(file.fileno())
            replace_file(Path(name), self.path)
        except BaseException:
            Path(name).unlink(missing_ok=True)
            raise
        self.text = text.strip()

    def unsaved(self, text: str) -> bool:
        """Whether a text would be lost, which an empty one is not."""
        return text.strip() not in ("", self.text)
