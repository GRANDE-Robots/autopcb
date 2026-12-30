"""run_store.py: the files of a routing run: its ID, its state and the lock of the
results folder.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import json
import math
import os
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from core.replace_file import replace_file


class RunLock:
    """Takes the OS lock that lets one AutoPCB routing run own a results folder."""

    @staticmethod
    def acquire(acquire, *, wait_seconds: float, progress=None) -> None:
        """Retry a busy OS lock briefly; never proceed without ownership."""
        if (
            not callable(acquire)
            or isinstance(wait_seconds, bool)
            or not isinstance(wait_seconds, (int, float))
            or not math.isfinite(wait_seconds)
            or wait_seconds < 0
            or (progress is not None and not callable(progress))
        ):
            raise ValueError("Invalid lock acquisition or wait time")
        deadline = time.monotonic() + wait_seconds
        announced = False
        while True:
            try:
                acquire()
                return
            except OSError as error:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise RuntimeError("Another AutoPCB run is active") from error
                if progress and not announced:
                    progress("Waiting for another AutoPCB transaction to finish")
                    announced = True
                time.sleep(min(0.25, remaining))

    @staticmethod
    def _open(path: Path):
        """Open the lock file; the first run of a project makes the folder that holds it."""
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            return path.open("a+b")
        except OSError as error:
            raise OSError(
                f"AutoPCB cannot write in {path.parent}: {error.strerror}. "
                "Make the folder writable and try again."
            ) from error

    @contextmanager
    def __call__(self, path: Path, *, wait_seconds: float = 0, progress=None):
        """Use an OS-owned lock that is released even when the process is killed."""
        with self._open(path) as handle:
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            if os.name == "nt":
                import msvcrt

                RunLock.acquire(
                    lambda: msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1),
                    wait_seconds=wait_seconds,
                    progress=progress,
                )
            else:
                import fcntl

                RunLock.acquire(
                    lambda: fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB),
                    wait_seconds=wait_seconds,
                    progress=progress,
                )
            try:
                yield
            finally:
                if os.name == "nt":
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle, fcntl.LOCK_UN)


_exclusive = RunLock()


class RunState:
    """Writes a run's state file and keeps the last committed state when a run fails."""

    def __call__(self, path: Path, state: dict) -> None:
        """Atomically replace the state file with the state as compact JSON.

        Inputs:
            path: State file.
            state: JSON-serializable run state; non-finite numbers raise ValueError.
        Outputs:
            None. The first save makes the folder. The new content is flushed to disk
            before it replaces the file, and the temporary file is removed if anything
            fails.
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        encoded = json.dumps(state, separators=(",", ":"), allow_nan=False).encode(
            "utf-8"
        )
        with tempfile.NamedTemporaryFile(
            dir=path.parent, prefix=".autoroute-", suffix=".tmp", delete=False
        ) as stream:
            temp = Path(stream.name)
            try:
                stream.write(encoded)
                stream.flush()
                os.fsync(stream.fileno())
            except BaseException:
                temp.unlink(missing_ok=True)
                raise
        try:
            replace_file(temp, path, patient=True)
        finally:
            temp.unlink(missing_ok=True)

    @staticmethod
    @contextmanager
    def record_failures(path: Path, state: dict):
        """Record a failed or interrupted run on its last committed state.

        Inputs:
            path: State file of the run.
            state: In-memory state, used when no file was committed yet.
        Outputs:
            A context manager. On any exception it saves status interrupted (Ctrl-C),
            resource_blocked (MemoryError) or failed with the failure text, keeps any
            resource limits, and re-raises.
        """
        try:
            yield
        except BaseException as error:
            # Retain the last atomically committed queue and candidate. In-memory
            # work from an interrupted round was never accepted.
            committed = (
                json.loads(path.read_text(encoding="utf-8"))
                if path.is_file()
                else state
            )
            committed["status"] = (
                "interrupted"
                if isinstance(error, KeyboardInterrupt)
                else "resource_blocked"
                if isinstance(error, MemoryError)
                else "failed"
            )
            committed["failure"] = str(error) or type(error).__name__
            if state.get("resource_limits") is not None:
                committed["resource_limits"] = state["resource_limits"]
            _save(path, committed)
            raise


_save = RunState()


class RunId:
    """Validates run IDs."""

    def __call__(self, value: str) -> str:
        """Return the run ID; raise ValueError unless it is 32 lowercase hexadecimal
        characters."""
        if (
            not isinstance(value, str)
            or len(value) != 32
            or any(c not in "0123456789abcdef" for c in value)
        ):
            raise ValueError("Run ID must be 32 lowercase hexadecimal characters")
        return value


_run_id = RunId()
