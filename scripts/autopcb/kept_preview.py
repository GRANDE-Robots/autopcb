"""kept_preview.py: find the routing preview that an earlier run left for a board.

A closed window, a lost connection or a restart ends the program, not the preview: its
record stays among the results. Judging a record needs KiCad's Python, finding those
that are worth it does not.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import contextlib
from datetime import datetime, timezone
import json
import re
from typing import Iterator

from core.export_helpers import sha
from core.paths import ProjectStorage
from core.project import ProjectPaths


class KeptPreview:
    """The newest preview that still fits the saved files and can be compared."""

    def __init__(self, paths: ProjectPaths, storage: ProjectStorage):
        """Name the project and the storage that holds the records of its runs."""
        self.paths, self.storage = paths, storage

    def records(self) -> Iterator[tuple[dict, float]]:
        """The runs that improved the board as it is saved now, the newest first.

        Outputs:
            The record of each and when it was written, in seconds since 1970. A file
            that is no such record is passed over.
        """
        if not self.paths.board.is_file():
            return
        times = {
            path: path.stat().st_mtime
            for path in (self.storage.results / "autoroute").glob("*.json")
            if re.fullmatch("[0-9a-f]{32}", path.stem)
        }
        name, board = self.paths.board.name, sha(self.paths.board)
        for path in sorted(times, key=times.get, reverse=True):
            with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
                state = json.loads(path.read_text(encoding="utf-8"))
                fits = state["checkpoint"]["inputs"][name] == board
                if fits and state["best_preview_opens"] < state["saved_board_opens"]:
                    yield state, times[path]

    def _status(self, run_id: str) -> dict:
        """What the router says about a run; its code is loaded only when one is found."""
        from pcb.net_routing.run_status import read_status

        return read_status(self.paths.root, run_id)

    def __call__(self) -> dict | None:
        """The preview to offer again, or None; only in KiCad's Python.

        Outputs:
            Its run ID, status, open connections of the saved board and the preview,
            whether its parts stayed in place, and when it was written. A run that is
            still going on in another process is left to that one.
        """
        for state, written in self.records():
            with contextlib.suppress(OSError, RuntimeError, ValueError):
                status = self._status(state["run_id"])
                if status["resume_action"] != "resume" or status["status"] == "running":
                    continue
                return {
                    "run_id": state["run_id"],
                    "status": status["status"],
                    "saved_board_opens": state["saved_board_opens"],
                    "best_preview_opens": state["best_preview_opens"],
                    "keep_placement": state.get("keep_placement", True),
                    "ended_at": datetime.fromtimestamp(
                        written, timezone.utc
                    ).isoformat(),
                }
        return None
