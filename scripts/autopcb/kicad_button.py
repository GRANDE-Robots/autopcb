"""kicad_button.py: the AutoPCB button in the toolbar of KiCad's PCB editor.

KiCad shows a button for each folder below its plugins folder whose ``plugin.json``
names an action. The button starts the desktop, which asks KiCad for the open board.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import json
import os
import shlex
import sys
from pathlib import Path

from PySide6.QtCore import QSize, QStandardPaths
from PySide6.QtGui import QIcon

from autopcb.native import own_command


class KiCadButton:
    """Adds AutoPCB to KiCad's PCB editor and takes it out again."""

    VERSION = "10.0"
    ICONS = {f"icon-{size}.png": size for size in (24, 48)}

    def __init__(self, icon: QIcon, workspace: Path) -> None:
        """Describe the button's folder; nothing is written yet.

        Inputs:
            icon: The picture on the button.
            workspace: Workspace folder for the boards that the button opens.
        """
        linux = sys.platform.startswith("linux")
        place = QStandardPaths.StandardLocation
        documents = os.environ.get(
            "KICAD_DOCUMENTS_HOME"
        ) or QStandardPaths.writableLocation(
            place.GenericDataLocation if linux else place.DocumentsLocation
        )
        self.icon, self.workspace = icon, workspace.resolve()
        self.folder = Path(
            documents,
            "kicad" if linux else "KiCad",
            self.VERSION,
            "plugins",
            "autopcb",
        )
        self.launcher = "autopcb.cmd" if os.name == "nt" else "autopcb.sh"

    @property
    def shown(self) -> bool:
        """Whether KiCad has the button."""
        return (self.folder / "plugin.json").is_file()

    @property
    def _plugin(self) -> dict:
        """The description of the button that KiCad reads."""
        return {
            "$schema": "https://go.kicad.org/api/schemas/v1",
            "identifier": "org.granderobots.autopcb",
            "name": "AutoPCB",
            "description": "Route the open connections of a board",
            "runtime": {"type": "exec"},
            "actions": [
                {
                    "identifier": "open-board",
                    "name": "Open in AutoPCB",
                    "description": "Open this board in AutoPCB to route it",
                    "show-button": True,
                    "scopes": ["pcb"],
                    "entrypoint": self.launcher,
                    "icons-light": list(self.ICONS),
                    "icons-dark": list(self.ICONS),
                }
            ],
        }

    def _script(self) -> str:
        """The program that KiCad starts for the button.

        KiCad keeps the output of a plugin until it ends, so the desktop writes none.
        On Windows it hides the first window of a plugin, which ``start`` takes back.
        """
        workspace = ("--workspace", str(self.workspace))
        command = [*own_command(), *workspace, "desktop", "--from-kicad"]
        sources = str(Path(__file__).resolve().parents[1])
        if os.name == "nt":
            words = " ".join(f'"{word}"' for word in command)
            return (
                "@echo off\nchcp 65001 >nul\n"
                f'set "PYTHONPATH={sources}"\nstart "" {words}\n'
            ).replace("%", "%%")
        return (
            f"#!/bin/sh\nPYTHONPATH={shlex.quote(sources)} "
            f"exec {shlex.join(command)} >/dev/null 2>&1\n"
        )

    def add(self) -> None:
        """Write the button's folder, or bring an older one up to date.

        Outputs:
            Raises OSError when KiCad 10 has no plugins folder yet or it is protected.
        """
        if not self.folder.parent.is_dir():
            raise FileNotFoundError(
                f"KiCad has no folder {self.folder.parent}. Start KiCad 10 once, then "
                "add the button."
            )
        self.folder.mkdir(exist_ok=True)
        for name, size in self.ICONS.items():
            self.icon.pixmap(QSize(size, size), 1.0).save(str(self.folder / name))
        launcher = self.folder / self.launcher
        launcher.write_bytes(self._script().replace("\n", os.linesep).encode())
        launcher.chmod(0o755)
        (self.folder / "plugin.json").write_text(
            json.dumps(self._plugin, indent=2), encoding="utf-8"
        )

    def remove(self) -> None:
        """Delete the button's folder, unless it holds files of someone else."""
        for name in ("plugin.json", self.launcher, *self.ICONS):
            (self.folder / name).unlink(missing_ok=True)
        self.folder.rmdir()
