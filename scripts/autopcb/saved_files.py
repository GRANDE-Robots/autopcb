"""saved_files.py: notice that saved files no longer hold what they held.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from core.compat import file_sha256


class SavedFiles:
    """What some files held at one time, to tell later which of them has changed."""

    def __init__(self, files: Iterable[Path] = ()):
        """Note what the files hold now; a missing file is noted as such."""
        self.kept = {file: (self.stamp(file), self.digest(file)) for file in files}

    @staticmethod
    def stamp(file: Path) -> tuple[int, int] | None:
        """The time of the last change in ns and the size, or None without the file."""
        try:
            found = file.stat()
        except OSError:
            return None
        return found.st_mtime_ns, found.st_size

    @staticmethod
    def digest(file: Path) -> str | None:
        """The SHA-256 of the file, or None when it cannot be read."""
        try:
            return file_sha256(file)
        except OSError:
            return None

    def changed(self) -> Path | None:
        """The first file that holds something else now, or None.

        A file is read again only when its time or size has changed, and saving the
        same content again is no change.
        """
        for file, (stamp, digest) in self.kept.items():
            now = self.stamp(file)
            if now == stamp:
                continue
            if self.digest(file) != digest:
                return file
            self.kept[file] = now, digest
        return None
