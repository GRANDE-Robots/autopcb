"""replace_file.py: put a finished temporary file in the place of a user's file.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import contextlib
import os
import shutil
from pathlib import Path


class ReplaceFile:
    """Replaces a file in one step and keeps who may read and write it."""

    def __call__(self, staged: Path, target: Path) -> None:
        """Move ``staged`` over ``target``.

        A new temporary file is private to its owner. It first gets the permissions of
        the file it replaces, unless the drive sets the permissions itself and refuses.

        Inputs:
            staged: Finished file in the target's folder.
            target: File to replace; it may be missing.
        Outputs:
            None. Raises OSError when the file cannot be moved.
        """
        if os.name == "posix":
            with contextlib.suppress(OSError):
                shutil.copymode(target, staged)
        os.replace(staged, target)


replace_file = ReplaceFile()
