#!/usr/bin/env python3
"""launcher.py: dispatch AutoPCB checks, review tools, and guarded editing utilities.

Every action is a small module. The launcher chooses the project, the Python
runtime and the default arguments, then runs the module as a child process, so
the module's own help and safety checks stay in force.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from autopcb.native import engine_path
from core.compat import file_sha256
from core.paths import default_project
from core.console import Console, add_output_arguments
from typing import Iterable, Literal, TextIO

from core.project import ENTRY_ENV, ProjectPaths
from core.toolchain import kicad_cli, native_python_candidates

SCRIPTS = engine_path()
DEFAULT_PROJECT = default_project(__file__)


class DefaultKicadPython:
    """Chooses the Python runtime for operations that need ``pcbnew``."""

    def __call__(self) -> Path:
        """The first Python runtime found beside KiCad's CLI, or this Python when none is."""
        values = native_python_candidates(kicad_cli.locate(None))
        return values[0] if values else Path(sys.executable)


class SubprocessEnvironment:
    """Builds the environment for child processes."""

    def __call__(self) -> dict[str, str]:
        """A copy of the environment with the scripts folder first on PYTHONPATH and bytecode writing off."""
        env = os.environ.copy()
        old_path = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = str(SCRIPTS) + (os.pathsep + old_path if old_path else "")
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        return env


subprocess_env = SubprocessEnvironment()
default_kicad_python = DefaultKicadPython()


class DocumentPython:
    """Finds a Python that can run the PDF tests."""

    @staticmethod
    def has_dependency(python: Path) -> bool:
        """Check the actual interpreter used for the document tests."""
        try:
            result = subprocess.run(
                [
                    str(python),
                    "-B",
                    "-c",
                    "import importlib.util, sys; sys.exit(importlib.util.find_spec('markdown_it') is None)",
                ],
                cwd=SCRIPTS,
                env=subprocess_env(),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
                check=False,
                creationflags=0x08000000 if os.name == "nt" else 0,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        return result.returncode == 0

    def __call__(self, requested: Path | None) -> Path:
        """Prefer an explicit runtime, otherwise find a usable local interpreter."""
        if requested is not None:
            if not requested.is_file():
                raise ValueError(f"PDF-test Python runtime not found: {requested}")
            candidates = [requested]
        else:
            candidates = [Path(sys.executable)]
            for name in ("python", "python3"):
                located = shutil.which(name)
                if located:
                    candidates.append(Path(located))
        seen = set()
        for candidate in candidates:
            resolved = candidate.resolve()
            if resolved in seen or not resolved.is_file():
                continue
            seen.add(resolved)
            if self.has_dependency(resolved):
                return resolved
        raise ValueError(
            "PDF tests require a Python interpreter with markdown-it-py; "
            "install it or select one with --document-python."
        )


resolve_document_python = DocumentPython()


@dataclass(frozen=True)
class ActionSpec:
    """Describe one user-selected action without running it."""

    module: str
    runtime: Literal["python", "kicad"]
    mode: Literal[
        "board",
        "schematic",
        "schematic_check",
        "project",
        "check_nets",
        "pcb_nets",
        "campaign",
        "none",
    ]

    def __post_init__(self) -> None:
        """Raise ValueError for an unsupported runtime or mode."""
        if self.runtime not in {"python", "kicad"}:
            raise ValueError(f"Unsupported action runtime: {self.runtime}")
        if self.mode not in {
            "board",
            "schematic",
            "schematic_check",
            "project",
            "check_nets",
            "pcb_nets",
            "campaign",
            "none",
        }:
            raise ValueError(f"Unsupported action mode: {self.mode}")


# Each operation is one small module. Arguments after the action go directly
# to that module, so its own help and safety checks remain available.
ACTIONS = {
    "campaign": {
        name: ActionSpec("core.campaign_cli", "kicad", "campaign")
        for name in (
            "new",
            "show",
            "add-move",
            "add-grid",
            "add-property",
            "add-expression",
            "preview",
            "apply",
        )
    },
    "library": {
        name: ActionSpec("core.library_campaign_cli", "kicad", "campaign")
        for name in ("preview", "apply")
    },
    "check": {
        "code": ActionSpec("verification.audit_code_health", "python", "project"),
        "libraries": ActionSpec(
            "verification.audit_kicad_libraries", "python", "project"
        ),
        "object": ActionSpec("verification.inspect_kicad_object", "python", "project"),
        "tools": ActionSpec("verification.inspect_kicad_toolchain", "kicad", "project"),
        "power": ActionSpec("verification.audit_pcb_power_terminals", "kicad", "board"),
        "placement": ActionSpec("verification.audit_pcb_courtyards", "kicad", "board"),
        "islands": ActionSpec("verification.audit_pcb_net_islands", "kicad", "board"),
        "nets": ActionSpec("pcb.reconcile_named_nets", "kicad", "check_nets"),
        "routing": ActionSpec("verification.audit_pcb_routing_style", "kicad", "board"),
        "conflicts": ActionSpec("verification.inspect_pcb_copper", "kicad", "board"),
        "erc": ActionSpec("verification.audit_schematic_erc", "python", "project"),
    },
    "review": {
        "render": ActionSpec("review.render_views", "kicad", "project"),
    },
    "schematic": {
        "labels-deduplicate": ActionSpec(
            "sch.deduplicate_labels", "python", "schematic_check"
        ),
        "labels-orient": ActionSpec(
            "sch.orient_passive_labels", "python", "schematic_check"
        ),
        "no-connects": ActionSpec(
            "sch.repair_no_connects", "python", "schematic_check"
        ),
        "format": ActionSpec("sch.normalize_indentation", "python", "schematic_check"),
        "sync-one": ActionSpec("sch.sync_single_symbol", "python", "schematic"),
    },
    "pcb": {
        "branch-widths": ActionSpec("pcb.branch_widths", "kicad", "project"),
        "impedance": ActionSpec("pcb.impedance", "kicad", "project"),
        "repair-widths": ActionSpec("pcb.width_repair", "kicad", "project"),
        "clean-silkscreen": ActionSpec("pcb.silkscreen", "kicad", "project"),
        "repair-drc": ActionSpec("pcb.drc_cleanup", "kicad", "project"),
        "nets": ActionSpec("pcb.reconcile_named_nets", "kicad", "pcb_nets"),
        "move": ActionSpec("pcb.drag_routed_footprints", "kicad", "board"),
        "replace-connector": ActionSpec(
            "pcb.replace_connector_footprint", "kicad", "board"
        ),
        "plan-route": ActionSpec("pcb.route_cli", "kicad", "project"),
        "plan-batch": ActionSpec("pcb.route_batch", "kicad", "project"),
        "plan-nets": ActionSpec("pcb.net_routing.cli", "kicad", "project"),
        "autoroute": ActionSpec("pcb.net_routing.autoroute_cli", "kicad", "project"),
        "move-text": ActionSpec("pcb.footprint_text", "kicad", "project"),
        "optimize": ActionSpec("pcb.joint_optimizer", "kicad", "project"),
        "sync-net-aliases": ActionSpec(
            "pcb.net_routing.alias_reconcile", "kicad", "project"
        ),
        "save-working-preview": ActionSpec(
            "pcb.net_routing.working_save", "kicad", "project"
        ),
        "zone-stitch": ActionSpec("pcb.net_routing.zone_stitch", "kicad", "project"),
        "via-prune": ActionSpec("pcb.net_routing.via_prune", "kicad", "project"),
    },
    "docs": {
        "build-pdf": ActionSpec("utils.build_pdf", "python", "project"),
    },
    "apps": {
        "texts": ActionSpec("utils.app_texts", "python", "none"),
    },
    "demo": {
        "record": ActionSpec("demo.record_run", "python", "none"),
        "film": ActionSpec("demo.board_film", "python", "none"),
        "turn": ActionSpec("demo.turntable", "python", "none"),
        "window": ActionSpec("demo.window_pictures", "python", "none"),
    },
}


class ProjectStatus:
    """Reports whether a project's KiCad files are saved."""

    def __call__(
        self, project: Path, *, json_mode: bool = False, verbose: bool = False
    ) -> int:
        """Print the status of a project's saved KiCad files.

        Inputs:
            project: Project folder or KiCad file.
            json_mode: Print the raw record as JSON, with the hash of each file.
            verbose: Also print the project path.
        Outputs:
            Exit status 0, or 2 when the project lacks its native PCB or schematic.
            The report covers the files only; it does not establish electrical,
            physical or factory readiness.
        """
        paths = ProjectPaths(project)
        project = paths.root
        sources = paths.sources
        if not all(path.is_file() for path in (paths.board, paths.schematic)):
            print(
                f"Project is missing its native PCB or schematic: {project}",
                file=sys.stderr,
            )
            return 2
        hashes = {path.name: file_sha256(path) for path in sources if path.is_file()}

        def display(console: Console, record: dict) -> None:
            """Print the status heading and its rows."""
            console.heading("AutoPCB | Project status")
            console.rows([("Saved KiCad files", "Present")])
            if console.verbose:
                console.line("Project: " + record["project"])
            console.line(record["note"])

        Console(json_mode=json_mode, verbose=verbose).result(
            {
                "project": str(project),
                "source_sha256": hashes,
                "note": (
                    "File status only; electrical, physical, and "
                    "factory readiness are not established."
                ),
            },
            display,
        )
        return 0


show_status = ProjectStatus()


class LauncherParser:
    """Builds the launcher's command line."""

    def __call__(self) -> argparse.ArgumentParser:
        """The argument parser: global options, ``status``, ``test`` and one subcommand group per action group."""
        parser = argparse.ArgumentParser(
            description=(
                "AutoPCB project tools. Use an action followed by --help for its arguments."
            ),
            formatter_class=argparse.RawDescriptionHelpFormatter,
            epilog="""Examples (from scripts):
  python run.py status
  python run.py check placement
  python run.py check nets
  python run.py review render --out path/to/new-folder
  python run.py campaign new --name "Test point grid"
  python run.py campaign preview 20261027_120000.json --diff
  python run.py pcb plan-route --config path/to/route.json
  python run.py pcb plan-batch --config path/to/routes.json --validate
  python run.py pcb plan-nets --config path/to/nets.json --validate
  python run.py test

Use an action followed by --help for its arguments, for example:
  python run.py pcb move --help

Choose a native project file with --project when a directory has multiple designs. PCB operations use
KiCad's bundled Python; set KICAD_PYTHON or pass --kicad-python if needed.
Campaign JSON files live in config/campaigns. Applying one requires the source
and campaign hashes from its preview and refuses to overwrite an open KiCad document.
Library campaigns use library preview FILE --document PATH --diff; applying one
requires the preview hash. Validation uses temporary KiCad exports.
Schematic actions change nothing without --apply.
""",
        )
        parser.add_argument(
            "--project",
            type=Path,
            default=DEFAULT_PROJECT,
            help="native KiCad project file or directory",
        )
        parser.add_argument(
            "--kicad-python",
            type=Path,
            default=default_kicad_python(),
            help="KiCad bundled Python, used for PCB-dependent operations",
        )
        groups = parser.add_subparsers(dest="group", required=True)
        status = groups.add_parser(
            "status", help="show whether the project's KiCad files are saved"
        )
        add_output_arguments(status)
        test = groups.add_parser(
            "test", help="run the isolated script regression tests"
        )
        test.add_argument(
            "modules",
            nargs="*",
            metavar="MODULE",
            help="test module to run alone, such as test_serve",
        )
        test.add_argument("-v", "--verbose", action="store_true", help="list each test")
        test.add_argument(
            "--all-warnings",
            action="store_true",
            help="show every repeated KiCad warning",
        )
        test.add_argument(
            "--shard",
            type=TestShard,
            metavar="K/N",
            help="run only part K of the test modules split N ways",
        )
        test.add_argument(
            "--document-python",
            type=Path,
            help="Python with markdown-it-py for PDF tests (auto-detected by default)",
        )
        for group, entries in ACTIONS.items():
            if group == "campaign":
                group_parser = groups.add_parser(
                    group,
                    help="configure and preview source-bound KiCad edits",
                    formatter_class=argparse.RawDescriptionHelpFormatter,
                    description="Timestamped JSON campaigns live in config/campaigns.",
                    epilog=(
                        'Example: create one with campaign new --name "Test points";\n'
                        "use campaign add-move or add-grid, then campaign preview FILE --diff.\n"
                        "To apply, provide the document and both hashes from the preview:\n"
                        "  campaign apply FILE --document pcb --expected-sha256 SOURCE_HASH "
                        "--expected-campaign-sha256 CAMPAIGN_HASH\n"
                        "Each apply edits one document; position edits do not drag copper.\n"
                        "Use an action followed by --help for all its options."
                    ),
                )
            else:
                aliases = ["sch"] if group == "schematic" else []
                group_parser = groups.add_parser(
                    group, aliases=aliases, help=f"{group} actions"
                )
            actions = group_parser.add_subparsers(dest="action", required=True)
            for name in entries:
                actions.add_parser(name, add_help=False)
        return parser


build_parser = LauncherParser()


class CommandFor:
    """Turns a parsed action into the command that runs it."""

    @staticmethod
    def caller_relative_configs(arguments: list[str], caller: Path) -> list[str]:
        """Preserve the terminal's relative paths when a module runs elsewhere."""
        result = list(arguments)
        for index, argument in enumerate(result):
            if argument == "--config" and index + 1 < len(result):
                value = result[index + 1]
                if (
                    value
                    and not value.startswith("-")
                    and not Path(value).is_absolute()
                ):
                    result[index + 1] = str(caller / value)
            elif argument.startswith("--config="):
                value = argument.partition("=")[2]
                if value and not Path(value).is_absolute():
                    result[index] = f"--config={caller / value}"
        return result

    def __call__(
        self, args: argparse.Namespace, forwarded: list[str], *, env: dict | None = None
    ) -> list[str]:
        """The command line that runs one action.

        Inputs:
            args: Parsed arguments naming the group and action.
            forwarded: Arguments after the action, passed through to the module.
            env: Environment to receive the selected entry file, when given.
        Outputs:
            The runtime, ``-B -m`` and the module, the mode's default arguments, then
            the forwarded arguments. Raises ValueError for a check action given
            ``--apply`` or an unsupported mode.
        """
        group = "schematic" if args.group == "sch" else args.group
        action = ACTIONS[group][args.action]
        module, runtime, mode = action.module, action.runtime, action.mode
        if forwarded and forwarded[0] == "--":
            forwarded = forwarded[1:]
        selected_project = args.project
        if mode in ("project", "campaign"):
            remaining = []
            index = 0
            while index < len(forwarded):
                item = forwarded[index]
                if (
                    item == "--project"
                    and index + 1 < len(forwarded)
                    and not forwarded[index + 1].startswith("-")
                ):
                    selected_project = Path(forwarded[index + 1])
                    index += 2
                    continue
                if item.startswith("--project=") and item.partition("=")[2]:
                    selected_project = Path(item.partition("=")[2])
                    index += 1
                    continue
                remaining.append(item)
                index += 1
            forwarded = remaining
        if not selected_project.is_absolute():
            selected_project = Path.cwd() / selected_project
        paths = ProjectPaths(selected_project)
        if env is not None:
            env[ENTRY_ENV] = str(paths.entry)
        project = paths.root
        board = str(paths.board)
        schematic = str(paths.schematic)
        if args.group == "pcb" and args.action in {
            "plan-route",
            "plan-batch",
            "plan-nets",
            "optimize",
        }:
            forwarded = self.caller_relative_configs(forwarded, Path.cwd())
        if args.group == "check" and "--apply" in forwarded:
            raise ValueError(
                "Check actions are read-only; use the corresponding pcb or "
                "schematic action for an explicit edit."
            )
        if mode == "board":
            defaults = [board]
        elif mode in ("schematic", "schematic_check"):
            defaults = [schematic]
            if mode == "schematic_check" and not any(
                x in forwarded
                for x in ("--check", "--apply", "--output", "--help", "-h")
            ):
                defaults.append("--check")
        elif mode == "project":
            defaults = ["--project", str(project)]
        elif mode == "campaign":
            defaults = ["--project", str(project), args.action]
        elif mode in ("check_nets", "pcb_nets"):
            defaults = ["--board", board, "--schematic", schematic]
            if mode == "check_nets" or not any(
                x in forwarded for x in ("--dry-run", "--apply", "--help", "-h")
            ):
                defaults.append("--dry-run")
        elif mode == "none":
            defaults = []
        else:
            raise ValueError(f"Unsupported action mode: {mode}")
        # An installed AutoPCB is a program, not a Python that can run a module.
        kicad = runtime == "kicad" or getattr(sys, "frozen", False)
        executable = str(args.kicad_python if kicad else Path(sys.executable))
        return [executable, "-B", "-m", module, *defaults, *forwarded]


command_for = CommandFor()


# Seconds that the slow test modules took on GitHub's Intel Mac in December 2026, so
# that shards can be balanced. Every other module counts as a quick one, so a new module
# needs no entry; one that turns slow gets one.
SLOW_TEST_MODULES_S = {
    "test_autoroute_single": 750,
    "test_pair_tree": 740,
    "test_take_back": 610,
    "test_autoroute_controller": 390,
    "test_mend": 350,
    "test_route_optimizer": 330,
    "test_coupled_pairs": 240,
    "test_culprits": 200,
    "test_product": 170,
    "test_joint_plan": 140,
    "test_autoroute_rework": 120,
    "test_open_editor": 110,
    "test_rule_regions": 110,
    "test_autoroute_batch": 90,
    "test_cut_certificate": 80,
    "test_pair_leg": 80,
    "test_autoroute_relocation": 60,
    "test_autoroute_renewal": 50,
}
QUICK_TEST_MODULE_S = 6


class TestShard:
    """One of N parts of the regression test modules, for running the suite in parallel."""

    def __init__(self, value: str):
        """Parse ``K/N``.

        Raises ValueError unless K and N are whole numbers with 1 <= K <= N.
        """
        part, _, count = value.partition("/")
        self.part, self.count = int(part), int(count)
        if not 1 <= self.part <= self.count:
            raise ValueError(f"Shard {value} is not K/N with 1 <= K <= N")

    def modules(self, folder: Path) -> list[str]:
        """The test modules of this part, as module names in the order they run.

        Each module goes, slowest first, to the part with the least time so far, so that
        the parts take about as long and every module is in exactly one of them.
        """
        times = {
            path.stem: SLOW_TEST_MODULES_S.get(path.stem, QUICK_TEST_MODULE_S)
            for path in folder.glob("test_*.py")
        }
        parts = [[] for _ in range(self.count)]
        for name in sorted(times, key=lambda name: (-times[name], name)):
            min(parts, key=lambda part: sum(map(times.get, part))).append(name)
        return [f"verification.{name}" for name in sorted(parts[self.part - 1])]


class RegressionRun:
    """Streams the regression tests and summarizes KiCad's repeated image-handler notice."""

    @staticmethod
    def relay(lines: Iterable[str], output: TextIO) -> None:
        """Retain test results and warnings while summarizing one repeated KiCad message."""
        duplicate_count = 0
        for line in lines:
            repeated_warning = line.startswith(
                "Adding duplicate image handler for '"
            ) and line.rstrip("\r\n").endswith("'")
            if repeated_warning:
                duplicate_count += 1
                if duplicate_count > 1:
                    continue
            output.write(line)
            output.flush()
        if duplicate_count > 1:
            output.write(
                f"KiCad emitted {duplicate_count - 1} further duplicate image-handler messages.\n"
            )
            output.flush()

    def __call__(self, command: list[str]) -> int:
        """Stream regression results without retaining or repeating KiCad's handler noise."""
        with subprocess.Popen(
            command,
            cwd=SCRIPTS,
            env=subprocess_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            bufsize=1,
        ) as process:
            assert process.stdout is not None
            self.relay(process.stdout, sys.stdout)
            return process.wait()


run_test_suite = RegressionRun()


class Launcher:
    """Command-line entry: dispatches an action to the module that implements it."""

    def __call__(self, argv: list[str] | None = None) -> int:
        """Run one action, or the status report or the regression tests.

        Inputs:
            argv: Command-line arguments; the process arguments when None.
        Outputs:
            The child's exit status; 2 when the project or runtime cannot be used,
            and 130 after an interrupt.
        """
        parser = build_parser()
        args, rest = parser.parse_known_args(argv)
        env = subprocess_env()
        if args.group == "status":
            if rest:
                parser.error("status takes no additional arguments")
            try:
                return show_status(
                    args.project.resolve(), json_mode=args.json, verbose=args.verbose
                )
            except (ValueError, OSError) as error:
                print(str(error), file=sys.stderr)
                return 2
        if args.group == "test":
            if rest:
                parser.error("test takes no additional arguments")
            tests = SCRIPTS / "verification"
            if not any(tests.glob("test_*.py")):
                print("The tests are only in AutoPCB's source tree.", file=sys.stderr)
                return 2
            if args.modules:
                selection = [f"verification.{name}" for name in args.modules]
            elif args.shard:
                selection = args.shard.modules(tests)
            else:
                selection = ["discover", "-s", str(tests), "-p", "test_*.py"]
            command = [
                str(args.kicad_python),
                "-B",
                "-m",
                "unittest",
                *selection,
                "-v" if args.verbose else "-q",
            ]
        else:
            try:
                command = command_for(args, rest, env=env)
            except ValueError as error:
                parser.error(str(error))
        if not Path(command[0]).is_file():
            print(f"Python runtime not found: {command[0]}", file=sys.stderr)
            return 2
        if args.group == "test":

            def run_tests(value: list[str]) -> int:
                """Run one test command, streaming it unless every warning was requested."""
                if args.all_warnings:
                    return subprocess.run(
                        value, cwd=SCRIPTS, env=subprocess_env()
                    ).returncode
                return run_test_suite(value)

            # A run of the whole suite, shard 1 and a run that names the PDF tests run
            # them; they check the document Python before the long suite starts.
            if args.modules:
                pdf_tests = "test_pdf_builder" in args.modules
            else:
                pdf_tests = not args.shard or args.shard.part == 1
            try:
                document_python = (
                    resolve_document_python(args.document_python) if pdf_tests else None
                )
            except ValueError as error:
                print(str(error), file=sys.stderr)
                return 2
            status = run_tests(command)
            if status or not pdf_tests:
                return status
            document_check = (
                "import importlib.util, sys, unittest\n"
                "if importlib.util.find_spec('markdown_it') is None:\n"
                "    print('PDF tests require markdown-it-py in the document Python.', file=sys.stderr)\n"
                "    raise SystemExit(2)\n"
                "unittest.main(module=None, argv=[sys.argv[0], 'verification.test_pdf_builder', sys.argv[1]])\n"
            )
            print("Running PDF tests with the document Python.", flush=True)
            return run_tests(
                [
                    str(document_python),
                    "-B",
                    "-c",
                    document_check,
                    "-v" if args.verbose else "-q",
                ]
            )
        # The demo tools take the paths of their files as the caller types them.
        folder = None if args.group == "demo" else SCRIPTS
        try:
            return subprocess.run(command, cwd=folder, env=env).returncode
        except KeyboardInterrupt:
            print("AutoPCB stopped.", file=sys.stderr)
            return 130


main = Launcher()

if __name__ == "__main__":
    raise SystemExit(main())
