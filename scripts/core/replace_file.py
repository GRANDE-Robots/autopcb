"""replace_file.py: put a finished temporary file in the place of a user's file.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import contextlib
import os
import shutil
import time
from pathlib import Path


class ReplaceFile:
    """Replaces a file in one step and keeps who may read and write it."""

    WAITS_S = (0.05, 0.2, 0.5, 1.0)

    def __call__(self, staged: Path, target: Path, *, patient: bool = False) -> None:
        """Move ``staged`` over ``target``.

        A new temporary file is private to its owner. It first gets the permissions of
        the file it replaces, unless the drive sets the permissions itself and refuses.

        Inputs:
            staged: Finished file in the target's folder.
            target: File to replace; it may be missing.
            patient: Try again after each of ``WAITS_S`` when Windows refuses the move
                because another program reads the target. This is for files that only
                AutoPCB writes: a file of the user could change during the wait.
        Outputs:
            None. Raises OSError when the file cannot be moved.
        """
        if os.name == "posix":
            with contextlib.suppress(OSError):
                shutil.copymode(target, staged)
        for wait in self.WAITS_S if patient and os.name == "nt" else ():
            try:
                return os.replace(staged, target)
            except PermissionError:
                time.sleep(wait)
        os.replace(staged, target)


replace_file = ReplaceFile()
