"""apply_history.py: keep every board that Apply or Undo replaces, find the way back,
and say why one of them could not be written.

A replacement is written down before it is done: a copy of the board before, and beside
it a record of what the board was and becomes. A power loss in between leaves a record of
a replacement that did not happen, which fits no saved board and so does no harm.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import contextlib
from datetime import datetime, timezone
import errno
import hashlib
import json
import os
from pathlib import Path
import time
from typing import Iterator


class WriteFailure:
    """Why Apply or Undo could not write a file, told with what to do about it."""

    FULL = (errno.ENOSPC, errno.EDQUOT)
    PROTECTED = (errno.EACCES, errno.EPERM, errno.EROFS)

    def __call__(
        self, number: int, what: str, changed: bool = False, place: str = "folder"
    ) -> str | None:
        """The message for a full disk or a write protection.

        Inputs:
            number: ``errno`` of the write that failed.
            what: What AutoPCB could not do, without a full stop.
            changed: Whether the saved board was changed all the same.
            place: What is write-protected, ``folder`` or ``file``.
        Outputs:
            The message, or None when the number stands for another reason.
        """
        if number in self.FULL:
            cause, advice = "the disk is full", "Free some space"
        elif number in self.PROTECTED:
            cause, advice = f"the {place} is write-protected", "Make it writable"
        else:
            return None
        board, then = "The board was not changed", "try again"
        if changed:
            # Trying again would apply or undo a second time.
            board, then = (
                "The saved board has changed",
                "load the board again and check it",
            )
        return f"{what}, because {cause}. {board}. {advice}, then {then}."


write_failure = WriteFailure()


class ApplyHistory:
    """The replaced boards of one project, each found by what its board became.

    The records name no folder, so they stay true when the project is moved together with
    its results.
    """

    SCHEMA = 1

    def __init__(self, folder: Path) -> None:
        """Use the ``preimages`` folder of a project's routing results."""
        self.folder = folder

    @staticmethod
    def _write(path: Path, content: bytes) -> None:
        """Write a new file through to the disk, or leave none."""
        stream = path.open("xb")
        try:
            with stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            if path.read_bytes() != content:
                raise RuntimeError(f"The recovery copy did not verify: {path}")
        except BaseException:
            path.unlink(missing_ok=True)
            raise

    def keep(
        self,
        action: str,
        board: str,
        before: bytes,
        after: bytes,
        *,
        run_id: str,
        run: dict | None = None,
        run_written_s: float | None = None,
    ) -> Path:
        """Write down a replacement that is about to be done.

        Only the holder of the project's routing lock may call this.

        Inputs:
            action: ``apply`` or ``undo``.
            board: File name of the board.
            before, after: The saved board and the one that takes its place.
            run_id: The routing run whose preview is applied or taken back.
            run: That run's record as it is before an apply.
            run_written_s: When that record was written, in seconds since 1970.
        Outputs:
            The copy of the board before. Raises OSError, and leaves neither file, when
            one of them cannot be written whole.
        """
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            while True:
                now = datetime.now(timezone.utc)
                copy = self.folder / f"{now:%Y%m%dT%H%M%SZ}-{board}"
                if not copy.exists():
                    break
                # The name has whole seconds, and an undo can be faster than that.
                time.sleep(0.1)
            record = {
                "schema": self.SCHEMA,
                "action": action,
                "time": now.isoformat(),
                "run_id": run_id,
                "before_sha256": hashlib.sha256(before).hexdigest(),
                "after_sha256": hashlib.sha256(after).hexdigest(),
                "run": run,
                "run_written_s": run_written_s,
            }
            self._write(copy, before)
            try:
                text = json.dumps(record, separators=(",", ":"), allow_nan=False)
                self._write(copy.with_suffix(".json"), text.encode())
            except BaseException:
                copy.unlink(missing_ok=True)
                raise
        except OSError as error:
            what = f"AutoPCB cannot keep a copy of the board in {self.folder}"
            raise OSError(
                write_failure(error.errno, what)
                or f"{what}: {error.strerror}. The board was not changed."
            ) from error
        return copy

    def _steps(self) -> Iterator[dict]:
        """The records with their ``copy``, the newest first.

        A file that is no such record is passed over; older versions kept only copies.
        """
        for path in sorted(self.folder.glob("[0-9]*T[0-9]*Z-*.json"), reverse=True):
            with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
                step = json.loads(path.read_text(encoding="utf-8"))
                if step["schema"] == self.SCHEMA:
                    yield {**step, "copy": path.with_suffix(".kicad_pcb")}

    def last(self, board_sha256: str) -> dict | None:
        """The Apply that wrote the board with this hash, or None.

        Outputs:
            Its ``copy`` of the board before, ``time``, ``run_id``, both hashes, and the
            ``run``'s record as it was before with the time ``run_written_s``.
        """
        for step in self._steps():
            if step["action"] == "apply" and step["after_sha256"] == board_sha256:
                return step
        return None

    def refusal(self, board_sha256: str) -> str:
        """Why no Apply can be undone on the board with this hash, and what to do."""
        steps = list(self._steps())
        if any(step["before_sha256"] == board_sha256 for step in steps):
            return (
                "There is nothing more to undo. No Apply wrote the board as it is "
                "saved now."
            )
        for step in steps:
            if step["action"] == "apply":
                return (
                    "The board was changed after the last Apply, so nothing was undone. "
                    f"The board from before that Apply is kept as {step['copy']}"
                )
        return (
            f"There is no record of an Apply to this board in {self.folder}, so nothing "
            "was undone. The records of a project that was moved or renamed stay in the "
            "folder of its old place."
        )

    @staticmethod
    def board_before(step: dict) -> bytes:
        """The board that an Apply replaced.

        Inputs:
            step: The record from ``last``.
        Outputs:
            The content of its copy. Raises RuntimeError when that is not the board
            which was replaced.
        """
        copy = step["copy"]
        content = copy.read_bytes() if copy.is_file() else b""
        if hashlib.sha256(content).hexdigest() != step["before_sha256"]:
            raise RuntimeError(
                f"The copy {copy.name} is missing or was changed, so nothing was undone. "
                f"It belongs in {copy.parent}"
            )
        return content
