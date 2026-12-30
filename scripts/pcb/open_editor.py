"""open_editor.py: save a board that is open in KiCad, and let KiCad load it again.

The file may be replaced only while the editor holds exactly what the file says.
Otherwise a reload would lose the user's edits, or their next save the new routing.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import re
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Callable

from core.kicad_editor import EditorBusy, EditorError, OpenBoard, open_boards
from core.kicad_sexpr import Form, parse
from pcb.net_routing.isolation import run_native


class UnsavedEdits(RuntimeError):
    """The board in KiCad differs from its file."""


class BoardContent:
    """Reads the parts of a board text, to compare what the editor holds with a file.

    Left out are zone fills and whether a zone is filled, the marks of the program that
    wrote the text, the project's text variables, which KiCad's Python copies into a
    board it saves, and the items' IDs, because KiCad gives a part's fields new ones
    when the user takes a move back. Of a 3D model's file only the name without its
    ending counts, because KiCad puts STEP models in place of WRL ones in every board
    it opens.
    """

    OTHER = frozenset(
        ("version", "generator", "generator_version", "filled_polygon", "uuid")
    )
    VARIABLE = "property"
    MODEL = re.compile(r'(?<=\(model ")(?:[^"]*/)?([^"/]*)\.\w+(?=")')

    def _values(self, form: Form) -> tuple:
        """The words and nested expressions that count of an expression."""
        zone_fill = form.name == "fill" and any(form.children())
        return tuple(
            self._values(item) if isinstance(item, Form) else item.value
            for item in form.items
            if not (
                item.name in self.OTHER
                if isinstance(item, Form)
                else zone_fill and item.value == "yes"
            )
        )

    def __call__(self, text: str) -> Counter[tuple]:
        """Count the parts of a board text by their values, in any order.

        Inputs:
            text: A board as KiCad writes it.
        """
        return Counter(
            self._values(form)
            for form in parse(self.MODEL.sub(r"\1", text)).children()
            if form.name not in self.OTHER and form.name != self.VARIABLE
        )

    @staticmethod
    def of_file(path: Path) -> Counter[tuple]:
        """The parts of a board file once KiCad has loaded and written it.

        The editor writes the same board in the same words. The file stays as it is.
        """
        import pcbnew

        with tempfile.TemporaryDirectory(prefix="autopcb-content-") as folder:
            written = Path(folder) / path.name
            pcbnew.SaveBoard(str(written), pcbnew.LoadBoard(str(path)))
            return board_content(written.read_text(encoding="utf-8"))

    @staticmethod
    def first_difference(one: Counter[tuple], other: Counter[tuple]) -> str:
        """Name a part that only one of two boards has, or nothing when both are equal."""
        for part in (*(one - other), *(other - one)):
            reference = next(
                (item[2] for item in part if item[:2] == ("property", "Reference")), ""
            )
            return f"{part[0]} {reference}".strip()
        return ""


class OpenEditor:
    """The KiCad window that has the board to be saved open."""

    WAIT_S, PAUSE_S = 30, 1
    # What the user can do about changes that only KiCad has, before Apply and Undo.
    BEFORE_APPLY = (
        "Save the board there once and start a new preview, or drop your own changes "
        "with File > Revert and try again."
    )
    BEFORE_UNDO = (
        "Undo would lose them. If you do not need them, choose File > Revert there and "
        "try again. If you do, save the board there; the Apply then stays."
    )

    def __init__(self, board: OpenBoard, wait_s: float = WAIT_S) -> None:
        """Watch one open board; ``verify_saved`` must be the first check.

        Inputs:
            board: The board as KiCad's API reports it.
            wait_s: How long to wait while KiCad is busy.
        """
        self._board, self._text, self._wait_s = board, "", wait_s
        self._advice = self.BEFORE_APPLY

    @classmethod
    def holding(cls, path: Path) -> OpenEditor | None:
        """The window that has a board file open, or None when no KiCad reports it.

        Outputs:
            Raises RuntimeError when two windows have it open, because saving in the
            other one would put the old board back.
        """
        found = open_boards(path)
        if len(found) > 1:
            raise RuntimeError(
                "The board is open in two KiCad windows. Close one and try again."
            )
        return cls(found[0]) if found else None

    @classmethod
    def refuse_unsaved(cls, board: Path, copy: Path) -> None:
        """Raise UnsavedEdits when KiCad shows the board with changes its file lacks.

        Routing works on the file, so no preview of it could be applied. A window that
        is busy or does not answer passes, because Apply asks again.

        Inputs:
            board: The saved board file.
            copy: A copy of it.
        """
        for item in open_boards(board):
            try:
                cls(item, wait_s=0).verify_saved(copy)
            except UnsavedEdits:
                raise
            except RuntimeError:
                continue

    def _when_idle(self, step: Callable):
        """Repeat a step while the user is in the middle of an operation in KiCad.

        Outputs:
            What the step returns. Raises RuntimeError when KiCad stays busy, no longer
            has the board or does not answer.
        """
        end = time.monotonic() + self._wait_s
        while True:
            try:
                self._board.verify_idle()
                return step()
            except EditorBusy as error:
                if time.monotonic() >= end:
                    raise RuntimeError(
                        "KiCad is in the middle of an operation. Finish it there, or "
                        "press Esc, and try again."
                    ) from error
                time.sleep(self.PAUSE_S)
            except (EditorError, OSError) as error:
                raise RuntimeError(
                    f"KiCad closed the board or does not answer ({error}). Try again."
                ) from error

    def verify_saved(self, path: Path, advice: str = BEFORE_APPLY) -> None:
        """Refuse a board with edits in KiCad that its file does not have.

        Inputs:
            path: A copy of the saved board file.
            advice: What the user can do about such edits, now and at later checks.
        Outputs:
            Raises UnsavedEdits with the first part that differs.
        """
        self._advice = advice
        self._text = self._when_idle(self._board.text)
        difference = board_content.first_difference(
            board_content(self._text), run_native(BoardContent.of_file, path)
        )
        if difference:
            raise UnsavedEdits(
                f"The board in KiCad has changes that are not saved ({difference}). "
                "KiCad makes some itself when it opens a board of an older version. "
                f"{advice}"
            )

    def verify_unchanged(self) -> None:
        """Raise RuntimeError when the board was edited or opened in a second window.

        Only what happened after ``verify_saved`` counts.
        """
        self.holding(self._board.path)
        if self._when_idle(self._board.text) != self._text:
            raise RuntimeError(
                f"The board was changed in KiCad during the check. {self._advice}"
            )

    def _reload(self) -> None:
        """Load the file again. Raises EditorError when the board was edited before."""
        if self._board.text() != self._text:
            raise EditorError("The board was changed in KiCad")
        self._board.reload()

    def show(self) -> bool:
        """Let KiCad load the board that was just saved.

        Outputs:
            Whether the window left the old board. If not, the user has to choose File >
            Revert in KiCad.
        """
        try:
            self._when_idle(self._reload)
            return self._board.text() != self._text
        except (OSError, RuntimeError):
            return False


board_content = BoardContent()
