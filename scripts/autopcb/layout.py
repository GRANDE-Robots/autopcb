"""layout.py: preview, compare, apply and undo routing for one native project.

Previews run the existing autoroute command in KiCad's Python. A stored preview
is compared with the saved board, and saved only through the guarded publisher.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from contextlib import contextmanager, suppress
from dataclasses import dataclass
import errno
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tempfile
from uuid import uuid4

from autopcb.jobs import inspect, write_json
from autopcb.native import Native, engine_path
from autopcb.policy import RoutingPolicy
from autopcb.worker_modules import worker_modules
from core.export_helpers import sha
from core.paths import CACHE_ENV, ProjectStorage
from core.project import ENTRY_ENV, ProjectPaths
from pcb.net_routing.apply_history import write_failure


@dataclass(frozen=True)
class Budget:
    """The routing search budget shared by every arm of a comparison."""

    rounds: int
    seconds: int
    memory_gib: float

    def as_dict(self) -> dict:
        """The budget as report fields: rounds, seconds_per_batch and memory_gib."""
        return {
            "rounds": self.rounds,
            "seconds_per_batch": self.seconds,
            "memory_gib": self.memory_gib,
        }


class MachineBudget:
    """Router settings for the machine a preview runs on.

    ``standard`` searches with two worker processes. ``low`` searches with one,
    and gives each batch twice the seconds to make up for it. On the temperature
    sensor design its peak memory was 720 MiB, against 811 MiB with two.
    """

    PROFILES = {"standard": (2, 1), "low": (1, 2)}

    def __init__(self, name: str = "standard"):
        """Choose a profile by name; raises KeyError for an unknown name."""
        self.name = name
        self.workers, self.seconds_scale = self.PROFILES[name]


class RouterLog:
    """Passes on what a running router reports in its error output."""

    EVENTS = ("stage", "search", "step", "round")

    def __init__(self, path: Path, watch):
        """Follow a log from its start.

        Inputs:
            path: File that the router writes its error output to.
            watch: Called with each record whose event is one of ``EVENTS``.
        """
        self.stream, self.watch, self.rest = path.open("rb"), watch, b""

    def __call__(self) -> None:
        """Pass on the records that were completed since the last call."""
        *lines, self.rest = (self.rest + self.stream.read()).split(b"\n")
        for line in lines:
            record = None
            with suppress(ValueError):
                record = json.loads(line)
            if isinstance(record, dict) and record.get("event") in self.EVENTS:
                self.watch(record)

    def close(self) -> None:
        """Pass on the last records and close the log."""
        self()
        self.stream.close()


class SaveFailure:
    """What to tell when a full disk or a write protection stopped Apply or Undo.

    The job that replaces the board runs in KiCad's Python, which passes on only the
    words of its error, often those of the system.
    """

    # What Python says when no temporary folder takes even four bytes: a full disk.
    NO_TEMPORARY = "No usable temporary directory"

    def __init__(self, board: Path):
        """Remember the saved board, to tell afterwards whether it was changed."""
        self.board, self.saved = board, self._content(board)

    @staticmethod
    def _content(board: Path) -> str | None:
        """The hash of the saved board, or None without one."""
        return sha(board) if board.is_file() else None

    @staticmethod
    def _says(reason: str, numbers: tuple[int, ...], windows: int) -> bool:
        """Whether a reason names one of these system errors, by number or in words."""
        marks = [f"[WinError {windows}]"]
        for number in numbers:
            marks += [f"[Errno {number}]", os.strerror(number)]
        return any(mark in reason for mark in marks)

    def _protected(self) -> bool:
        """Whether the board's folder refuses a new file, which a save makes first.

        Only a try tells: Windows and a locked folder refuse what permissions allow.
        """
        probe = self.board.with_name(f".board-write-{uuid4().hex}.tmp")
        try:
            probe.touch(exist_ok=False)
        except OSError as error:
            return error.errno in write_failure.PROTECTED
        probe.unlink()
        return False

    def _locked(self, reason: str) -> bool:
        """Whether the system refused to put the new board in place of a locked one.

        Windows and macOS refuse that for a read-only or locked file; Linux only for
        an immutable one.
        """
        target = reason.partition(" -> ")[2]
        return self.board.name in target and not os.access(self.board, os.W_OK)

    def __call__(self, reason: str) -> str | None:
        """The words for the user.

        Inputs:
            reason: Why the job stopped.
        Outputs:
            The message, or None when the reason is to be passed on as it is.
        """
        denied = self._says(reason, write_failure.PROTECTED, 5)
        number, place = errno.EACCES, "folder"
        if self._says(reason, write_failure.FULL, 112) or self.NO_TEMPORARY in reason:
            number, what = errno.ENOSPC, "AutoPCB could not save"
        elif denied and self._protected():
            what = f"AutoPCB cannot save in {self.board.parent}"
        elif denied and self._locked(reason):
            what, place = f"AutoPCB cannot save {self.board}", "file"
        else:
            return None
        changed = self._content(self.board) != self.saved
        if changed:
            what = "AutoPCB could not finish"
        return write_failure(number, what, changed, place)


class Layout:
    """Routing preview, comparison and guarded apply for one native project."""

    def __init__(
        self,
        native: Native,
        project: ProjectPaths,
        storage: ProjectStorage | None = None,
    ):
        """Bind the toolchain, project and storage.

        Inputs:
            native: KiCad toolchain that runs the jobs.
            project: Native project to route.
            storage: Where the policy and results live; the project's own storage when None.
        """
        self.native, self.project = native, project
        self.storage = storage or ProjectStorage(project.root)

    @staticmethod
    def check_id(run_id: str) -> str:
        """Check the ID of a saved routing preview.

        Outputs:
            The ID unchanged. Raises ValueError unless it is 32 lowercase hexadecimal
            characters.
        """
        if not re.fullmatch("[0-9a-f]{32}", run_id):
            raise ValueError("Expected the 32-character ID of a saved routing preview")
        return run_id

    def _stored(self, run_id: str) -> str:
        """Check the ID of a routing preview of this project.

        Outputs:
            The ID unchanged. Raises ValueError when it is malformed or the workspace
            has no such preview of the board.
        """
        record = self.storage.stored("autoroute", f"{self.check_id(run_id)}.json")
        if not record.is_file():
            raise ValueError(
                f"There is no preview {run_id} of {self.project.board} in "
                f"{record.parent}. Name the project and the workspace that it was made "
                "with: --project and --workspace."
            )
        return run_id

    def policy(self, *, defaults: Path | None = None) -> dict:
        """Create a conservative starter policy, or copy the project's older one.

        Inputs:
            defaults: Routing defaults file; the engine's own when None.
        Outputs:
            A ``routing_policy`` report. Raises FileExistsError rather than change a
            policy that exists.
        """
        target = self.storage.config / "autopcb.json"
        if target.exists():
            raise FileExistsError(f"A routing policy already exists: {target}")
        existing = self.storage.config_file("autopcb.json")
        target.parent.mkdir(parents=True, exist_ok=True)
        if existing.is_file():
            values = json.loads(existing.read_text(encoding="utf-8-sig"))
        else:
            geometry = inspect(self.native, self.project)["geometry"]
            values = RoutingPolicy.compile(
                geometry["copper_layers"],
                defaults=defaults,
                classes=geometry["net_classes"],
            )
        write_json(target, values)
        return {
            "schema_version": 1,
            "kind": "routing_policy",
            "status": "created",
            "entry": str(self.project.entry),
            "policy": str(target),
        }

    @staticmethod
    @contextmanager
    def _scratch():
        """A folder for the router's temporary files, deleted however the router ends."""
        folder = tempfile.mkdtemp(prefix="autopcb-route-")
        try:
            yield folder
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    @staticmethod
    def _end(process: subprocess.Popen) -> None:
        """End what is left of a router, its workers and the KiCad checks they started."""
        if os.name == "nt":
            if process.poll() is None:
                subprocess.call(
                    ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
        else:
            # macOS answers with a permission error when only ended processes are left.
            with suppress(ProcessLookupError, PermissionError):
                os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=10)
        process.stdout.close()

    @staticmethod
    @contextmanager
    def _paused_together(process: subprocess.Popen):
        """Pause and continue a router with this command, as Ctrl-Z in a terminal does.

        The router has a process group of its own, which the terminal does not signal.
        """
        if os.name == "nt":
            yield
            return

        def pause(_signal, _frame):
            """Stop the router and this command until the command is continued.

            The system ignores its own stop signal where nobody could continue the
            command, and ends a stopped router whose command is killed.
            """
            with suppress(ProcessLookupError, PermissionError):
                os.killpg(process.pid, signal.SIGSTOP)
            signal.signal(signal.SIGTSTP, signal.SIG_DFL)
            os.kill(os.getpid(), signal.SIGTSTP)
            signal.signal(signal.SIGTSTP, pause)
            with suppress(ProcessLookupError, PermissionError):
                os.killpg(process.pid, signal.SIGCONT)

        previous = signal.signal(signal.SIGTSTP, pause)
        try:
            yield
        finally:
            signal.signal(signal.SIGTSTP, previous)

    @staticmethod
    def _failure(detail: str, code: int) -> str:
        """Why a router ended without a result.

        Inputs:
            detail: Its error output, with one JSON record for each step of the search.
            code: Its exit status, negative for the signal that ended it.
        Outputs:
            The error that it reported, else the signal, else the last line that is
            not a record.
        """
        plain = ""
        for line in reversed(detail.splitlines()):
            try:
                record = json.loads(line)
            except ValueError:
                plain = plain or line
                continue
            if isinstance(record, dict) and record.get("event") == "error":
                return record["message"]
        if code < 0:
            name = signal.Signals(-code).name
            hint = ", as the system does when memory runs out" if code == -9 else ""
            return f"The routing process was ended by {name}{hint}."
        return plain or f"The routing process ended with exit status {code}."

    @staticmethod
    def _output(process: subprocess.Popen, log: RouterLog | None) -> str:
        """Wait for the router's output and pass on its log twice a second meanwhile."""
        while log:
            try:
                return process.communicate(timeout=0.5)[0]
            except subprocess.TimeoutExpired:
                log()
        return process.communicate()[0]

    def _invoke(self, module: str, arguments: list[str], watch=None) -> dict:
        """Run a routing module in KiCad's Python and read its JSON result.

        Inputs:
            module: Dotted module name, run with ``-m`` from the engine folder.
            arguments: Arguments placed after ``--project``; ``--json`` is appended.
            watch: Called with the router's progress records while it runs, or None.
        Outputs:
            The JSON object the module printed. Raises RuntimeError with the reason
            when it printed nothing, the result is not an object or the exit status is
            not 0 or 2. An interrupt ends the child and is raised again. The temporary
            files of the child and its workers are deleted however it ends.
        """
        source_root = engine_path()
        modules = self.native.module_cache()
        env = {
            CACHE_ENV: tempfile.gettempdir(),
            **os.environ,
            "PYTHONPATH": str(source_root),
            "KICAD_CLI": str(self.native.cli),
            ENTRY_ENV: str(self.project.entry),
            **modules,
            **self.storage.environment(self.project.entry),
        }
        with self._scratch() as scratch:
            errors = Path(scratch) / "router.log"
            stderr = errors.open("wb")
            process = subprocess.Popen(
                [
                    str(self.native.python),
                    "-m",
                    module,
                    "--project",
                    str(self.project.root),
                    *arguments,
                    "--json",
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=stderr,
                env={**env, "TMPDIR": scratch, "TEMP": scratch, "TMP": scratch},
                cwd=source_root,
                encoding="utf-8",
                errors="replace",
                **(
                    {"creationflags": subprocess.CREATE_NO_WINDOW}
                    if os.name == "nt"
                    else {"preexec_fn": os.setpgrp}
                ),
            )
            stderr.close()
            log = RouterLog(errors, watch) if watch else None
            try:
                with self._paused_together(process):
                    output = self._output(process, log)
            finally:
                self._end(process)
                if log:
                    log.close()
            detail = errors.read_text(encoding="utf-8", errors="replace").strip()
        result = json.loads(output) if output.strip() else None
        if not isinstance(result, dict) or process.returncode not in (0, 2):
            worker_modules.forget(modules)
            raise RuntimeError(self._failure(detail, process.returncode))
        return result

    def preview(
        self,
        *,
        rounds: int,
        seconds: int,
        memory_gib: float | None = None,
        resume: str | None = None,
        allow_placement: bool = False,
        renew: str | None = None,
        machine: MachineBudget | None = None,
        defaults: Path | None = None,
        watch=None,
    ) -> dict:
        """Run a bounded routing preview and keep it as a source-bound run.

        A project without a routing policy gets the starter policy first.

        Inputs:
            rounds: Search rounds after which the run pauses.
            seconds: Search time of one batch, in seconds.
            memory_gib: Memory limit in GiB; the router's default when None.
            resume: ID of a source-matched run to resume.
            allow_placement: Let the router move parts; otherwise placement is kept.
            renew: ID of a preview to recheck and rebuild in a new run.
            machine: Worker count and search-time scale; ``standard`` when None.
            defaults: Routing defaults file for a new policy; the engine's own when None.
            watch: Called with the router's progress records while it runs, or None.
        Outputs:
            The router's result plus kind ``layout_preview``, the path of the run record
            and, when this run wrote it, that of the ``created_policy``. Raises ValueError
            when the schematic or board is not saved or an ID names no preview, and
            RuntimeError when the router did not retain a run ID. An error or interrupt
            that leaves a run to resume carries its ID as ``resume_run_id``, and one after
            a new policy its path as ``created_policy``.
        """
        if not self.project.schematic.is_file() or not self.project.board.is_file():
            raise ValueError("Routing needs a saved schematic and PCB")
        machine = machine or MachineBudget()
        args = [
            "run",
            "--max-rounds",
            str(rounds),
            "--seconds-per-batch",
            str(seconds * machine.seconds_scale),
            "--workers",
            str(machine.workers),
        ]
        if not allow_placement:
            args.append("--keep-placement")
        if memory_gib is not None:
            args.extend(("--memory-gib", str(memory_gib)))
        if resume is not None:
            args.extend(("--resume", self._stored(resume)))
        if renew is not None:
            args.extend(("--renew", self._stored(renew)))
        created = {}
        if not self.storage.config_file("autopcb.json").is_file():
            created["created_policy"] = self.policy(defaults=defaults)["policy"]
        earlier = self._records()
        try:
            result = self._invoke("pcb.net_routing.autoroute_cli", args, watch)
        except (KeyboardInterrupt, RuntimeError) as error:
            left = self._records().items() - earlier.items()
            error.created_policy = created.get("created_policy")
            error.resume_run_id = None
            if left:
                error.resume_run_id = max(left, key=lambda item: item[1])[0]
            elif isinstance(error, KeyboardInterrupt):
                error.resume_run_id = resume
            raise
        if not isinstance(result.get("run_id"), str):
            raise RuntimeError("The router did not retain a source-bound run")
        return {
            **result,
            **created,
            "schema_version": 1,
            "kind": "layout_preview",
            "record": str(
                self.storage.results / "autoroute" / (result["run_id"] + ".json")
            ),
        }

    def _records(self) -> dict[str, int]:
        """The time of the last change, in ns, of each stored run, by its ID."""
        return {
            path.stem: path.stat().st_mtime_ns
            for path in (self.storage.results / "autoroute").glob("*.json")
            if re.fullmatch("[0-9a-f]{32}", path.stem)
        }

    def compare(self, run_id: str) -> dict:
        """Read the saved board and a stored preview side by side.

        Outputs:
            A ``layout_compare`` report with the geometry of the saved board (before) and
            of the preview (after), the parts that the preview moves and what the run
            ``measured`` on it. Raises ValueError when the ID names no preview.
        """
        self._stored(run_id)
        with tempfile.TemporaryDirectory(prefix="autopcb-compare-") as working:
            target = Path(working) / "comparison.json"
            self.native.worker(
                "compare",
                self.project.entry,
                target,
                run_id,
                output=target,
                storage=self.storage,
            )
            geometry = json.loads(target.read_text(encoding="utf-8"))
        return {
            "schema_version": 1,
            "kind": "layout_compare",
            "status": "inspected",
            "run_id": run_id,
            **geometry,
        }

    def _replace_board(self, operation: str, done: str, *arguments: str) -> dict:
        """Run a native operation that replaces the saved board and read its report.

        Inputs:
            operation: ``apply`` or ``undo``.
            done: Status of the report when the board was replaced.
            arguments: Further arguments of the operation.
        Outputs:
            The report with its kind and production_approved False. Raises RuntimeError
            with the reason when the board was not replaced; a full disk and a
            write-protected folder are told in plain words with what to do.
        """
        failure = SaveFailure(self.project.board)
        try:
            with tempfile.TemporaryDirectory(prefix=f"autopcb-{operation}-") as folder:
                output = Path(folder) / "report.json"
                self.native.worker(
                    operation,
                    self.project.entry,
                    output,
                    *arguments,
                    output=output,
                    storage=self.storage,
                )
                result = json.loads(output.read_text(encoding="utf-8"))
        except (OSError, RuntimeError) as error:
            if told := failure(str(error)):
                raise RuntimeError(told) from error
            raise
        if result.get("status") != done:
            raise RuntimeError(result.get("error", "The board was not replaced"))
        return {
            **result,
            "schema_version": 1,
            "kind": f"layout_{operation}",
            "production_approved": False,
        }

    def apply(self, run_id: str) -> dict:
        """Save a stored preview through the guarded publisher.

        Outputs:
            A ``layout_apply`` report with production_approved False. Its ``record_error``
            is None, or says why the run's record could not follow the saved board. Raises
            ValueError when the ID names no preview, and RuntimeError with the publisher's
            message when the preview was not saved as work in progress.
        """
        self._stored(run_id)
        return self._replace_board("apply", "saved_work_in_progress", run_id)

    def undo(self, copy: str | None = None) -> dict:
        """Put the board from before the last apply back; repeated, the one before it.

        Inputs:
            copy: The copy that the apply to undo has kept, to undo no other one; None for
                the last apply.
        Outputs:
            A ``layout_undo`` report with the ``run_id`` and the time ``applied_at`` of
            the apply, the copy that was ``restored`` and that of the replaced board in
            ``preimage``. Raises ValueError without a saved board, and RuntimeError when
            the board is not the one that the apply wrote.
        """
        if not self.project.board.is_file():
            raise ValueError(
                f"The project has no saved board: {self.project.board.name}"
            )
        chosen = [Path(copy).name] if copy else []
        return self._replace_board("undo", "undone", *chosen)
