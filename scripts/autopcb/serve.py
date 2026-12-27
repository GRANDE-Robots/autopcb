"""serve.py: serve AutoPCB to a phone or any browser that can reach this computer.

KiCad runs only on desktop systems, so a phone drives the jobs here. Every
request except the page and the version check needs the access token printed
at startup, sent in the Authorization header and nowhere else. The token is kept
between runs until it is replaced with --new-token. The default address is this
computer only; pass --host to reach it over a LAN or Tailscale.
Off this computer the server speaks TLS with a self-signed certificate whose
fingerprint the pairing link carries, so the apps trust that certificate alone.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import datetime
import hashlib
import io
import ipaddress
import json
import os
import re
import secrets
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer
from urllib.parse import parse_qs, urlsplit

from autopcb.native import engine_path
from autopcb.version import installed_version
from autopcb.workspace import Workspace

PAGE = Path(__file__).with_name("serve.html")


@dataclass
class Job:
    """One CLI action started from the page, with its status, timing and report."""

    action: str
    project: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    status: str = "running"
    started: float = field(default_factory=time.time)
    finished: float | None = None
    report: dict | None = None

    def as_dict(self) -> dict:
        """The job as the JSON record the page shows."""
        return {
            "id": self.id,
            "action": self.action,
            "project": self.project,
            "status": self.status,
            "started": self.started,
            "finished": self.finished,
            "report": self.report,
        }


class JobRunner:
    """Run CLI actions in subprocesses, one at a time per project."""

    ACTIONS = {
        "verify": (),
        "route": ("--rounds", "10", "--seconds", "30"),
        "apply": (),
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

    def command(self, job: Job, run_id: str | None) -> list[str]:
        """The command line that runs a job.

        Inputs:
            job: Job to run.
            run_id: Routing preview to apply; used by the ``apply`` action only.
        Outputs:
            This process's executable, running ``autopcb`` unless frozen, with the
            workspace, extra options, project, action and the action's fixed arguments.
        """
        arguments = [
            *self.ACTIONS[job.action],
            *((run_id,) if job.action == "apply" else ()),
        ]
        invocation = [] if getattr(sys, "frozen", False) else ["-B", "-m", "autopcb"]
        return [
            sys.executable,
            *invocation,
            "--workspace",
            str(self.workspace.root),
            *self.extra,
            "--project",
            job.project,
            job.action,
            *arguments,
        ]

    @staticmethod
    def _progress(job: Job, line: str) -> bool:
        """Whether a line of a command's error output tells its progress.

        The open connections of a routing preview go in the report of the running job.
        """
        try:
            record = json.loads(line)
        except ValueError:
            return False
        if not isinstance(record, dict) or "event" not in record:
            return False
        if "preview_opens" in record:
            job.report = {"best_preview_opens": record["preview_opens"]}
        return True

    def _run(self, job: Job, run_id: str | None) -> None:
        """Run a job's command to completion and store its report.

        Outputs:
            None. The report is the JSON the command printed, or the last 2000 characters
            of its error output, without progress records, when it printed none. The
            status comes from the report and is ``failed`` when it has none or the command
            cannot run.
        """
        env = {
            **os.environ,
            "PYTHONPATH": os.pathsep.join(
                filter(None, (str(engine_path()), os.environ.get("PYTHONPATH")))
            ),
        }
        try:
            with (
                tempfile.TemporaryFile("w+", errors="replace") as output,
                subprocess.Popen(
                    self.command(job, run_id),
                    stdout=output,
                    stderr=subprocess.PIPE,
                    text=True,
                    errors="replace",
                    env=env,
                ) as process,
            ):
                notes = [
                    line for line in process.stderr if not self._progress(job, line)
                ]
                process.wait()
                output.seek(0)
                printed = output.read()
            job.report = (
                json.loads(printed)
                if printed.strip()
                else {"error": "".join(notes)[-2000:]}
            )
            # The page asks for every report again and again, and shows only the count.
            job.report.pop("open_items", None)
            job.status = job.report.get("status", "failed")
        except (OSError, ValueError) as error:
            job.report, job.status = {"error": str(error)}, "failed"
        job.finished = time.time()

    def start(self, action: str, project: str, run_id: str | None = None) -> Job:
        """Start a job on its own daemon thread.

        Inputs:
            action: One of ACTIONS.
            project: Project entry path.
            run_id: Routing preview to apply; required by ``apply``.
        Outputs:
            The running job. Raises ValueError for an unknown action or an apply without a
            run ID, and RuntimeError when the project already has a running job.
        """
        if action not in self.ACTIONS:
            raise ValueError(f"Unknown action: {action}")
        if action == "apply" and not run_id:
            raise ValueError("Apply needs the run ID of a routing preview")
        with self.lock:
            if any(
                job.project == project and job.finished is None
                for job in self.jobs.values()
            ):
                raise RuntimeError("A job is already running for this project")
            job = Job(action, project)
            self.jobs[job.id] = job
        threading.Thread(target=self._run, args=(job, run_id), daemon=True).start()
        return job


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
        print(f"autopcb serve: wrong access token from {client}", file=sys.stderr)


class ServeApp:
    """Answer the phone page's requests; transport-free so it is easy to test."""

    def __init__(
        self,
        workspace: Workspace,
        token: str,
        runner: JobRunner,
        cli: Path | None = None,
    ):
        """Inputs:
        workspace: Workspace to serve.
        token: Access token every request except the page must carry.
        runner: Runs the jobs.
        cli: KiCad CLI for board images; the discovered one when None.
        """
        self.workspace, self.token, self.runner, self.cli = (
            workspace,
            token,
            runner,
            cli,
        )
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

    def projects(self) -> list[dict]:
        """The workspace's projects as name and path."""
        return [
            {"name": entry.stem, "path": str(entry)}
            for entry in self.workspace.entries()
        ]

    def project(self, path: str) -> Path:
        """Resolve a path to one of the workspace's project entries.

        Outputs:
            The resolved entry. Raises LookupError when it is not in the workspace.
        """
        entry = Path(path).resolve()
        if entry not in self.workspace.entries():
            raise LookupError("That project is not in this workspace")
        return entry

    def board_svg(self, entry: Path) -> bytes:
        """Render a project's board as an SVG image with the KiCad CLI.

        Outputs:
            The SVG bytes of the copper, silkscreen and edge layers. The CLI is given 120
            s, and its failure is raised.
        """
        from core.toolchain import kicad_cli

        with tempfile.TemporaryDirectory(prefix="autopcb-serve-") as folder:
            target = Path(folder) / "board.svg"
            subprocess.run(
                [
                    str(self.cli or kicad_cli()),
                    "pcb",
                    "export",
                    "svg",
                    "--mode-single",
                    "--layers",
                    "F.Cu,B.Cu,F.Silkscreen,Edge.Cuts",
                    "--page-size-mode",
                    "2",
                    "--exclude-drawing-sheet",
                    "--output",
                    str(target),
                    str(entry.with_suffix(".kicad_pcb")),
                ],
                capture_output=True,
                check=True,
                timeout=120,
            )
            return target.read_bytes()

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
            return 200, "text/html; charset=utf-8", PAGE.read_bytes()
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
                    "version": installed_version(),
                    "api": 1,
                    "authorized": authorized,
                },
            )
        if silenced:
            return self.json(429, {"error": "Too many wrong tokens; wait a minute"})
        if not authorized:
            return self.json(
                401,
                {
                    "error": "Missing or wrong access token. Open the newest link "
                    "that autopcb serve prints."
                },
            )
        try:
            if method == "GET" and parts.path == "/api/projects":
                return self.json(200, {"projects": self.projects()})
            if method == "GET" and parts.path == "/api/jobs":
                return self.json(
                    200,
                    {
                        "jobs": [
                            job.as_dict() for job in reversed(self.runner.jobs.values())
                        ]
                    },
                )
            if method == "GET" and parts.path == "/api/board.svg":
                return (
                    200,
                    "image/svg+xml",
                    self.board_svg(self.project(query.get("project", [""])[0])),
                )
            if method == "POST" and parts.path == "/api/jobs":
                request = json.loads(body or b"{}")
                job = self.runner.start(
                    request.get("action", ""),
                    str(self.project(request.get("project", ""))),
                    request.get("run_id"),
                )
                return self.json(202, job.as_dict())
        except LookupError as error:
            return self.json(404, {"error": str(error)})
        except RuntimeError as error:
            return self.json(409, {"error": str(error)})
        except (ValueError, subprocess.SubprocessError) as error:
            return self.json(400, {"error": str(error)})
        return self.json(404, {"error": "Not found"})

    @staticmethod
    def json(status: int, payload: dict) -> tuple[int, str, bytes]:
        """A JSON response as a (status, content type, body) triple."""
        return status, "application/json", json.dumps(payload).encode()


class PairingCode:
    """Draw the pairing link as a QR code a phone camera or the AutoPCB app can read."""

    @staticmethod
    def draw(link: str) -> str | None:
        """Render the link as terminal text.

        Inputs:
            link: Pairing link from ``Server.url``.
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
        return buffer.getvalue()


class PrivateFile:
    """A file that only its owner can read: the TLS key or the access token."""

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

    Browsers drop the handshake while they show the self-signed certificate warning,
    and a client that speaks plain HTTP fails it; neither needs a traceback.
    """

    def server_bind(self) -> None:
        """Bind the address without the name lookup of ``HTTPServer``.

        Nothing here uses the host name, and looking it up holds the start for as
        long as the name server takes to answer.
        """
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def handle_error(self, request, client_address) -> None:
        """Log a failed TLS handshake or dropped connection; report anything else."""
        failure = sys.exc_info()[1]
        if isinstance(failure, (ssl.SSLError, ConnectionError)):
            print(
                f"Dropped a connection from {client_address[0]}: {failure}",
                file=sys.stderr,
                flush=True,
            )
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

    @property
    def url(self) -> str:
        """The pairing link: the address with the token, and any pin, in the fragment.

        A browser never sends the fragment to the server, so it stays out of logs.
        Over TLS the link is https and carries ``pin``, the certificate's SHA-256
        fingerprint, which the apps require the server to present.
        """
        host, port = self.http.server_address[:2]
        if self.pin:
            return f"https://{host}:{port}/#token={self.app.token}&pin={self.pin}"
        return f"http://{host}:{port}/#token={self.app.token}"

    def run(self) -> None:
        """Serve until interrupted, then close the socket."""
        try:
            self.http.serve_forever()
        finally:
            self.http.server_close()
