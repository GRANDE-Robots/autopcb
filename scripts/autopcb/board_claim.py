"""board_claim.py: which desktop window shows a board, and how to call it to the front.

A window keeps a lock file for its board in the user's cache folder. A later start asks
for the window with a second file beside the lock, which the window sees and deletes.
Only Qt's core is needed, so that the installers go without its network part.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import contextlib
import ctypes
import hashlib
import os
import sys
from pathlib import Path
from typing import Callable

from PySide6.QtCore import (
    QCoreApplication,
    QElapsedTimer,
    QFileSystemWatcher,
    QLockFile,
    QStandardPaths,
    QThread,
)


class BoardClaim:
    """Holds the claim of one window on the board that it shows."""

    ANSWER_MS = 2000
    # Windows lets a program come to the front only if the one in front allows it.
    ANY_PROGRAM = -1

    def __init__(self, called: Callable[[], None]) -> None:
        """Watch for calls; no board is claimed yet.

        Inputs:
            called: Brings the window to the front.
        """
        self.called = called
        self.lock = self.call = self.project = None
        folder = self._folder()
        # Without the folder the window works, but no later start can call it.
        with contextlib.suppress(OSError):
            folder.mkdir(parents=True, exist_ok=True)
        self.watch = QFileSystemWatcher([str(folder)])
        self.watch.directoryChanged.connect(self._answer)

    @staticmethod
    def _folder() -> Path:
        """The folder of the lock files, which belongs to this user."""
        cache = QStandardPaths.StandardLocation.GenericCacheLocation
        return Path(QStandardPaths.writableLocation(cache), "AutoPCB", "windows")

    @classmethod
    def _files(cls, project: Path) -> tuple[QLockFile, Path]:
        """The lock of a project and the file that calls its window.

        Inputs:
            project: Any KiCad file of the project; its files differ only in the suffix.
        """
        name = os.path.normcase(project.resolve().with_suffix(""))
        file = cls._folder() / hashlib.sha256(name.encode()).hexdigest()[:32]
        lock = QLockFile(str(file.with_suffix(".lock")))
        # Only the end of its program, not age, makes a lock void.
        lock.setStaleLockTime(0)
        return lock, file.with_suffix(".call")

    def __call__(self, project: Path) -> None:
        """Claim the board of a project instead of the one before.

        A board that another window shows stays with that window until it closes.

        Inputs:
            project: KiCad file, or a folder when the window shows no board.
        """
        if self.lock:
            self.lock.unlock()
        self.lock = self.call = self.project = None
        if project.is_file():
            self.project = project
            lock, call = self._files(project)
            if lock.tryLock(0):
                self.lock, self.call = lock, call

    def _answer(self, _folder: str) -> None:
        """Bring the window to the front when a later start called for its board.

        Before that, claim the board if the window that had it has closed.
        """
        if self.project and not self.lock:
            self(self.project)
        if self.call and self.call.exists():
            self.call.unlink(missing_ok=True)
            self.called()

    @classmethod
    def show_other(cls, project: Path) -> bool:
        """Call the window that shows a board already.

        Inputs:
            project: KiCad file of the board.
        Outputs:
            Whether such a window answered within ``ANSWER_MS``.
        """
        lock, call = cls._files(project)
        if not cls._folder().is_dir() or lock.tryLock(0):
            return False
        if sys.platform == "win32":
            ctypes.windll.user32.AllowSetForegroundWindow(cls.ANY_PROGRAM)
        try:
            call.touch()
        except OSError:
            return False
        waited = QElapsedTimer()
        waited.start()
        while call.exists() and not waited.hasExpired(cls.ANSWER_MS):
            QCoreApplication.processEvents()
            QThread.msleep(20)
        unanswered = call.exists()
        call.unlink(missing_ok=True)
        return not unanswered
