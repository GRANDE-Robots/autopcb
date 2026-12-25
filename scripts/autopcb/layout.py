"""layout.py: preview, compare and apply routing for one native project.

Previews run the existing autoroute command in KiCad's Python. A stored preview
is compared with the saved board, and saved only through the guarded publisher.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from contextlib import contextmanager, suppress
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tempfile

from autopcb.jobs import inspect, write_json
from autopcb.native import Native, engine_path
from autopcb.policy import RoutingPolicy
from core.paths import CACHE_ENV, ProjectStorage
from core.project import ENTRY_ENV, ProjectPaths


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

    def policy(self, *, defaults: Path | None = None) -> dict:
        """Create a conservative starter policy on explicit request only."""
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

    def _invoke(self, module: str, arguments: list[str]) -> dict:
        """Run a routing module in KiCad's Python and read its JSON result.

        Inputs:
            module: Dotted module name, run with ``-m`` from the engine folder.
            arguments: Arguments placed after ``--project``; ``--json`` is appended.
        Outputs:
            The JSON object the module printed. Raises RuntimeError with the reason
            when it printed nothing, the result is not an object or the exit status is
            not 0 or 2. An interrupt ends the child and is raised again. The temporary
            files of the child and its workers are deleted however it ends.
        """
        source_root = engine_path()
        env = {
            CACHE_ENV: tempfile.gettempdir(),
            **os.environ,
            "PYTHONPATH": str(source_root),
            "KICAD_CLI": str(self.native.cli),
            ENTRY_ENV: str(self.project.entry),
            **self.storage.environment(self.project.entry),
        }
        with tempfile.TemporaryFile() as stderr, self._scratch() as scratch:
            process = subprocess.Popen(
                [
                    str(self.native.python),
                    "-B",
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
            try:
                with self._paused_together(process):
                    output, _ = process.communicate()
            finally:
                self._end(process)
            stderr.seek(0)
            detail = stderr.read().decode("utf-8", errors="replace").strip()
        result = json.loads(output) if output.strip() else None
        if not isinstance(result, dict) or process.returncode not in (0, 2):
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
    ) -> dict:
        """Run a bounded routing preview and keep it as a source-bound run.

        Inputs:
            rounds: Search rounds after which the run pauses.
            seconds: Search time of one batch, in seconds.
            memory_gib: Memory limit in GiB; the router's default when None.
            resume: ID of a source-matched run to resume.
            allow_placement: Let the router move parts; otherwise placement is kept.
            renew: ID of a preview to recheck and rebuild in a new run.
            machine: Worker count and search-time scale; ``standard`` when None.
        Outputs:
            The router's result plus kind ``layout_preview`` and the path of the run
            record. Raises ValueError when the schematic, board or routing policy is not
            saved or an ID is malformed, and RuntimeError when the router did not retain a
            run ID. An error or interrupt that leaves a run to resume carries its ID as
            ``resume_run_id``.
        """
        if not self.project.schematic.is_file() or not self.project.board.is_file():
            raise ValueError("Routing needs a saved schematic and PCB")
        if not self.storage.config_file("autopcb.json").is_file():
            raise ValueError(
                "Create and review the project routing policy before running layout."
            )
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
            args.extend(("--resume", self.check_id(resume)))
        if renew is not None:
            args.extend(("--renew", self.check_id(renew)))
        earlier = self._records()
        try:
            result = self._invoke("pcb.net_routing.autoroute_cli", args)
        except (KeyboardInterrupt, RuntimeError) as error:
            left = self._records().items() - earlier.items()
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
            of the preview (after), and the parts that the preview moves. Raises
            ValueError for a malformed run ID.
        """
        self.check_id(run_id)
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

    def apply(self, run_id: str) -> dict:
        """Save a stored preview through the guarded publisher.

        Outputs:
            A ``layout_apply`` report with production_approved False. Raises RuntimeError
            with the publisher's message when the preview was not saved as work in progress.
        """
        self.check_id(run_id)
        with tempfile.TemporaryDirectory(prefix="autopcb-apply-result-") as folder:
            output = Path(folder) / "applied.json"
            self.native.worker(
                "apply",
                self.project.entry,
                output,
                run_id,
                output=output,
                storage=self.storage,
            )
            result = json.loads(output.read_text(encoding="utf-8"))
        if result.get("status") != "saved_work_in_progress":
            raise RuntimeError(
                result.get(
                    "error", "The preview was not accepted by the guarded publisher"
                )
            )
        return {
            **result,
            "schema_version": 1,
            "kind": "layout_apply",
            "production_approved": False,
        }
