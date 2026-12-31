"""cli.py: the installed AutoPCB command and its machine-readable job interface.

Every action prints one JSON report on standard output. While ``route``, ``verify`` or
``export`` runs, it also prints its progress on standard error, one JSON record per
line. The process exits with 0 for a finished action, 2 for a blocked, stalled,
interrupted, failed or incomplete one, and 130 for a cancelled one.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import argparse
import contextlib
import errno
import importlib.util
import json
import os
from pathlib import Path
import signal
import sys

from autopcb import design, jobs
from autopcb.about import About
from autopcb.layout import Budget, Layout, MachineBudget
from autopcb.native import Native
from autopcb.workspace import UserData, Workspace
from core.project import ProjectPaths


class ProgressOutput:
    """Prints the progress of a job where the caller may read it."""

    def __call__(self, record: dict) -> None:
        """Print a progress record as one line of JSON on standard error.

        A caller that closed its end does not stop the job.
        """
        if sys.stderr:
            with contextlib.suppress(OSError):
                print(json.dumps(record), file=sys.stderr, flush=True)


class DefaultWorkspace:
    """Chooses the workspace folder that the desktop and the phone server open."""

    @staticmethod
    def select(requested: Path | None) -> Path:
        """The workspace folder for the desktop and the phone server.

        Inputs:
            requested: Workspace the user gave, or None.
        Outputs:
            The requested folder. Otherwise the current folder, or in a frozen build the
            per-user ``AutoPCB/Workspace`` folder, created when missing: under
            ``LOCALAPPDATA`` on Windows, ``~/Library/Application Support`` on macOS and
            ``XDG_DATA_HOME`` (default ``~/.local/share``) elsewhere. Raises ValueError
            when that folder cannot be created.
        """
        if requested is not None:
            return requested
        if not getattr(sys, "frozen", False):
            return Path(".")
        workspace = UserData()() / "Workspace"
        try:
            workspace.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            raise ValueError(
                f"Could not create the AutoPCB workspace at {workspace}: {error}"
            ) from error
        return workspace


class TcpPort:
    """Reads a TCP port from the command line."""

    def __call__(self, text: str) -> int:
        """The port number; raises ArgumentTypeError outside 0 to 65535."""
        if not text.isdecimal() or int(text) > 65535:
            raise argparse.ArgumentTypeError("the port is a number from 0 to 65535")
        return int(text)


class CommandParser:
    """Builds the command line of the ``autopcb`` command."""

    def __call__(self) -> argparse.ArgumentParser:
        """The argument parser of the ``autopcb`` command, with one subcommand per action."""
        root = argparse.ArgumentParser(
            prog="autopcb",
            description="Plan, check, and export native KiCad designs",
            # Keeps the lines of --version. The subcommands have the usual formatter.
            formatter_class=argparse.RawDescriptionHelpFormatter,
        )
        root.add_argument(
            "--workspace",
            type=Path,
            help="folder for config, data and results; by default the current one, "
            "and that of your user account for desktop and serve of an installed AutoPCB",
        )
        root.add_argument(
            "--project", type=Path, help="KiCad file or project directory"
        )
        root.add_argument("--version", action="version", version=About.VERSION_TEXT)
        root.add_argument(
            "--kicad-cli", type=Path, help="KiCad command-line tool to use"
        )
        root.add_argument(
            "--kicad-python", type=Path, help="Python that can import KiCad's pcbnew"
        )
        commands = root.add_subparsers(dest="action", required=True)
        commands.add_parser(
            "doctor", help="verify a matched KiCad CLI and native worker"
        ).add_argument("--output", type=Path, help="also write the report to this file")
        qualification = commands.add_parser(
            "qualify", help="exercise both reference boards on this installation"
        )
        qualification.add_argument(
            "--output",
            type=Path,
            required=True,
            help="new folder for cases and evidence",
        )
        self._budget(qualification, rounds=20, seconds=10)
        commands.add_parser("discover", help="list native project entries")
        propose = commands.add_parser(
            "propose", help="design from a requirements text file"
        )
        propose.add_argument(
            "requirements",
            type=Path,
            nargs="?",
            help="defaults to data/requirements.txt",
        )
        propose.add_argument(
            "--catalog",
            type=Path,
            help="component catalog; defaults to data/catalog.json, then the bundled one",
        )
        propose.add_argument(
            "--output", type=Path, help="defaults to results/proposals/PROPOSAL_ID.json"
        )
        propose.add_argument(
            "--schematic-draft", type=Path, help="also write a draft schematic here"
        )
        lookup = commands.add_parser(
            "lookup-sources", help="download only the public URLs in a proposal"
        )
        lookup.add_argument("proposal", type=Path, help="proposal file")
        lookup.add_argument(
            "--output", type=Path, help="defaults to results/sources/PROPOSAL_ID"
        )
        build = commands.add_parser(
            "create", help="create editable native files from an approved proposal"
        )
        build.add_argument("proposal", type=Path, help="proposal file")
        build.add_argument(
            "--approve", required=True, help="exact proposal ID from review"
        )
        destination = build.add_mutually_exclusive_group()
        destination.add_argument(
            "--output", type=Path, help="new project folder outside results/projects"
        )
        destination.add_argument("--name", help="project name under results/projects")
        commands.add_parser(
            "inspect",
            help="print the geometry of the saved board as JSON, for programs that "
            "draw it",
        )
        commands.add_parser(
            "verify", help="independent verification without changing the saved design"
        )
        review = commands.add_parser(
            "review", help="draft or attach the source-bound electrical review"
        )
        review.add_argument(
            "step",
            choices=("draft", "attach"),
            help="draft writes an unfilled report for the verified sources; "
            "attach records the finished report's SHA-256 in the project profile",
        )
        commands.add_parser(
            "configure-layout",
            help="write the starter routing policy that route would write, to review "
            "it first",
        )
        route = commands.add_parser("route", help="run a bounded layout preview")
        self._budget(route, rounds=10, seconds=30)
        reuse = route.add_mutually_exclusive_group()
        reuse.add_argument(
            "--resume",
            metavar="RUN_ID",
            help="continue this run with its remaining rounds",
        )
        reuse.add_argument(
            "--renew",
            metavar="RUN_ID",
            help="recheck this run's preview and continue it as a new run",
        )
        route.add_argument(
            "--allow-placement",
            action="store_true",
            help="let the search move the parts that the placement policy permits; "
            "a new policy also permits parts locked in KiCad",
        )
        route.add_argument(
            "--budget",
            choices=tuple(MachineBudget.PROFILES),
            default="standard",
            help="low: one search worker and twice the seconds per batch, "
            "for machines with 2 cores; with 4 GB of memory also give --memory-gib 2",
        )
        for name, description in (
            (
                "compare",
                "print the geometry of the saved and the previewed board as JSON, for "
                "programs that draw them",
            ),
            ("apply", "explicitly save a validated routing improvement"),
        ):
            commands.add_parser(name, help=description).add_argument(
                "run_id", help="run ID from the route report"
            )
        commands.add_parser(
            "undo",
            help="put back the board from before the last apply",
            description="Put back the board from before the last apply. Repeat it to go "
            "back further. A board that was changed after the apply stays as it is. The "
            "board that is replaced is kept as a copy, and the preview can be applied "
            "again.",
        ).add_argument(
            "copy",
            nargs="?",
            help="undo only the apply that kept this copy, its preimage in the report of "
            "apply or inspect",
        )
        compare_bench = commands.add_parser(
            "benchmark", help="measure two routing arms on identical copies"
        )
        arms = compare_bench.add_mutually_exclusive_group(required=True)
        arms.add_argument(
            "--baseline",
            type=Path,
            help="compare this AutoPCB checkout with the current engine",
        )
        arms.add_argument(
            "--refinement",
            action="store_true",
            help="compare greedy routing with recovery and rework",
        )
        self._budget(compare_bench, rounds=3, seconds=30, memory_gib=3)
        study = commands.add_parser(
            "placement-study",
            help="compare fixed placement with permitted moves under one budget",
        )
        self._budget(study, rounds=10, seconds=30, memory_gib=3)
        study.add_argument(
            "--output", type=Path, help="also write the report to this file"
        )
        export = commands.add_parser(
            "export", help="generate a local manufacturing package"
        )
        export.add_argument("--output", type=Path, help="defaults to results/exports")
        export.add_argument(
            "--draft",
            action="store_true",
            help="label package as draft and include blockers",
        )
        commands.add_parser(
            "desktop", help="start the AutoPCB desktop application"
        ).add_argument(
            "--from-kicad",
            action="store_true",
            help="open the board of the KiCad whose toolbar button started this",
        )
        serve = commands.add_parser(
            "serve", help="serve a phone-friendly page that runs jobs on this computer"
        )
        serve.add_argument(
            "--host",
            default="127.0.0.1",
            help="address to listen on; for a phone use a LAN or Tailscale address, or "
            "0.0.0.0 for every address of this computer",
        )
        serve.add_argument(
            "--port",
            type=TcpPort(),
            default=8765,
            help="port to listen on; 0 picks a free one",
        )
        serve.add_argument(
            "--new-token",
            action="store_true",
            help="replace the kept access token, so every paired phone must pair again",
        )
        campaign = commands.add_parser(
            "campaign", help="run a campaign in the workspace"
        )
        campaign.add_argument(
            "args",
            nargs=argparse.REMAINDER,
            help="new, show, add-move, add-grid, add-property, add-expression, preview "
            "or apply; add --help after one for its options",
        )
        legacy = commands.add_parser(
            "legacy", help="delegate to the existing run.py actions"
        )
        legacy.add_argument(
            "args",
            nargs=argparse.REMAINDER,
            help="run.py group, action and arguments; run it without arguments to list "
            "the groups",
        )
        return root

    @staticmethod
    def _budget(
        command: argparse.ArgumentParser,
        rounds: int,
        seconds: int,
        memory_gib: float | None = None,
    ) -> None:
        """Add the search budget options, with this command's defaults, to a parser."""
        command.add_argument(
            "--rounds",
            type=int,
            default=rounds,
            help="most routing rounds to run, besides those of differential pairs (default: %(default)s)",
        )
        command.add_argument(
            "--seconds",
            type=int,
            default=seconds,
            help="search seconds per batch of nets; a round that plans the whole "
            "board gets them for every 15 nets (default: %(default)s)",
        )
        command.add_argument(
            "--memory-gib",
            type=float,
            default=memory_gib,
            help="memory limit in GiB, from 2 to 6 (default: "
            + (
                "%(default)s)"
                if memory_gib
                else "half of the available memory, at least 2)"
            ),
        )


parser = CommandParser()


class ActionRunner:
    """Runs one action that reports a JSON record."""

    @staticmethod
    def _proposal(path: Path) -> dict:
        """Read a proposal file; raises ValueError when it is not a JSON object."""
        proposal = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(proposal, dict):
            raise ValueError(f"{path} is not a proposal: it holds no JSON object")
        return proposal

    def __call__(self, args) -> dict:
        """Run one action and return its JSON report.

        Inputs:
            args: Parsed command line; ``args.action`` selects the action.
        Outputs:
            The report of the action. Raises OSError, RuntimeError, ValueError, KeyError or
            TypeError when the action cannot finish; the command turns those into a
            blocked report.
        """
        workspace = Workspace(args.workspace or Path("."))
        if args.action == "qualify":
            from autopcb.qualification import Qualification

            return Qualification.run(
                args.output,
                cli=args.kicad_cli,
                python=args.kicad_python,
                rounds=args.rounds,
                seconds=args.seconds,
                memory_gib=args.memory_gib,
            )
        if args.action == "discover":
            entries = (
                workspace.entries()
                if args.project is None
                else ProjectPaths.entries(
                    args.project if args.project.is_dir() else args.project.parent
                )
            )
            return {
                "schema_version": 1,
                "kind": "project_discovery",
                "status": "ok",
                "entries": [str(path) for path in entries],
            }
        if args.action == "propose":
            requirements = args.requirements or workspace.requirements
            default_catalog = workspace.data / "catalog.json"
            selected = args.catalog or (
                default_catalog if default_catalog.is_file() else None
            )
            proposal = design.propose(
                requirements.read_text(encoding="utf-8-sig"), catalog_file=selected
            )
            if args.output:
                jobs.write_json(args.output, proposal)
            else:
                output = (
                    workspace.results
                    / "proposals"
                    / (proposal["proposal_id"] + ".json")
                )
                output.parent.mkdir(parents=True, exist_ok=True)
                try:
                    jobs.write_json(output, proposal)
                except FileExistsError:
                    if json.loads(output.read_text(encoding="utf-8")) != proposal:
                        raise ValueError(
                            f"Stored proposal differs from the current result: {output}"
                        )
            if args.schematic_draft and proposal["status"] == "proposed":
                document, _library, _links = design.schematic(
                    proposal, args.schematic_draft.stem
                )
                with args.schematic_draft.open(
                    "x", encoding="utf-8", newline="\n"
                ) as handle:
                    handle.write(document)
            return proposal
        if args.action == "lookup-sources":
            from autopcb.research import SourceLookup

            proposal = self._proposal(args.proposal)
            design.validated(proposal, proposal.get("proposal_id"))
            output = args.output
            if output is None:
                output = workspace.results / "sources" / proposal["proposal_id"]
                output.parent.mkdir(parents=True, exist_ok=True)
            return SourceLookup.run(proposal, output)
        if args.action == "review":
            project = workspace.project(args.project)
            storage = workspace.storage(project.entry)
            step = (
                jobs.ReviewDraft.draft
                if args.step == "draft"
                else jobs.ReviewDraft.attach
            )
            return step(project, storage)
        native = Native.discover(cli=args.kicad_cli, python=args.kicad_python)
        if args.action == "doctor":
            report = {
                "schema_version": 1,
                "kind": "doctor",
                "status": "ok",
                **native.status(),
                "pairing_qr": importlib.util.find_spec("segno") is not None,
            }
            if args.output:
                jobs.write_json(args.output, report)
            return report
        defaults = workspace.config / "routing.defaults.json"
        if args.action == "create":
            proposal = self._proposal(args.proposal)
            body = design.validated(proposal, args.approve)
            target = args.output or workspace.project_output(
                args.name or body["design"]
            )
            return jobs.build(
                native,
                proposal,
                args.approve,
                target,
                defaults=defaults,
                storage=workspace.storage(target / f"{target.name}.kicad_pro"),
            )
        project = workspace.project(args.project)
        storage = workspace.storage(project.entry)
        if args.action == "inspect":
            return jobs.inspect(native, project, storage)
        if args.action == "verify":
            report = jobs.verify(
                native, project, storage=storage, watch=ProgressOutput()
            )
            target = storage.results / "verification.json"
            jobs.publish_report(target, report)
            return {**report, "report": str(target)}
        if args.action == "configure-layout":
            return Layout(native, project, storage).policy(defaults=defaults)
        if args.action == "route":
            return Layout(native, project, storage).preview(
                rounds=args.rounds,
                seconds=args.seconds,
                memory_gib=args.memory_gib,
                resume=args.resume,
                renew=args.renew,
                allow_placement=args.allow_placement,
                machine=MachineBudget(args.budget),
                defaults=defaults,
                watch=ProgressOutput(),
            )
        if args.action == "compare":
            return Layout(native, project, storage).compare(args.run_id)
        if args.action == "apply":
            return Layout(native, project, storage).apply(args.run_id)
        if args.action == "undo":
            return Layout(native, project, storage).undo(args.copy)
        if args.action == "benchmark":
            from autopcb.benchmark import Benchmark

            budget = Budget(args.rounds, args.seconds, args.memory_gib)
            if args.refinement:
                return Benchmark.refinement(native, project, budget, storage).run()
            return Benchmark.versions(
                native, project, args.baseline, budget, storage
            ).run()
        if args.action == "placement-study":
            from autopcb.placement_study import PlacementStudy

            budget = Budget(args.rounds, args.seconds, args.memory_gib)
            report = PlacementStudy(native, project, budget, storage, defaults).run()
            if args.output:
                jobs.write_json(args.output, report)
            return report
        target = args.output or workspace.export_output(project, args.draft)
        return {
            **jobs.export(
                native,
                project,
                target,
                draft=args.draft,
                storage=storage,
                watch=ProgressOutput(),
            ),
            "package": str(target.resolve()),
        }


run_action = ActionRunner()


class AutoPcbCommand:
    """The ``autopcb`` command line: runs one action and prints its report."""

    EXIT_CODES = {
        "blocked": 2,
        "stalled": 2,
        "interrupted": 2,
        "failed": 2,
        "qualification_incomplete": 2,
        "cancelled": 130,
    }

    @staticmethod
    def _stop(_signal, _frame) -> None:
        """Turn a termination signal into a KeyboardInterrupt so a job can clean up."""
        raise KeyboardInterrupt

    @staticmethod
    def _desktop(command: argparse.ArgumentParser, args) -> int:
        """Start the desktop application.

        Inputs:
            command: Parser that reports a workspace that cannot be created.
            args: Parsed command line.
        Outputs:
            The desktop application's exit status. Raises ValueError when PySide6
            cannot be loaded.
        """
        try:
            from autopcb.desktop import main as launch
        except ImportError as error:
            raise ValueError(
                f'The desktop application needs "autopcb[desktop]": {error}'
            ) from error
        try:
            workspace = DefaultWorkspace.select(args.workspace)
        except ValueError as error:
            command.error(str(error))
        return launch(
            args.project or workspace,
            args.kicad_cli,
            args.kicad_python,
            workspace=workspace,
            from_kicad=args.from_kicad,
        )

    @staticmethod
    def _campaign(args) -> int:
        """Run a campaign command with the project's storage variables set.

        Inputs:
            args: Parsed command line; the campaign arguments follow the project.
        Outputs:
            The campaign command's exit status. The environment is restored
            afterwards.
        """
        from core.launcher import main as legacy

        try:
            workspace = Workspace(args.workspace)
            project = workspace.project(args.project)
            variables = workspace.storage(project.entry).environment(project.entry)
        except (OSError, ValueError) as error:
            parser().error(str(error))
        previous = {key: os.environ.get(key) for key in variables}
        os.environ.update(variables)
        try:
            prefix = ["--project", str(project.entry)]
            if args.kicad_python:
                prefix.extend(("--kicad-python", str(args.kicad_python)))
            return legacy([*prefix, "campaign", *args.args])
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

    @staticmethod
    def _legacy(args) -> int:
        """Pass the remaining arguments to the existing ``run.py`` actions.

        Inputs:
            args: Parsed command line.
        Outputs:
            The action's exit status.
        """
        from core.launcher import main as legacy

        prefix = ["--project", str(args.project or args.workspace)]
        if args.kicad_python:
            prefix.extend(("--kicad-python", str(args.kicad_python)))
        return legacy([*prefix, *args.args])

    @staticmethod
    def _serve(args) -> int:
        """Serve the phone page until interrupted, telling its link first.

        Inputs:
            args: Parsed command line with the project, host, port and new-token switch.
        Outputs:
            0 after the server stops. The link holds the access token, so only a
            terminal is told it, with its QR code; other output gets the name of a
            private file in the workspace that holds it while the server runs. The
            page lists the project given with
            ``--project`` before those of the workspace. An address beyond this
            computer is served over TLS with the certificate kept in the per-user
            AutoPCB folder. The access token is kept there too, and replaced only once
            the port is bound. Over plain HTTP beyond this computer, or when the folder
            cannot be written, the run uses a token of its own and leaves any kept one
            alone. Raises ValueError without a workspace, and OSError when the port
            cannot be bound, a new token was asked for and cannot be kept, or the link
            cannot be written to its file.
        """
        from autopcb.serve import (
            JobRunner,
            LinkNotice,
            PairingCode,
            ServeApp,
            ServeCertificate,
            ServeToken,
            Server,
        )

        workspace = Workspace(DefaultWorkspace.select(args.workspace))
        chosen = workspace.project(args.project).entry if args.project else None
        if chosen and not chosen.is_file():
            raise ValueError(f"There is no KiCad project at {args.project}")
        extra = tuple(
            item
            for flag, value in (
                ("--kicad-cli", args.kicad_cli),
                ("--kicad-python", args.kicad_python),
            )
            if value
            for item in (flag, str(value))
        )
        folder = UserData()() / "serve"
        certificate, kept = ServeCertificate(folder), ServeToken(folder)
        local = certificate.local(args.host)
        secure = not local and certificate()
        app = ServeApp(
            workspace,
            kept.make(),
            JobRunner(workspace, extra),
            chosen,
        )
        server = Server(app, args.host, args.port, certificate if secure else None)
        lifetime = "The link stops working when this server stops."
        if local or secure:
            try:
                app.token = kept.new() if args.new_token else kept()
                lifetime = (
                    "The link works until you run autopcb serve --new-token, which "
                    "makes every paired phone pair again. A server that is already "
                    "running keeps its old token until it is restarted."
                )
            except OSError as error:
                if args.new_token:
                    server.http.server_close()
                    raise
                lifetime += f" Its access token could not be kept: {error}"
        reader = (
            "this computer. A phone needs --host with this computer's LAN or "
            "Tailscale address"
            if local
            else "your phone"
        )
        notice = LinkNotice(server, workspace)
        terminal = bool(sys.stdout and sys.stdout.isatty())
        try:
            told = notice(reader, terminal)
        except OSError:
            server.http.server_close()
            raise
        print(f"AutoPCB is serving {workspace.root}. {told}", flush=True)
        if server.pin:
            print(
                "A browser warns about the self-signed certificate; the AutoPCB apps "
                f"trust only its fingerprint {server.pin}.",
                flush=True,
            )
        elif not local:
            print(
                'Install "autopcb[phone]" to serve this address over TLS; until then '
                "the access token crosses the network in plain text, so this run "
                "uses a token that is not kept.",
                flush=True,
            )
        print(lifetime, flush=True)
        if terminal and not local:
            # An older Windows console would print the escape codes; it is dark anyway.
            code = PairingCode.draw(server.url, os.name == "posix")
            # A terminal with another character set cannot hold the code's blocks.
            with contextlib.suppress(UnicodeEncodeError):
                print(
                    code
                    or 'Install "autopcb[phone]" to also print this link as a QR code.',
                    flush=True,
                )
        try:
            server.run()
        except KeyboardInterrupt:
            pass
        finally:
            notice.remove()
        return 0

    def _report(self, args) -> int:
        """Run an action and print its report.

        Inputs:
            args: Parsed command line.
        Outputs:
            The exit status for the report's status, from EXIT_CODES; 0 when the
            status is not listed. An error or an interrupt becomes a blocked or
            cancelled report.
        """
        try:
            report = run_action(args)
        except (OSError, RuntimeError, ValueError, KeyError, TypeError) as error:
            report = self._blocked(args.action, error)
        except KeyboardInterrupt as error:
            report = {
                "schema_version": 1,
                "kind": args.action,
                "status": "cancelled",
                **self._left(args.action, error),
            }
        return self._print(report)

    @staticmethod
    def _left(action: str, error: BaseException) -> dict:
        """The report fields naming what a route that ended with ``error`` left behind.

        They are the run to resume and a new routing policy, if any. Other actions route
        private copies, which are gone when they end.
        """
        fields = ("resume_run_id", "created_policy") if action == "route" else ()
        return {name: left for name in fields if (left := getattr(error, name, None))}

    @classmethod
    def _blocked(cls, action: str, error: Exception) -> dict:
        """The report of an action that an error stopped."""
        return {
            "schema_version": 1,
            "kind": action,
            "status": "blocked",
            "error": str(error),
            **cls._left(action, error),
        }

    def _print(self, report: dict) -> int:
        """Print a report and return the exit status that belongs to it."""
        try:
            print(
                json.dumps(report, ensure_ascii=True, indent=2, allow_nan=False),
                flush=True,
            )
        except OSError as error:
            # The reader closed early, which Windows reports as an invalid argument.
            if error.errno not in (errno.EPIPE, errno.EINVAL):
                raise
            # Python flushes again at exit, which must not fail.
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return self.EXIT_CODES.get(report["status"], 0)

    def __call__(self, argv: list[str] | None = None) -> int:
        """Parse the command line and run the action it names.

        Inputs:
            argv: Command-line arguments; the process arguments when None.
        Outputs:
            The exit status of the action. A termination signal or a closed terminal
            cancels the action.
        """
        signal.signal(signal.SIGTERM, self._stop)
        hangup = getattr(signal, "SIGHUP", None)
        if hangup and signal.getsignal(hangup) != signal.SIG_IGN:
            signal.signal(hangup, self._stop)
        command = parser()
        args = command.parse_args(argv)
        if args.action == "desktop":
            try:
                return self._desktop(command, args)
            except ValueError as error:
                return self._print(self._blocked("desktop", error))
        try:
            Native.prepare_tools()
        except OSError as error:
            command.error(f"Could not restore Windows library search paths: {error}")
        if args.action == "serve":
            try:
                return self._serve(args)
            except (OSError, ValueError) as error:
                return self._print(self._blocked("serve", error))
        args.workspace = args.workspace or Path(".")
        if args.action == "campaign":
            return self._campaign(args)
        if args.action == "legacy":
            return self._legacy(args)
        return self._report(args)


main = AutoPcbCommand()


class DesktopCommand:
    """Entry point of the windowed ``autopcb-desktop`` launcher."""

    def __call__(self) -> int:
        """Start the desktop application as ``autopcb desktop`` would."""
        return main(["desktop"])


desktop_main = DesktopCommand()


if __name__ == "__main__":
    raise SystemExit(main())
