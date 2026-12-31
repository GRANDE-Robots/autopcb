"""serve.py: serve AutoPCB to a phone or any browser that can reach this computer.

KiCad runs only on desktop systems, so a phone drives the jobs here. Every
request except the page and the version check needs the access token of the
pairing link, sent in the Authorization header and nowhere else. The link is
printed at startup to a terminal only; other output gets the name of a private
file that holds it. The token is kept between runs until it is replaced with
--new-token. The default address is this computer only; pass --host to reach it
over a LAN or Tailscale.
Off this computer the server speaks TLS with a self-signed certificate whose
fingerprint the pairing link carries, so the apps trust that certificate alone.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import contextlib
import datetime
import hashlib
import io
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer
from urllib.parse import parse_qs, urlsplit

from autopcb.board_picture import BoardPicture
from autopcb.findings import VerificationFindings
from autopcb.kept_preview import KeptPreview
from autopcb.layout import SaveFailure
from autopcb.native import engine_path, own_command
from autopcb.phone_problems import LastProblems
from autopcb.version import VERSION
from autopcb.workspace import Workspace
from core.paths import CACHE_ENV
from core.project import ProjectPaths
from pcb.net_routing.apply_history import ApplyHistory

PAGE = Path(__file__).with_name("serve.html")
SENTENCES = Path(__file__).with_name("phone_sentences.json")


class SentencePage:
    """The page, with the sentences that the program writes in every language of it."""

    EMPTY = b'<script id="sentences" type="application/json">'

    def __call__(self) -> bytes:
        """The page as it is sent: the sentences stand in their block."""
        return PAGE.read_bytes().replace(
            self.EMPTY, self.EMPTY + SENTENCES.read_bytes().strip()
        )


class ServeLog:
    """Writes what happened to standard error, with the local time in front."""

    def __call__(self, line: str) -> None:
        """Write one line."""
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        print(now, line, file=sys.stderr, flush=True)


log = ServeLog()


@dataclass
class Job:
    """One CLI action started from the page, with its status, timing and report.

    ``process`` runs the action once it has started. ``cancelled`` tells that somebody
    asked to end the job, not that it has ended.
    """

    action: str
    project: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    status: str = "running"
    started: float = field(default_factory=time.time)
    finished: float | None = None
    report: dict | None = None
    cancelled: bool = False
    process: subprocess.Popen | None = None

    @property
    def can_cancel(self) -> bool:
        """Whether the job runs, changes no files of the user and may still be ended."""
        running = self.finished is None and not self.cancelled
        return running and self.action in ("verify", "route")

    def as_dict(self) -> dict:
        """The job as the JSON record the page shows."""
        return {
            "id": self.id,
            "action": self.action,
            "project": self.project,
            "status": self.status,
            "started": self.started,
            "finished": self.finished,
            "seconds": int((self.finished or time.time()) - self.started),
            "can_cancel": self.can_cancel,
            "report": self.report,
        }


class JobRunner:
    """Run CLI actions in subprocesses, one at a time per project."""

    ACTIONS = {
        "verify": (),
        "route": (),
        "apply": (),
        "undo": (),
        "export": ("--draft",),
    }

    def __init__(self, workspace: Workspace, extra: tuple[str, ...] = ()):
        """Inputs:
        workspace: Workspace whose projects the jobs run on.
        extra: Command-line options placed before ``--project`` in every job.
        """
        self.workspace, self.extra = workspace, extra
        self.jobs: dict[str, Job] = {}
        self.lock = threading.Lock()

    def command(self, project: str, action: str, *arguments: str) -> list[str]:
        """The command line of an action on a project, with its own arguments."""
        return [
            *own_command(),
            "--workspace",
            str(self.workspace.root),
            *self.extra,
            "--project",
            project,
            action,
            *arguments,
        ]

    @staticmethod
    def environment() -> dict[str, str]:
        """The variables of a command: this program's, with the engine on its path."""
        paths = str(engine_path()), os.environ.get("PYTHONPATH")
        return {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, paths))}

    def read(self, project: str, action: str, *arguments: str) -> dict:
        """Run an action that only reads the project, and wait for its report.

        Outputs:
            The JSON report. Raises ValueError with the error that it names, or with the
            last 2000 characters of the error output when the action printed none.
        """
        done = subprocess.run(
            self.command(project, action, *arguments),
            capture_output=True,
            text=True,
            errors="replace",
            env=self.environment(),
        )
        report = json.loads(done.stdout or "{}")
        if done.returncode:
            raise ValueError(report.get("error") or done.stderr[-2000:])
        return report

    @staticmethod
    def _progress(job: Job, line: str) -> bool:
        """Whether a line of a command's error output tells its progress.

        The open connections of a routing preview and the step that a round is at go in
        the report of the running job.
        """
        try:
            record = json.loads(line)
        except ValueError:
            return False
        if not isinstance(record, dict) or "event" not in record:
            return False
        if "preview_opens" in record:
            job.report = {"best_preview_opens": record["preview_opens"]}
        elif record["event"] == "step":
            job.report = {**(job.report or {}), "step": record}
        return True

    @staticmethod
    def _end(process: subprocess.Popen) -> None:
        """Ask a command to end, on Windows by force together with its children."""
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True
            )
        else:
            process.terminate()

    def cancel(self, job_id: str) -> Job:
        """End a running search or check. The design stays as it is.

        Outputs:
            The job, which runs until its process has ended. One that has ended, or that
            changes files, goes on unchanged. Raises LookupError for an unknown ID.
        """
        with self.lock:
            job = self.jobs.get(job_id)
            if job is None:
                raise LookupError("This server does not know that job")
            if job.can_cancel:
                job.cancelled = True
                if job.process:
                    self._end(job.process)
        return job

    @staticmethod
    @contextlib.contextmanager
    def _scratch():
        """A folder for a command's temporary files, deleted when the command has ended.

        Windows ends a cancelled command by force, so it cannot delete them itself.
        """
        folder = tempfile.mkdtemp(prefix="autopcb-serve-")
        try:
            yield folder
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def _report(self, job: Job, *arguments: str) -> dict:
        """Run a job's command and wait for its report.

        Outputs:
            The JSON the command printed, or the last 2000 characters of its error
            output, without progress records, as ``error`` when it printed none.
        """
        with (
            self._scratch() as scratch,
            tempfile.TemporaryFile("w+", errors="replace") as output,
            subprocess.Popen(
                self.command(job.project, job.action, *arguments),
                stdout=output,
                stderr=subprocess.PIPE,
                text=True,
                errors="replace",
                env={
                    **self.environment(),
                    CACHE_ENV: tempfile.gettempdir(),
                    **dict.fromkeys(("TMPDIR", "TEMP", "TMP"), scratch),
                },
            ) as process,
        ):
            with self.lock:
                job.process = process
                if job.cancelled:
                    self._end(process)
            notes = [line for line in process.stderr if not self._progress(job, line)]
            process.wait()
            output.seek(0)
            printed = output.read()
        if printed.strip():
            return json.loads(printed)
        return {"error": "".join(notes)[-2000:]}

    def _run(self, job: Job, argument: str | None) -> None:
        """Run a job to its end and store its report and status.

        Outputs:
            None. The report of a check counts its findings in ``found``. The status
            comes from the report. It is ``failed`` when the report has none or anything
            goes wrong, and ``cancelled`` when the command was ended before it reported.
            A full disk that stopped an apply or an undo is told in plain words.
        """
        arguments = [*self.ACTIONS[job.action]]
        if argument:
            # After "--" a value that starts with a dash is not read as an option.
            arguments += ["--", argument]
        save = None
        try:
            if job.action in ("apply", "undo"):
                save = SaveFailure(ProjectPaths(Path(job.project)).board)
            report = self._report(job, *arguments)
            # The page asks for every report again and again, and shows only the counts.
            report.pop("open_items", None)
            if "native" in report:
                report["found"] = " · ".join(VerificationFindings(report).counts())
                del report["native"]["findings"]
            status = report.get("status", "failed")
        except Exception as error:  # else the project would stay busy for good
            report, status = {"error": str(error)}, "failed"
        # On a full disk the command may not even be able to print its report.
        if save and (reason := report.get("error")):
            with contextlib.suppress(OSError):
                report["error"] = save(reason) or reason
        if job.cancelled and status == "failed":
            report, status = {}, "cancelled"
        job.report, job.status = report, status
        job.finished = time.time()

    def start(self, action: str, project: str, argument: str | None = None) -> Job:
        """Start a job on its own thread, which a server that stops waits for.

        Inputs:
            action: One of ACTIONS.
            project: Project entry path.
            argument: The routing preview that ``apply`` saves, or the copy that
                ``undo`` puts back and no other, so that a request sent twice acts
                once; both need it. None for other actions.
        Outputs:
            The running job. Raises ValueError for an unknown action, an apply without
            a run ID or an undo without a copy, and RuntimeError when the project
            already has a running job.
        """
        if action not in self.ACTIONS:
            raise ValueError(f"Unknown action: {action}")
        if action == "apply" and not argument:
            raise ValueError("Apply needs the run ID of a routing preview")
        if action == "undo" and not argument:
            raise ValueError("Undo needs the name of the copy to put back")
        with self.lock:
            if any(
                job.project == project and job.finished is None
                for job in self.jobs.values()
            ):
                raise RuntimeError("A job is already running for this project")
            job = Job(action, project)
            self.jobs[job.id] = job
        # A daemon, which a request's thread is, would leave the job's temporary folder.
        threading.Thread(target=self._run, args=(job, argument), daemon=False).start()
        return job

    def recall(self, entries: Iterable[Path]) -> None:
        """List the preview that an earlier run left for each project as a finished job.

        A preview outlives the server that made it. The jobs of this server are newer.

        Inputs:
            entries: Project entries. One that cannot be read is passed over.
        """
        for entry in entries:
            storage = self.workspace.storage(entry)
            try:
                if not any(KeptPreview(ProjectPaths(entry), storage).records()):
                    continue
                kept = self.read(str(entry), "inspect")["kept_preview"]
            except (OSError, ValueError) as error:
                log(f"No preview for {entry.name}: {error}")
                continue
            if kept:
                ended = datetime.datetime.fromisoformat(kept["ended_at"]).timestamp()
                job = Job("route", str(entry), status=kept["status"], started=ended)
                job.finished, job.report = ended, kept
                with self.lock:
                    self.jobs = {job.id: job, **self.jobs}


class TokenLockout:
    """Stops counting and logging an address after too many wrong tokens.

    It limits the log, not guessing: every token is 128 random bits, so guessing is
    already hopeless. It never refuses the right token, so a phone that still shows
    a page with an old token can pair again at once.
    """

    ATTEMPTS = 10
    WINDOW_S = 60.0

    def __init__(self, clock=time.monotonic):
        """Inputs:
        clock: Source of monotonic seconds.
        """
        self.clock, self.failures, self.lock = clock, {}, threading.Lock()

    def recent(self, client: str) -> list[float]:
        """The client's failures within the window; older ones are forgotten."""
        now = self.clock()
        kept = [t for t in self.failures.get(client, ()) if now - t < self.WINDOW_S]
        if kept:
            self.failures[client] = kept
        else:
            self.failures.pop(client, None)
        return kept

    def locked(self, client: str) -> bool:
        """Say whether the client has used up its wrong tokens in the window."""
        with self.lock:
            return len(self.recent(client)) >= self.ATTEMPTS

    def failed(self, client: str) -> None:
        """Record one wrong token from the client and log it to standard error."""
        with self.lock:
            self.failures[client] = [*self.recent(client), self.clock()]
        log(f"autopcb serve: wrong access token from {client}")


class ServeApp:
    """Answer the phone page's requests; transport-free so it is easy to test."""

    def __init__(
        self,
        workspace: Workspace,
        token: str,
        runner: JobRunner,
        chosen: Path | None = None,
    ):
        """Inputs:
        workspace: Workspace to serve.
        token: Access token every request except the page must carry.
        runner: Runs the jobs.
        chosen: Resolved entry of a project to list first, wherever it is.
        """
        self.workspace, self.token, self.runner, self.chosen = (
            workspace,
            token,
            runner,
            chosen,
        )
        self.picture = BoardPicture()
        self.problems = LastProblems()
        self.lockout = TokenLockout()

    def authorized(self, headers) -> bool:
        """Say whether a request carries the access token.

        Inputs:
            headers: Request headers; the token is the Authorization bearer value.
        Outputs:
            True when the bearer value equals the token. A token in the URL is never
            accepted, because URLs are logged and kept in browser history.
        """
        supplied = headers.get("Authorization", "").removeprefix("Bearer ")
        return secrets.compare_digest(supplied.encode(), self.token.encode())

    def entries(self) -> tuple[Path, ...]:
        """The project entries to serve: the chosen one, then the workspace's others."""
        found = self.workspace.entries()
        if self.chosen is None:
            return found
        project = self.chosen.with_suffix("")  # chosen by its board or schematic, too
        others = (entry for entry in found if entry.with_suffix("") != project)
        return (self.chosen, *others)

    def projects(self) -> list[dict]:
        """The served projects as name and path; equal names are told apart by the path."""
        entries = self.entries()
        stems = [entry.stem for entry in entries]
        return [
            {
                "name": entry.stem if stems.count(entry.stem) == 1 else str(entry),
                "path": str(entry),
            }
            for entry in entries
        ]

    def project(self, path: str) -> Path:
        """Resolve a path to one of the served project entries.

        Outputs:
            The resolved entry. Raises LookupError when it is not served.
        """
        entry = Path(path).resolve()
        if entry not in self.entries():
            raise LookupError("That project is not in this workspace")
        return entry

    def undoable(self) -> dict[str, str]:
        """The copy that ``autopcb undo`` would put back, by project.

        Outputs:
            For each project whose saved board an apply wrote, the name of the copy
            that it kept of the board before, found as ``inspect`` finds it. The others
            are left out, also a board that was changed since.
        """
        offers = {}
        for entry in self.entries():
            results = self.workspace.storage(entry).results
            history = ApplyHistory(results / "autoroute" / "preimages")
            if not history.folder.is_dir():
                continue
            # Where the board or its records cannot be read, undo would refuse too.
            with contextlib.suppress(OSError, ValueError):
                board = ProjectPaths(entry).board.read_bytes()
                if step := history.last(hashlib.sha256(board).hexdigest()):
                    offers[str(entry)] = step["copy"].name
        return offers

    def board_svg(self, entry: Path, run_id: str | None) -> bytes:
        """Draw the saved board of a project, or the board of a routing preview.

        Inputs:
            entry: Project entry.
            run_id: Routing preview to draw; the saved board when None.
        Outputs:
            The SVG image. Raises ValueError when the board cannot be read.
        """
        if run_id is None:
            board = self.runner.read(str(entry), "inspect")["geometry"]
        else:
            board = self.runner.read(str(entry), "compare", run_id)["after"]
        return self.picture(board).encode()

    def handle(
        self, method: str, url: str, headers, body: bytes, client: str = ""
    ) -> tuple[int, str, bytes]:
        """Answer one request without any transport.

        Inputs:
            method: ``GET`` or ``POST``.
            url: Request path and query.
            headers: Request headers.
            body: Request body bytes.
            client: Address of the client, for the wrong-token lockout.
        Outputs:
            The status code, content type and body. The page and ``/api/info`` are served
            without a token and every other path needs it (401). ``/api/info`` always
            answers 200 with the product, version and API level, and whether this
            request's token is right. Each wrong token is logged until an address has
            sent ten within a minute, to ``/api/info`` or any other path; its further
            wrong tokens get 429 and no log line until the oldest is a minute old. A
            request with the right token is never refused. A missing project is 404,
            a busy project 409 and a bad request 400.
        """
        parts = urlsplit(url)
        query = parse_qs(parts.query)
        if method == "GET" and parts.path == "/":
            return 200, "text/html; charset=utf-8", SentencePage()()
        info = method == "GET" and parts.path == "/api/info"
        authorized = self.authorized(headers)
        silenced = False
        if not authorized and (not info or "Authorization" in headers):
            silenced = self.lockout.locked(client)
            if not silenced:
                self.lockout.failed(client)
        if info:
            return self.json(
                200,
                {
                    "product": "AutoPCB",
                    "version": VERSION,
                    "api": 1,
                    "authorized": authorized,
                },
            )
        if not authorized:
            return self.json(
                429 if silenced else 401,
                {
                    "error": "Missing or wrong access token. Open the newest link "
                    "that autopcb serve prints."
                },
            )
        try:
            if method == "GET" and parts.path == "/api/projects":
                return self.json(200, {"projects": self.projects()})
            if method == "GET" and parts.path == "/api/jobs":
                jobs = [job.as_dict() for job in reversed(self.runner.jobs.values())]
                return self.json(200, {"jobs": jobs, "undo": self.undoable()})
            if method == "GET" and parts.path == "/api/board.svg":
                return (
                    200,
                    "image/svg+xml",
                    self.board_svg(
                        self.project(query.get("project", [""])[0]),
                        query.get("run_id", [None])[0],
                    ),
                )
            if method == "GET" and parts.path == "/api/problems":
                entry = self.project(query.get("project", [""])[0])
                report = self.workspace.storage(entry).results / "verification.json"
                return self.json(200, self.problems(ProjectPaths(entry), report))
            if method == "POST" and parts.path == "/api/jobs":
                request = json.loads(body or b"{}")
                action = request.get("action", "")
                argument = None
                if action == "apply":
                    argument = request.get("run_id")
                elif action == "undo":
                    argument = request.get("copy")
                project = str(self.project(request.get("project", "")))
                job = self.runner.start(action, project, argument)
                return self.json(202, job.as_dict())
            if method == "POST" and parts.path == "/api/cancel":
                job = self.runner.cancel(json.loads(body or b"{}").get("job", ""))
                return self.json(200, job.as_dict())
        except LookupError as error:
            return self.json(404, {"error": str(error)})
        except RuntimeError as error:
            return self.json(409, {"error": str(error)})
        except ValueError as error:
            return self.json(400, {"error": str(error)})
        return self.json(404, {"error": "Not found"})

    @staticmethod
    def json(status: int, payload: dict) -> tuple[int, str, bytes]:
        """A JSON response as a (status, content type, body) triple."""
        return status, "application/json", json.dumps(payload).encode()


class PairingCode:
    """Draw the pairing link as a QR code a phone camera or the AutoPCB app can read."""

    # White on black, from the part of the 256 colors that no terminal theme changes.
    COLORS, RESET = "\033[38;5;231;48;5;16m", "\033[0m"

    @classmethod
    def draw(cls, link: str, colored: bool) -> str | None:
        """Render the link as terminal text.

        Inputs:
            link: Pairing link from ``Server.url``.
            colored: Whether to set the colors with escape codes. Without them a
                terminal with dark text on a light background shows a negative, which
                the scanner of the Android app does not read.
        Outputs:
            Lines of block characters, or None when the optional ``segno`` package
            (``pip install "autopcb[phone]"``) is not installed.
        """
        try:
            import segno
        except ImportError:
            return None
        buffer = io.StringIO()
        segno.make(link, error="m").terminal(out=buffer, compact=True)
        if not colored:
            return buffer.getvalue()
        lines = buffer.getvalue().splitlines()
        return "".join(f"{cls.COLORS}{line}{cls.RESET}\n" for line in lines)


class PrivateFile:
    """A file that only its owner can read: the TLS key, access token or pairing link."""

    def __init__(self, path: Path):
        """Inputs:
        path: Where the file is kept; its folder is created when needed.
        """
        self.path = path

    def write(self, data: bytes) -> None:
        """Put a new owner-only file in place of any earlier one, in one step.

        The data goes to a new file first, so an earlier file with wider permissions
        never receives it and a reader sees the old content or the new, never a part.
        """
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, name = tempfile.mkstemp(dir=self.path.parent, prefix=".new-")
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(data)
            os.replace(name, self.path)
        except OSError:
            Path(name).unlink(missing_ok=True)
            raise

    def shared(self) -> bool:
        """Whether other accounts have any permission on the file (POSIX only)."""
        return os.name == "posix" and bool(self.path.stat().st_mode & 0o077)


class ServeToken:
    """The access token, kept between runs so a paired phone stays paired."""

    SHAPE = re.compile(r"[A-Za-z0-9_-]{22}")

    def __init__(self, folder: Path):
        """Inputs:
        folder: Folder that holds ``token``, beside the certificate.
        """
        self.file = PrivateFile(folder / "token")

    @staticmethod
    def make() -> str:
        """A new random token: 128 bits as 22 URL-safe characters."""
        return secrets.token_urlsafe(16)

    def new(self) -> str:
        """Replace the kept token, so every paired phone must pair again."""
        token = self.make()
        self.file.write(token.encode("ascii"))
        return token

    def __call__(self) -> str:
        """The kept token; a new one is kept when the file holds no token.

        An empty or damaged file never becomes the token, because an empty token
        would match a request that carries none. A file other accounts can read is
        made private again.
        """
        try:
            kept = self.file.path.read_text(encoding="ascii").strip()
        except (OSError, ValueError):
            kept = ""
        if not self.SHAPE.fullmatch(kept):
            return self.new()
        if self.file.shared():
            self.file.write(kept.encode("ascii"))
        return kept


class ServeCertificate:
    """A self-signed certificate for serving over TLS, kept between runs.

    Keeping it means a paired phone keeps trusting the server after a restart. The
    key is readable by its owner only.
    """

    DAYS = 3650

    def __init__(self, folder: Path):
        """Inputs:
        folder: Folder that holds ``key.pem`` and ``cert.pem``; created when needed.
        """
        self.folder = folder
        self.key, self.cert = folder / "key.pem", folder / "cert.pem"

    @staticmethod
    def local(host: str) -> bool:
        """Whether the address reaches this computer only, so TLS adds nothing."""
        if host == "localhost":
            return True
        try:
            return ipaddress.ip_address(host).is_loopback
        except ValueError:
            return False

    def pin(self) -> str:
        """The SHA-256 fingerprint of the certificate, as lower-case hex."""
        der = ssl.PEM_cert_to_DER_cert(self.cert.read_text(encoding="ascii"))
        return hashlib.sha256(der).hexdigest()

    def __call__(self) -> bool:
        """Make sure a usable certificate is on disk.

        Outputs:
            True when the key and an unexpired certificate exist, written now when
            missing or expired. False when the optional ``cryptography`` package
            (``pip install "autopcb[phone]"``) is not installed.
        """
        try:
            from cryptography import x509
            from cryptography.hazmat.primitives import hashes, serialization
            from cryptography.hazmat.primitives.asymmetric import ec
            from cryptography.x509.oid import NameOID
        except ImportError:
            return False
        now = datetime.datetime.now(datetime.timezone.utc)
        if self.key.exists() and self.cert.exists():
            try:
                current = x509.load_pem_x509_certificate(self.cert.read_bytes())
                expires = getattr(current, "not_valid_after_utc", None) or (
                    current.not_valid_after.replace(tzinfo=datetime.timezone.utc)
                )
                if expires > now + datetime.timedelta(days=1):
                    return True
            except ValueError:
                pass
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "AutoPCB serve")])
        certificate = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(days=self.DAYS))
            .sign(key, hashes.SHA256())
        )
        PrivateFile(self.key).write(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        self.cert.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
        return True


class TlsHttpServer(ThreadingHTTPServer):
    """A threading HTTP server that needs no name server and logs dropped handshakes.

    A browser drops one handshake for every request that follows its warning of the
    self-signed certificate, and a client that speaks plain HTTP fails it. Neither
    needs a traceback, nor a line each time, which would push the QR code off the
    terminal.
    """

    def __init__(self, *arguments):
        """Inputs:
        arguments: Address and request handler, as for ``ThreadingHTTPServer``.
        """
        self.dropped = set()  # every line that was logged
        super().__init__(*arguments)

    def server_bind(self) -> None:
        """Bind the address without the name lookup of ``HTTPServer``.

        Nothing here uses the host name, and looking it up holds the start for as
        long as the name server takes to answer.
        """
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def handle_error(self, request, client_address) -> None:
        """Log a failed TLS handshake or dropped connection; report anything else.

        The same failure from the same address is logged once.
        """
        failure = sys.exc_info()[1]
        if isinstance(failure, (ssl.SSLError, ConnectionError)):
            line = f"Dropped a connection from {client_address[0]}: {failure}"
            if line not in self.dropped:
                self.dropped.add(line)
                log(line)
        else:
            super().handle_error(request, client_address)


class Server:
    """Bind the app to an address and serve until interrupted."""

    def __init__(
        self,
        app: ServeApp,
        host: str,
        port: int,
        certificate: ServeCertificate | None = None,
    ):
        """Bind the app to an address.

        Inputs:
            app: App that answers the requests.
            host: Address to listen on.
            port: Port to listen on.
            certificate: Certificate to serve TLS with, already on disk, or None for
                plain HTTP.
        """
        app_ref = app

        class Handler(BaseHTTPRequestHandler):
            """Pass each HTTP request to the app."""

            # Seconds for a client to send or take something; without TLS, for the
            # whole answer. A big board on a slow network needs many.
            timeout = 60

            def _reply(self, method: str) -> None:
                """Pass one request to the app and send its response, never cached."""
                # Nobody without the token can make the server hold a request body.
                length = int(self.headers.get("Content-Length") or 0)
                status, kind, payload = app_ref.handle(
                    method,
                    self.path,
                    self.headers,
                    self.rfile.read(length)
                    if app_ref.authorized(self.headers)
                    else b"",
                    self.client_address[0],
                )
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self):  # noqa: N802 - http.server naming
                """Answer a GET request."""
                self._reply("GET")

            def do_POST(self):  # noqa: N802 - http.server naming
                """Answer a POST request."""
                self._reply("POST")

            def log_message(self, *_):
                """Keep the server quiet."""
                pass

        self.app, self.http = app, TlsHttpServer((host, port), Handler)
        self.pin = None
        if certificate:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.load_cert_chain(certificate.cert, certificate.key)
            self.http.socket = context.wrap_socket(
                self.http.socket, server_side=True, do_handshake_on_connect=False
            )
            self.pin = certificate.pin()

    @staticmethod
    def reachable(host: str) -> str:
        """The address to open for a server that listens on an address.

        Inputs:
            host: Numeric address that the server listens on.
        Outputs:
            The same address, or for ``0.0.0.0``, which no phone can open, the one that
            this computer uses on its network. Without a network it stays ``0.0.0.0``.
        """
        if ipaddress.ip_address(host).is_unspecified:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                try:
                    # Sends nothing; it only makes the system choose its own address.
                    probe.connect(("198.51.100.1", 9))
                    return probe.getsockname()[0]
                except OSError:
                    pass
        return host

    @property
    def address(self) -> str:
        """Where the page is, without the access token."""
        host, port = self.http.server_address[:2]
        scheme = "https" if self.pin else "http"
        return f"{scheme}://{self.reachable(host)}:{port}/"

    @property
    def url(self) -> str:
        """The pairing link: the address with the token, and any pin, in the fragment.

        A browser never sends the fragment to the server, so it stays out of logs.
        Over TLS the link is https and carries ``pin``, the certificate's SHA-256
        fingerprint, which the apps require the server to present.
        """
        pin = f"&pin={self.pin}" if self.pin else ""
        return f"{self.address}#token={self.app.token}{pin}"

    def run(self) -> None:
        """Serve until interrupted, then close the socket.

        Previews of earlier runs join the jobs as soon as they are read.
        """
        threading.Thread(
            target=self.app.runner.recall, args=(self.app.entries(),), daemon=True
        ).start()
        try:
            self.http.serve_forever()
        finally:
            self.http.server_close()


class LinkNotice:
    """Tells where the page is, and the link with the access token to a terminal only.

    Output that goes to a file or another program may be read by others, so the link
    then goes to a private file in the workspace, which goes when the server stops.
    """

    def __init__(self, server: Server, workspace: Workspace):
        """Inputs:
        server: The bound server whose link is told.
        workspace: Workspace whose results folder holds the file of the link.
        """
        port = server.http.server_address[1]
        self.server, self.written = server, False
        self.file = PrivateFile(
            workspace.results / "serve" / f"pairing-link-{port}.txt"
        )

    def __call__(self, reader: str, terminal: bool) -> str:
        """What to print about the link.

        Inputs:
            reader: Who opens the link.
            terminal: Whether the output is a terminal.
        Outputs:
            The link, or where it was written and the address without the token.
            Raises OSError when the file cannot be written.
        """
        if terminal:
            return f"Open this link on {reader}:\n{self.server.url}"
        try:
            self.file.write(f"{self.server.url}\n".encode("ascii"))
        except OSError as error:
            raise OSError(
                f"The pairing link cannot be written to {self.file.path}: {error}. "
                "Run autopcb serve in a terminal to see the link."
            ) from error
        self.written = True
        return (
            f"Open this link on {reader}. The link holds the access token, so it is "
            "not printed into output that is not a terminal. It is in this file, "
            f"which only you can read:\n{self.file.path}\n"
            f"Address without the token: {self.server.address}"
        )

    def remove(self) -> None:
        """Delete the file that this server wrote."""
        if self.written:
            self.file.path.unlink(missing_ok=True)
