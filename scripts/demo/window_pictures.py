#!/usr/bin/env python3
"""window_pictures.py: use the real desktop window on a project and photograph each step.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QProcess
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton

from autopcb.desktop import Desktop, DesktopLauncher


class WindowPictures:
    """Presses the buttons of the desktop window as a user would."""

    VERIFY = 3

    def __init__(self, application: QApplication, project: Path, output: Path):
        """Open the project in a new window.

        Inputs:
            application: Qt application.
            project: KiCad file of a project whose parts are placed. Its board is changed.
            output: Folder for the pictures.
        """
        output.mkdir(parents=True, exist_ok=True)
        DesktopLauncher.dress(application)
        self.application, self.output = application, output
        self.window = Desktop(project, None, None, workspace=output)
        self.window.show()
        self._wait()

    def _wait(self, picture: str = "") -> None:
        """Let the window work until its job, and the next one that it brings, has ended.

        Inputs:
            picture: Name of the picture to take once a running preview has drawn a better
                board than the saved one, or an empty text.
        """
        window, idle = self.window, QProcess.ProcessState.NotRunning
        while window.process.state() != idle:
            QTest.qWait(50)
            if picture and window.latest and window.viewer.state() == idle:
                if window.shown_opens < window.latest["saved_opens"]:
                    self.save(picture)
                    picture = ""

    def save(self, name: str) -> None:
        """Write a picture of the window."""
        self.application.processEvents()
        self.window.grab().save(str(self.output / f"{name}.png"))

    def press(self, text: str, picture: str = "") -> None:
        """Press the button with this text, agree to its question and wait for its job.

        Inputs:
            text: Text of the button.
            picture: Picture to take of a running preview, as for ``_wait``.
        """
        button = next(
            button
            for button in self.window.findChildren(QPushButton)
            if button.text() == text
        )
        agree = QMessageBox.StandardButton.Save
        with patch.object(QMessageBox, "question", return_value=agree):
            button.click()
            self._wait(picture)

    def __call__(self) -> None:
        """Route, apply and verify the board, with a picture of each step."""
        self.save("opened")
        self.press("Preview routing", "routing")
        self.save("preview")
        self.press("Apply preview")
        self.window.tabs.setCurrentIndex(self.VERIFY)
        self.press("Run independent verification")
        self.save("verified")
        self.window.close()


class PicturesCommand:
    """The command line of the window pictures."""

    def __call__(self, argv: list[str] | None = None) -> int:
        """Photograph the window while it works on a project."""
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("project", type=Path, help="KiCad project that is changed")
        parser.add_argument("output", type=Path, help="folder for the pictures")
        args = parser.parse_args(argv)
        # Two pixels for each point of the window. Qt reads both when it starts.
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        os.environ.setdefault("QT_SCALE_FACTOR", "2")
        application = QApplication.instance() or QApplication(["autopcb-demo"])
        WindowPictures(application, args.project.resolve(), args.output.resolve())()
        return 0


if __name__ == "__main__":
    raise SystemExit(PicturesCommand()())
