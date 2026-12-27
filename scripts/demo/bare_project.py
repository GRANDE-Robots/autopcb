"""bare_project.py: copy a KiCad project and take the tracks off the copy's board.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from pathlib import Path
import shutil

from core.kicad_sexpr import Form, parse
from core.project import ProjectPaths


class BareProject:
    """A copy of a placed project that has only the tracks of some nets, all locked."""

    TRACKS = ("segment", "arc", "via")

    def __init__(self, source: Path, folder: Path, keep: frozenset[str]):
        """Copy a project.

        Inputs:
            source: KiCad file of the project.
            folder: New folder for the copy of the project's folder, without the lock files
                of an open KiCad editor.
            keep: Names of the nets that keep their tracks.
        Outputs:
            None. Raises FileExistsError when the folder exists, and ValueError for a net
            that has no track.
        """
        ignore = shutil.ignore_patterns("~*.lck")
        shutil.copytree(source.parent, folder, ignore=ignore)
        self.project = ProjectPaths(folder / source.name)
        text = self.project.board.read_text(encoding="utf-8")
        board, kept = parse(text), {}
        # Before KiCad 10 a track has the number of its net, and a table has the names.
        names = {
            number.value: name.value
            for _, number, name in (net.atoms() for net in board.children("net"))
        }
        for form in reversed(board.children()):
            net = self._net(form)
            net = names.get(net, net)
            if form.name in self.TRACKS and net in keep:
                kept[net] = kept.get(net, 0) + 1
                at = form.children("width" if form.name != "via" else "drill")[0].end
                if not form.children("locked"):
                    text = text[:at] + "\n\t\t(locked yes)" + text[at:]
            elif form.name in self.TRACKS or self._teardrop(form):
                text = text[: form.start].rstrip("\t") + text[form.end :].lstrip("\r\n")
        if missing := keep - kept.keys():
            raise ValueError(f"No tracks on the net {', '.join(sorted(missing))}")
        self.project.board.write_text(text, encoding="utf-8", newline="\n")

    @staticmethod
    def _net(form: Form) -> str:
        """The name or number of a track's net, or an empty text."""
        return next((net.atoms()[-1].value for net in form.children("net")), "")

    @staticmethod
    def _teardrop(form: Form) -> bool:
        """Whether a form is the teardrop of a track."""
        return form.name == "zone" and any(
            attribute.children("teardrop") for attribute in form.children("attr")
        )

    def locked(self) -> set[str]:
        """The text of every locked track on the copy's board."""
        text = self.project.board.read_text(encoding="utf-8")
        return {
            " ".join(text[form.start : form.end].split())
            for form in parse(text).children()
            if form.name in self.TRACKS and form.children("locked")
        }
