"""undo_apply.py: put the board from before the last Apply back, as safely as Apply saves one.

It works only on the exact board that Apply wrote, so nothing drawn since is lost. The
checks of an improvement are left out, because the board that comes back was the user's.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from core.project import native_path

import hashlib
import json
import os
from pathlib import Path

from core.paths import results_path
from core.pcb_io import BoardSaveGuard
from pcb.net_routing.apply_history import ApplyHistory
from pcb.net_routing.native import Snapshot, sha
from pcb.net_routing.run_store import _exclusive, _save
from pcb.net_routing.working_save import WorkingSave
from pcb.open_editor import OpenEditor


class UndoApply:
    """Takes the last Apply of a project back; called again, the one before it."""

    @staticmethod
    def _restore_run(record: Path, step: dict) -> str | None:
        """Give a run the record back that it had before the Apply, with its time.

        Its preview fits the saved board again then, so the Apply can be repeated. A run
        that has found another board since keeps its record, which names that board.

        Inputs:
            record: The run's record.
            step: The Apply that was undone.
        Outputs:
            None, or why the record could not follow the saved board.
        """
        try:
            state = json.loads(record.read_text(encoding="utf-8"))
            if state["checkpoint"]["candidate_sha256"] == step["after_sha256"]:
                _save(record, step["run"])
                os.utime(record, (step["run_written_s"],) * 2)
        except (OSError, ValueError, KeyError, TypeError) as error:
            # The board is back, so this must not read as a failed undo.
            return (
                "The record of this run could not be updated: "
                f"{getattr(error, 'strerror', None) or error}. "
                "To route again, start a new preview."
            )
        return None

    def __call__(self, project: Path, copy: str | None = None) -> dict:
        """Replace the saved board with the one from before the Apply that wrote it.

        Inputs:
            project: Project directory.
            copy: File name of the copy that this Apply kept, to undo no other one; None
                for the last Apply.
        Outputs:
            A dictionary with status undone, the ``run_id`` and the time ``applied_at``
            of the Apply, the copy that was ``restored``, and as after an Apply the
            ``preimage``, ``shown_in_kicad`` and ``record_error``. Raises OSError or
            RuntimeError when the board is not the one that Apply wrote, a job or KiCad
            holds it, or it cannot be saved.
        """
        board = native_path(project.resolve(), ".kicad_pcb")
        runs = results_path(project, "autoroute")
        history = ApplyHistory(runs / "preimages")
        if not history.folder.is_dir():
            raise RuntimeError(history.refusal(sha(board)))
        with _exclusive(runs / "active.lock"):
            with Snapshot(board) as snapshot:
                saved = hashlib.sha256(snapshot.original).hexdigest()
                step = history.last(saved)
                if step is None:
                    raise RuntimeError(history.refusal(saved))
                if copy not in (None, step["copy"].name):
                    raise RuntimeError(
                        "The saved board is no longer the one that this Apply wrote. "
                        "Load the saved board again to see it."
                    )
                before = history.board_before(step)
                editor = WorkingSave._open_editor(
                    board, snapshot.board_path, OpenEditor.BEFORE_UNDO
                )
                guard = BoardSaveGuard(
                    board,
                    tuple(snapshot.fingerprints.items()),
                    editor.verify_unchanged if editor else None,
                )
                kept = history.keep(
                    "undo",
                    board.name,
                    snapshot.original,
                    before,
                    run_id=step["run_id"],
                )
            WorkingSave.replace_board(guard, before, kept)
            record_error = self._restore_run(runs / f"{step['run_id']}.json", step)
            return {
                "status": "undone",
                "run_id": step["run_id"],
                "applied_at": step["time"],
                "restored": str(step["copy"]),
                "preimage": str(kept),
                "shown_in_kicad": None if editor is None else editor.show(),
                "record_error": record_error,
            }


undo_apply = UndoApply()
