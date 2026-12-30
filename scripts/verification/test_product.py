"""test_product.py: check project selection and the native product flow.

Regression coverage for portable project selection and the native product flow.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import errno
from hashlib import sha256
import io
import json
import math
import os
from pathlib import Path
import re

from core.compat import strict_zip
import signal
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock
import zlib

from autopcb import cli, design, jobs, qualification
from autopcb.layout import Layout, MachineBudget
from autopcb.workspace import Workspace
from core.paths import (
    ProjectStorage,
    config_path,
    data_path,
    stored_result,
    support_input_name,
)
from autopcb.native import Native
from core.project import PROFILE_NAME, ProjectPaths, ProjectProfile, SourceSnapshot
from pcb.route_validation import _copy_inputs, _inputs


class ProjectIntakeTests(unittest.TestCase):
    """Tests for project selection, hierarchy copying and source snapshots."""

    def test_explicit_selection_and_hierarchy_survive_a_private_copy(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            tempfile.TemporaryDirectory() as copied,
        ):
            root, stage = Path(folder), Path(copied)
            (root / "Names with spaces.kicad_pro").write_text("{}")
            (root / "Names with spaces.kicad_pcb").write_text("(kicad_pcb)")
            (root / "other.kicad_pcb").write_text("(kicad_pcb)")
            (root / "sheets").mkdir()
            child = root / "sheets" / "input.kicad_sch"
            child.write_text("(kicad_sch)")
            (root / "Names with spaces.kicad_sch").write_text(
                '(kicad_sch (sheet (property "Sheetfile" "sheets/input.kicad_sch")))'
            )
            with self.assertRaisesRegex(ValueError, "Multiple KiCad"):
                ProjectPaths(root)
            project = ProjectPaths(root / "Names with spaces.kicad_pro")
            source = SourceSnapshot.capture(project)
            self.assertIn("sheets/input.kicad_sch", source.hashes)
            _copy_inputs(_inputs(project.board), project.board, stage)
            (stage / "candidate.kicad_pcb").write_text("(kicad_pcb)")
            self.assertEqual(ProjectPaths(stage).board.name, project.board.name)
            self.assertEqual(
                (stage / "sheets/input.kicad_sch").read_bytes(), child.read_bytes()
            )
            child.write_text("(kicad_sch (paper A4))")
            with self.assertRaisesRegex(RuntimeError, "inputs changed"):
                source.verify_unchanged()

    def test_every_top_schematic_of_the_project_file_belongs_to_the_design(self):
        """The project file lists one of the project it was copied from, and another
        outside the project."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve() / "project"
            root.mkdir()
            (root.parent / "outside.kicad_sch").write_text("(kicad_sch)")
            sheet = '(sheet (property "Sheetfile" "{}.kicad_sch"))'
            for name, text in (
                *(("board", ""), ("child", ""), ("unused", "")),
                ("second", sheet.format("child")),
            ):
                (root / f"{name}.kicad_sch").write_text(f"(kicad_sch {text})")
            listed = [
                {"filename": f"{name}.kicad_sch"}
                for name in ("original", "second", "../outside")
            ]
            (root / "board.kicad_pro").write_text(
                json.dumps({"schematic": {"top_level_sheets": listed}})
            )
            self.assertEqual(
                [path.stem for path in ProjectPaths(root).sheets()],
                ["board", "child", "second"],
            )

    def test_a_table_may_name_a_library_that_does_not_exist(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "board.kicad_pro").write_text("{}")
            (root / "kept.kicad_sym").write_text("(kicad_symbol_lib)")
            table = root / "sym-lib-table"
            table.write_text(
                '(sym_lib_table (lib (uri "${KIPRJMOD}/Gone.kicad_sym"))'
                ' (lib (uri "${KIPRJMOD}/kept.kicad_sym")))'
            )
            self.assertEqual(
                ProjectPaths(root).audit_inputs(),
                (root / "board.kicad_pro", root / "kept.kicad_sym", table),
            )

    def test_libraries_and_drawing_sheets_reach_the_private_copy(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve() / "project"
            root.mkdir()
            for name in ("board.kicad_pro", "logo.kicad_wks", "own.kicad_sym"):
                (root / name).write_text("{}")
            (root / "sym-lib-table").write_text(
                '(sym_lib_table (lib (uri "$(KIPRJMOD)/own.kicad_sym"))'
                ' (lib (uri "${KIPRJMOD}/../project/own.kicad_sym"))'
                ' (lib (uri "${KIPRJMOD}/../shared.kicad_sym")))'
            )
            with jobs.IsolatedCopy.open(ProjectPaths(root)) as copy:
                self.assertEqual(
                    {path.name for path in copy.root.iterdir()},
                    {path.name for path in root.iterdir()},
                )
                self.assertEqual(
                    (copy.root / "sym-lib-table").read_text(),
                    '(sym_lib_table (lib (uri "${KIPRJMOD}/own.kicad_sym"))'
                    ' (lib (uri "${KIPRJMOD}/own.kicad_sym"))'
                    f' (lib (uri "{root.as_posix()}/../shared.kicad_sym")))',
                )

    @unittest.skipIf(os.name == "nt", "Windows restricts symbolic links")
    def test_linked_and_read_only_files_reach_the_private_copy(self):
        with tempfile.TemporaryDirectory() as directory:
            company = Path(directory).resolve() / "company"
            root = company.parent / "project"
            for folder in (company / "parts.pretty", root / "libs"):
                folder.mkdir(parents=True)
            (company / "sheet.kicad_wks").write_text("(kicad_wks)")
            (root / "sheet.kicad_wks").symlink_to(company / "sheet.kicad_wks")
            (root / "libs/parts.pretty").symlink_to(company / "parts.pretty")
            (root / "board.kicad_pro").write_text("{}")
            entries = ("libs/parts.pretty", "libs/../../company/parts.pretty", "own")
            table = root / "fp-lib-table"
            text = "".join(f' (lib (uri "${{KIPRJMOD}}/{entry}"))' for entry in entries)
            table.write_text(f"(fp_lib_table{text})")
            table.chmod(0o444)
            with jobs.IsolatedCopy.open(ProjectPaths(root)) as copy:
                sheet = copy.root / "sheet.kicad_wks"
                self.assertEqual(sheet.read_text(), "(kicad_wks)")
                self.assertFalse(sheet.is_symlink())
                copied = copy.root / "fp-lib-table"
                self.assertTrue(copied.stat().st_mode & 0o200)
                self.assertEqual(
                    copied.read_text(),
                    f'(fp_lib_table (lib (uri "{root}/libs/parts.pretty"))'
                    f' (lib (uri "{root}/libs/../../company/parts.pretty"))'
                    ' (lib (uri "${KIPRJMOD}/own")))',
                )

    def test_checks_that_the_project_ignores_are_named_as_such(self):
        ignored = [{"description": "Courtyards overlap", "key": "courtyards_overlap"}]
        clash = {"type": "clearance", "description": "Too close", "severity": "error"}
        native = mock.Mock()
        native.worker.side_effect = lambda *_, output: output.write_text(
            '{"blockers": []}', encoding="utf-8"
        )
        for violations, blockers in (([], 1), ([clash], 2)):
            native.report.side_effect = (
                {"sheets": []},
                {
                    "violations": violations,
                    "unconnected_items": [],
                    "schematic_parity": [],
                    "ignored_checks": ignored,
                },
            )
            with (
                self.subTest(violations=violations),
                tempfile.TemporaryDirectory() as directory,
                mock.patch.object(
                    jobs.ElectricalReview, "evidence", return_value=(None, None)
                ),
            ):
                root = Path(directory)
                for name in ("board.kicad_pcb", "board.kicad_sch"):
                    (root / name).write_text("(kicad)")
                paths = ProjectPaths(root)
                checks, *_, found = jobs.DesignChecks.run(
                    native, paths, paths, root / "reports", mock.Mock(), None
                )
                self.assertEqual(len(found), blockers)
                self.assertIn("ignore some KiCad checks (1)", found[-1])
                self.assertEqual(
                    checks["findings"][-1]["description"],
                    "Ignored in the project settings: Courtyards overlap",
                )

    def test_open_connections_that_kicad_does_not_list_are_counted(self):
        for listed, asked, opens in ((498, 0, 498), (499, 1, 968)):
            native = mock.Mock()
            native.worker.side_effect = lambda *_, output: output.write_text(
                '{"open_connections": 968}', encoding="utf-8"
            )
            native.report.side_effect = (
                {"sheets": []},
                {
                    "violations": [],
                    "unconnected_items": [{"type": "unconnected_items"}] * listed,
                    "schematic_parity": [],
                },
            )
            with (
                self.subTest(listed=listed),
                tempfile.TemporaryDirectory() as directory,
            ):
                root = Path(directory)
                for name in ("board.kicad_pcb", "board.kicad_sch"):
                    (root / name).write_text("(kicad)")
                checks = jobs.NativeChecks.run(
                    native, ProjectPaths(root), root / "reports", jobs.JobSteps(2)
                )
                self.assertEqual(checks["open_connections"], opens)
                self.assertEqual(native.worker.call_count, asked)

    def test_routing_a_board_without_a_schematic_says_so(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "alone.kicad_pcb").write_text("(kicad_pcb)")
            layout = Layout(mock.Mock(), ProjectPaths(root), ProjectStorage(root))
            with self.assertRaisesRegex(ValueError, "saved schematic and PCB"):
                layout.preview(rounds=1, seconds=1)

    def test_inspecting_a_project_without_a_board_says_so(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "idea.kicad_pro").write_text("{}")
            with self.assertRaisesRegex(ValueError, "no saved board: idea.kicad_pcb"):
                jobs.inspect(mock.Mock(), ProjectPaths(root))

    def test_family_empty_pair_declaration_differs_from_unknown_model(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertIsNone(ProjectProfile.declared_pairs(root, {"GND"}))
            profile = root / PROFILE_NAME
            profile.write_text(
                '{"schema_version":1,"high_speed_reviewed":true,"differential_pairs":[]}'
            )
            self.assertEqual(ProjectProfile.declared_pairs(root, {"GND"}), ())
            profile.write_text(
                '{"schema_version":1,"high_speed_reviewed":true,"differential_pairs":[["P","N"]]}'
            )
            self.assertEqual(
                ProjectProfile.declared_pairs(root, {"/P", "/N", "GND"}),
                (("/P", "/N"),),
            )
            with self.assertRaisesRegex(ValueError, "Missing"):
                ProjectProfile.declared_pairs(root, {"P", "/P", "N"})


class FullDisk(io.FileIO):
    """A new file on a disk without free space."""

    def write(self, _data):
        """Refuse every write."""
        raise OSError(errno.ENOSPC, "No space left on device")


class WorkspaceTests(unittest.TestCase):
    """Tests for the command line workspace, its exit codes and managed projects."""

    def test_a_new_record_is_whole_or_missing(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "autopcb.json"

            def full(path, mode, **options):
                """Open a file that cannot be written."""
                return io.TextIOWrapper(io.BufferedWriter(FullDisk(path, mode)))

            with (
                mock.patch.object(Path, "open", full),
                self.assertRaisesRegex(OSError, "No space left"),
            ):
                jobs.write_json(target, {"schema": 1})
            self.assertFalse(target.exists())
            jobs.write_json(target, {"schema": 1})
            with self.assertRaises(FileExistsError):
                jobs.write_json(target, {"schema": 2})
            self.assertEqual(json.loads(target.read_text()), {"schema": 1})

    def test_route_exit_status_distinguishes_zero_opens_from_exhaustion(self):
        with mock.patch("signal.signal"), mock.patch("builtins.print"):
            for status, code in (
                ("preview_zero_opens", 0),
                ("paused", 0),
                ("stalled", 2),
                ("interrupted", 2),
            ):
                with (
                    self.subTest(status=status),
                    mock.patch.object(
                        cli, "run_action", return_value={"status": status}
                    ),
                ):
                    self.assertEqual(cli.main(["route"]), code)

    @unittest.skipUnless(os.name == "nt", "Windows DLL search path")
    def test_frozen_cli_does_not_expose_bundle_libraries_to_kicad(self):
        with tempfile.TemporaryDirectory() as folder:
            bundle = Path(folder) / "_internal"
            bundle.mkdir()
            system = str(Path(os.environ["SystemRoot"]) / "System32")
            env = {
                **os.environ,
                "PATH": os.pathsep.join((f'"{bundle}"', system)),
                "PYTHONPATH": str(bundle / "engine"),
                "QT_PLUGIN_PATH": str(bundle / "PySide6" / "plugins"),
                "QML2_IMPORT_PATH": system,
            }
            probe = """
import ctypes, os, sys
sys.path.insert(0, sys.argv[3])
from autopcb.native import Native
sys._MEIPASS = sys.argv[1]
kernel = ctypes.windll.kernel32
assert kernel.SetDllDirectoryW(sys._MEIPASS)
directory = ctypes.create_unicode_buffer(32768)
assert kernel.GetDllDirectoryW(len(directory), directory)
Native.prepare_tools()
assert not kernel.GetDllDirectoryW(len(directory), directory)
assert os.environ["PATH"] == sys.argv[2]
assert "PYTHONPATH" not in os.environ
assert "QT_PLUGIN_PATH" not in os.environ
assert os.environ["QML2_IMPORT_PATH"] == sys.argv[2]
"""
            result = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-c",
                    probe,
                    str(bundle),
                    system,
                    str(Path(__file__).resolve().parents[1]),
                ],
                env=env,
                capture_output=True,
                text=True,
                timeout=20,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_tools_do_not_inherit_the_library_paths_of_the_bundle(self):
        with tempfile.TemporaryDirectory(prefix="autopcb-bundle-") as folder:
            bundle = Path(folder) / "_internal"
            inside, own = str(bundle), str(Path(folder) / "own")
            for platform, name in (
                ("linux", "LD_LIBRARY_PATH"),
                ("darwin", "DYLD_LIBRARY_PATH"),
            ):
                with (
                    self.subTest(platform=platform),
                    mock.patch.object(sys, "platform", platform),
                    mock.patch.object(sys, "_MEIPASS", inside, create=True),
                    mock.patch.dict(os.environ),
                ):
                    os.environ[name] = os.pathsep.join((inside, own))
                    Native.prepare_tools()
                    self.assertEqual(os.environ[name], own)
                    os.environ[name] = inside
                    Native.prepare_tools()
                    self.assertNotIn(name, os.environ)

    @unittest.skipUnless(sys.platform == "linux", "Linux locales")
    def test_kicad_gets_a_locale_that_opens_every_path(self):
        probe = (
            "import os, sys; from autopcb.native import Native; "
            "sys._MEIPASS = '/nowhere'; Native.prepare_tools(); "
            "print(os.environ.get('LC_ALL'), os.environ.get('LC_CTYPE'))"
        )
        for variables, expected in (
            ({}, "None C.UTF-8"),
            ({"LANG": "xx_XX.UTF-8"}, "None C.UTF-8"),
            ({"LANG": "C.UTF-8"}, "None None"),
            ({"LC_ALL": "xx_XX.UTF-8"}, "C.UTF-8 None"),
        ):
            with self.subTest(variables=variables):
                result = subprocess.run(
                    [sys.executable, "-B", "-c", probe],
                    cwd=Path(__file__).resolve().parents[1],
                    env={
                        "PATH": os.environ["PATH"],
                        "PYTHONCOERCECLOCALE": "0",
                        **variables,
                    },
                    capture_output=True,
                    text=True,
                    check=True,
                )
                self.assertEqual(result.stdout.strip(), expected)

    def test_windows_shortcut_uses_the_user_workspace(self):
        with tempfile.TemporaryDirectory() as folder:
            user_data = Path(folder)
            selected = user_data / "Explicit workspace"
            launch = mock.Mock(return_value=0)
            desktop = types.SimpleNamespace(main=launch)
            with (
                mock.patch.object(cli.sys, "platform", "win32"),
                mock.patch.object(cli.sys, "frozen", True, create=True),
                mock.patch.dict(os.environ, {"LOCALAPPDATA": folder}),
                mock.patch.dict(cli.sys.modules, {"autopcb.desktop": desktop}),
                mock.patch("signal.signal"),
            ):
                self.assertEqual(cli.main(["desktop"]), 0)
                default = user_data / "AutoPCB" / "Workspace"
                self.assertTrue(default.is_dir())
                launch.assert_called_once_with(
                    default, None, None, workspace=default, from_kicad=False
                )
                launch.reset_mock()
                self.assertEqual(cli.main(["--workspace", str(selected), "desktop"]), 0)
                launch.assert_called_once_with(
                    selected, None, None, workspace=selected, from_kicad=False
                )
                self.assertFalse(selected.exists())
                launch.reset_mock()
                with mock.patch.object(cli.sys, "frozen", False):
                    self.assertEqual(cli.main(["desktop"]), 0)
                launch.assert_called_once_with(
                    Path("."), None, None, workspace=Path("."), from_kicad=False
                )

    def test_proposal_defaults_and_native_project_selection(self):
        with tempfile.TemporaryDirectory() as folder:
            workspace = Workspace(Path(folder))
            workspace.data.mkdir()
            workspace.requirements.write_text(
                "Two-layer I2C temperature sensor at 3.3 V"
            )
            parse = cli.parser().parse_args
            arguments = ["--workspace", folder]
            proposal = cli.run_action(parse([*arguments, "propose"]))
            saved = (
                workspace.results / "proposals" / (proposal["proposal_id"] + ".json")
            )
            self.assertEqual(json.loads(saved.read_text(encoding="utf-8")), proposal)
            self.assertEqual(cli.run_action(parse([*arguments, "propose"])), proposal)
            self.assertEqual(
                cli.run_action(parse([*arguments, "discover"]))["entries"], []
            )

            first = workspace.project_output("Board A v1.0")
            first.mkdir()
            target = first / "Board A v1.0.kicad_pro"
            target.write_text("{}")
            self.assertEqual(workspace.project(None).entry, target)
            self.assertEqual(
                cli.run_action(parse([*arguments, "discover"]))["entries"],
                [str(target)],
            )
            second = workspace.project_output("Board B")
            second.mkdir()
            (second / "Board B.kicad_pcb").write_text("(kicad_pcb)")
            with self.assertRaisesRegex(ValueError, "Use --project"):
                workspace.project(None)
            self.assertEqual(workspace.project(target).entry, target)
            with self.assertRaisesRegex(ValueError, "directory separators"):
                workspace.project_output("../other")

    def test_a_later_package_gets_a_folder_of_its_own(self):
        with tempfile.TemporaryDirectory() as folder:
            workspace = Workspace(Path(folder))
            project = mock.Mock(entry=Path(folder) / "board.kicad_pro")
            names = []
            for draft in (True, True, True, False):
                package = workspace.export_output(project, draft)
                package.mkdir()
                names.append(package.name)
        first = names[0]
        self.assertTrue(first.endswith("-draft"))
        self.assertEqual(names[1:3], [f"{first}-2", f"{first}-3"])
        self.assertTrue(names[3].endswith("-checked"))

    def test_managed_families_isolate_roles_and_keep_old_runs_readable(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            workspace = Workspace(root)
            title = "Control Board"
            entry = workspace.project_output(title) / (title + ".kicad_pro")
            peer = root / "imports" / (title + ".kicad_pcb")
            entry.parent.mkdir()
            storage = workspace.storage(entry)
            self.assertEqual(
                workspace.storage(entry.with_suffix(".kicad_sch")), storage
            )
            self.assertNotEqual(workspace.storage(peer).key, storage.key)
            self.assertEqual(storage.config, root / "config" / "projects" / title)
            self.assertEqual(storage.campaigns, root / "config" / "campaigns" / title)
            historical = entry.parent / "results" / "autoroute" / "run.json"
            historical.parent.mkdir(parents=True)
            historical.write_text("{}")
            with mock.patch.dict(os.environ, storage.environment(entry)):
                self.assertEqual(ProjectStorage.bound(entry.parent), storage)
                self.assertEqual(
                    config_path(entry.parent, "autopcb.json"),
                    storage.config / "autopcb.json",
                )
                self.assertEqual(
                    support_input_name(
                        entry.parent, storage.data / "STACKUP_CURRENT.json"
                    ),
                    Path("data/STACKUP_CURRENT.json"),
                )
                self.assertEqual(
                    stored_result(entry.parent, "autoroute", "run.json"), historical
                )
                self.assertIsNone(ProjectStorage.bound(peer.parent).workspace)

    def test_project_data_precedes_matching_historical_input(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            support = root / "autopcb"
            legacy = support / "design"
            current = support / "data"
            legacy.mkdir(parents=True)
            current.mkdir()
            name = "STACKUP_CURRENT.json"
            (legacy / name).write_text("{}")
            self.assertEqual(data_path(root, name), legacy / name)
            (current / name).write_text("{}")
            self.assertEqual(data_path(root, name), current / name)
            self.assertEqual(data_path(root, "OTHER.json"), current / "OTHER.json")

    def test_the_current_folder_owns_a_whole_collection_of_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            historical = root / "design" / "evidence"
            historical.mkdir(parents=True)
            report = historical / "electrical-review.json"
            report.write_text("{}", encoding="utf-8")
            self.assertEqual(data_path(root, "evidence", report.name), report)
            current = root / "data" / "evidence"
            current.mkdir(parents=True)
            self.assertEqual(
                data_path(root, "evidence", report.name), current / report.name
            )


class RequirementsTests(unittest.TestCase):
    """Tests that incomplete or unapproved design requests block generation."""

    def test_unknown_supply_unsupported_signal_and_unapproved_edits_block_generation(
        self,
    ):
        incomplete = design.propose("Two-layer temperature sensor")
        self.assertEqual(incomplete["status"], "blocked")
        self.assertTrue(incomplete["unresolved"])
        self.assertEqual(
            design.propose("Four-layer high-speed USB at 5 V")["status"], "blocked"
        )
        proposal = design.propose("Two-layer I2C temperature sensor at 3.3 V")
        approval = proposal["proposal_id"]
        self.assertEqual(design.validated(proposal, approval)["layers"], 2)
        proposal["layers"] = 16
        with self.assertRaisesRegex(ValueError, "approval"):
            design.validated(proposal, approval)

    def test_a_request_without_one_matching_design_names_the_choices(self):
        for text, found in (
            ("A motor driver at 5 V", "matches no design"),
            ("A temperature sensor with USB at 5 V", "matches 2 designs"),
        ):
            with self.subTest(text=text):
                question = design.propose(text)["unresolved"][0]
                self.assertIn(found, question)
                self.assertIn('"temperature sensor" or "mcp9808"', question)
                self.assertIn('"usb" or "type-b"', question)


class MachineBudgetTests(unittest.TestCase):
    """Tests that the route budget profile sets the router's workers and batch time."""

    def router_args(self, machine):
        """Run a preview with the router call captured and return its arguments.

        Inputs:
            machine: MachineBudget, or None for the default.
        """
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / "autopcb.json"
            config.write_text("{}", encoding="utf-8")
            storage = mock.Mock(results=Path(folder))
            storage.config_file.return_value = config
            layout = Layout(mock.Mock(), mock.Mock(), storage)
            with mock.patch.object(
                Layout, "_invoke", return_value={"run_id": "0" * 32}
            ) as invoke:
                layout.preview(rounds=3, seconds=30, machine=machine)
        return invoke.call_args.args[1]

    @staticmethod
    def layout(folder):
        """A layout whose router is a module in ``folder``, run by this Python."""
        storage = mock.Mock()
        storage.environment.return_value = {}
        native = mock.Mock(python=sys.executable, cli="kicad-cli")
        native.module_cache.return_value = {
            "PYTHONDONTWRITEBYTECODE": "",
            "PYTHONPYCACHEPREFIX": str(Path(folder) / "Modules"),
        }
        return Layout(
            native,
            mock.Mock(root=folder, entry=Path(folder) / "p.kicad_pro"),
            storage,
        )

    def test_a_stopped_preview_names_the_run_that_it_leaves(self):
        with tempfile.TemporaryDirectory() as folder:
            runs = Path(folder) / "autoroute"
            runs.mkdir()
            (Path(folder) / "autopcb.json").write_text("{}", encoding="utf-8")
            (runs / ("0" * 32 + ".json")).write_text("{}", encoding="utf-8")
            storage = mock.Mock(results=Path(folder))
            storage.config_file.return_value = Path(folder) / "autopcb.json"
            layout = Layout(mock.Mock(), mock.Mock(), storage)
            for error, resumed, written, named in (
                (RuntimeError("no memory"), None, None, None),
                (RuntimeError("no memory"), None, "1" * 32, "1" * 32),
                (KeyboardInterrupt(), None, "2" * 32, "2" * 32),
                (KeyboardInterrupt(), "0" * 32, None, "0" * 32),
                (RuntimeError("Routing inputs changed"), "0" * 32, None, None),
            ):

                def stop(*_):
                    """Write the record of a run, if any, and fail."""
                    if written:
                        (runs / f"{written}.json").write_text("{}", encoding="utf-8")
                    raise error

                with (
                    self.subTest(named=named),
                    mock.patch.object(Layout, "_invoke", side_effect=stop),
                    self.assertRaises(type(error)) as raised,
                ):
                    layout.preview(rounds=1, seconds=1, resume=resumed)
                self.assertEqual(raised.exception.resume_run_id, named)
                self.assertIsNone(raised.exception.created_policy)

    def test_a_run_of_another_workspace_is_named_before_anything_is_written(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            entry = root / "amp.kicad_pro"
            for suffix in (".kicad_pro", ".kicad_sch", ".kicad_pcb"):
                entry.with_suffix(suffix).write_text("", encoding="utf-8")
            storage = Workspace(root).storage(entry)
            layout = Layout(mock.Mock(), ProjectPaths(entry), storage)
            run_id = "a" * 32
            for action in (
                layout.apply,
                layout.compare,
                lambda run_id: layout.preview(rounds=1, seconds=1, resume=run_id),
                lambda run_id: layout.preview(rounds=1, seconds=1, renew=run_id),
            ):
                with self.assertRaisesRegex(
                    ValueError, f"no preview {run_id} of .*amp.kicad_pcb.*--workspace"
                ):
                    action(run_id)
            self.assertFalse(storage.config.exists())

    def test_the_report_of_apply_says_that_the_record_of_the_run_is_old(self):
        saved = {"status": "saved_work_in_progress", "record_error": "No space."}

        def worker(*_, output, **__):
            """Write the result of a save whose run record could not follow."""
            output.write_text(json.dumps(saved), encoding="utf-8")

        native = mock.Mock(worker=worker)
        project = mock.Mock(board=Path("amp.kicad_pcb"))
        with mock.patch.object(Layout, "_stored"):
            report = Layout(native, project, mock.Mock()).apply("a" * 32)
        self.assertEqual(report["status"], "saved_work_in_progress")
        self.assertEqual(report["record_error"], "No space.")

    def test_the_first_preview_of_a_project_writes_its_routing_policy(self):
        with tempfile.TemporaryDirectory() as folder:
            storage = mock.Mock(results=Path(folder))
            storage.config_file.return_value = Path(folder) / "autopcb.json"
            layout = Layout(mock.Mock(), mock.Mock(), storage)
            answer = {"run_id": "0" * 32}
            with (
                mock.patch.object(Layout, "_invoke", return_value=answer),
                mock.patch.object(
                    Layout, "policy", return_value={"policy": "new.json"}
                ) as policy,
            ):
                first = layout.preview(rounds=1, seconds=1, defaults=Path("own.json"))
                storage.config_file.return_value.write_text("{}", encoding="utf-8")
                second = layout.preview(rounds=1, seconds=1)
        policy.assert_called_once_with(defaults=Path("own.json"))
        self.assertEqual(first["created_policy"], "new.json")
        self.assertNotIn("created_policy", second)

    def test_a_failed_first_preview_names_the_policy_and_the_run_it_left(self):
        with tempfile.TemporaryDirectory() as folder:
            storage = mock.Mock(results=Path(folder))
            storage.config_file.return_value = Path(folder) / "autopcb.json"
            layout = Layout(mock.Mock(), mock.Mock(), storage)
            policy = {"policy": "new.json"}
            with (
                mock.patch.object(Layout, "_invoke", side_effect=RuntimeError("No")),
                mock.patch.object(Layout, "policy", return_value=policy) as written,
            ):
                with self.assertRaises(ValueError):
                    layout.preview(rounds=1, seconds=1, resume="not an ID")
                written.assert_not_called()
                with self.assertRaises(RuntimeError) as raised:
                    layout.preview(rounds=1, seconds=1)
        error = raised.exception
        self.assertEqual(error.created_policy, "new.json")
        self.assertEqual(
            cli.AutoPcbCommand._blocked("route", error),
            {
                "schema_version": 1,
                "kind": "route",
                "status": "blocked",
                "error": "No",
                "created_policy": "new.json",
            },
        )
        self.assertNotIn(
            "created_policy", cli.AutoPcbCommand._blocked("benchmark", error)
        )

    def test_the_progress_of_the_router_is_passed_on_while_it_runs(self):
        with tempfile.TemporaryDirectory() as folder:
            seen = Path(folder) / "seen"
            (Path(folder) / "router.py").write_text(
                "import json, pathlib, sys, time\n"
                "def tell(**record):\n"
                "    print(json.dumps(record), file=sys.stderr, flush=True)\n"
                "print('A note', file=sys.stderr)\n"
                "tell(event='stage', message='Planning')\n"
                "tell(event='candidate', nets=3)\n"
                "tell(event='step', step='check')\n"
                "end = time.monotonic() + 60\n"
                f"while not pathlib.Path({str(seen)!r}).exists():\n"
                "    assert time.monotonic() < end\n"
                "    time.sleep(0.02)\n"
                "tell(event='round', preview_opens=4)\n"
                "print({})\n",
                encoding="utf-8",
            )
            records = []

            def watch(record):
                """Keep a record and let the router end."""
                records.append(record)
                seen.touch()

            with mock.patch("autopcb.layout.engine_path", return_value=Path(folder)):
                self.layout(folder)._invoke("router", [], watch)
        self.assertEqual(
            records,
            [
                {"event": "stage", "message": "Planning"},
                {"event": "step", "step": "check"},
                {"event": "round", "preview_opens": 4},
            ],
        )

    def test_progress_goes_to_the_error_output_and_never_stops_the_job(self):
        with mock.patch("sys.stderr", io.StringIO()) as stderr:
            cli.ProgressOutput()({"event": "stage"})
        self.assertEqual(stderr.getvalue(), '{"event": "stage"}\n')
        closed = mock.Mock(write=mock.Mock(side_effect=BrokenPipeError))
        for stderr in (closed, None):
            with mock.patch("sys.stderr", stderr):
                cli.ProgressOutput()({"event": "stage"})

    def test_the_router_leaves_no_temporary_files(self):
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "leaves_a_copy.py"
            script.write_text(
                "import json, tempfile; print(json.dumps({'copy': tempfile.mkdtemp()}))",
                encoding="utf-8",
            )
            with mock.patch("autopcb.layout.engine_path", return_value=Path(folder)):
                copy = Path(self.layout(folder)._invoke("leaves_a_copy", [])["copy"])
            self.assertIn("autopcb-route-", str(copy))
            self.assertFalse(copy.exists())

    def test_the_router_keeps_its_cache_for_later_runs(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "router.py").write_text(
                "import json, sys\n"
                f"sys.path.insert(0, {str(Path(__file__).resolve().parents[1])!r})\n"
                "from pcb.board_cuts import CutRelief\n"
                "print(json.dumps({'cache': str(CutRelief.FOLDER)}))\n",
                encoding="utf-8",
            )
            with mock.patch("autopcb.layout.engine_path", return_value=Path(folder)):
                cache = self.layout(folder)._invoke("router", [])["cache"]
            self.assertEqual(Path(cache).parent, Path(tempfile.gettempdir()))

    def test_the_router_keeps_its_compiled_modules(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "part.py").write_text("", encoding="utf-8")
            (Path(folder) / "router.py").write_text(
                "import part; print({})", encoding="utf-8"
            )
            with (
                mock.patch("autopcb.layout.engine_path", return_value=Path(folder)),
                mock.patch.dict(os.environ, {"PYTHONDONTWRITEBYTECODE": "1"}),
            ):
                self.layout(folder)._invoke("router", [])
                (kept,) = Path(folder).rglob("part.*.pyc")
                self.assertTrue(kept.is_relative_to(Path(folder, "Modules")))
                kept.write_bytes(kept.read_bytes()[:-9])
                with self.assertRaises(RuntimeError):
                    self.layout(folder)._invoke("router", [])
                self.layout(folder)._invoke("router", [])

    def test_a_router_that_ends_without_a_result_tells_why(self):
        stage = "print(json.dumps({'event': 'stage'}), file=sys.stderr, flush=True)\n"
        error = (
            "record = {'event': 'error', 'message': 'Too little memory.'}\n"
            "print(json.dumps(record), file=sys.stderr)\n"
            "sys.exit('UserWarning: leaked objects\\n  warnings.warn(')\n"
        )
        cases = [
            (stage + error, "^Too little memory.$"),
            ("print('No such board', file=sys.stderr)\n" + stage, "^No such board$"),
            (stage + "print([])\n", "ended with exit status 0"),
            (stage + "sys.exit(3)\n", "ended with exit status 3"),
        ]
        if os.name != "nt":
            cases.append(
                (stage + "os.kill(os.getpid(), 9)\n", "by SIGKILL, .* memory runs out")
            )
        for code, reason in cases:
            with (
                self.subTest(reason=reason),
                tempfile.TemporaryDirectory() as folder,
                mock.patch("autopcb.layout.engine_path", return_value=Path(folder)),
                self.assertRaisesRegex(RuntimeError, reason),
            ):
                (Path(folder) / "router.py").write_text(
                    "import json, os, sys\n" + code, encoding="utf-8"
                )
                self.layout(folder)._invoke("router", [])

    @unittest.skipIf(os.name == "nt", "Windows has no process groups")
    def test_a_group_of_ended_processes_does_not_hide_the_result(self):
        for refusal in (PermissionError, ProcessLookupError):
            with (
                self.subTest(refusal=refusal.__name__),
                tempfile.TemporaryDirectory() as folder,
                mock.patch("autopcb.layout.engine_path", return_value=Path(folder)),
                mock.patch("os.killpg", side_effect=refusal),
            ):
                (Path(folder) / "router.py").write_text("print({})", encoding="utf-8")
                self.assertEqual(self.layout(folder)._invoke("router", []), {})

    def test_a_stop_also_ends_the_checks_that_the_router_started(self):
        with tempfile.TemporaryDirectory() as folder:
            beat = Path(folder) / "beat"
            (Path(folder) / "check.py").write_text(
                "import pathlib, time\n"
                "while True: pathlib.Path('beat').touch(); time.sleep(0.02)\n",
                encoding="utf-8",
            )
            (Path(folder) / "router.py").write_text(
                "import subprocess, sys, time\n"
                "subprocess.Popen([sys.executable, 'check.py'])\n"
                "time.sleep(60)\n",
                encoding="utf-8",
            )

            def interrupt(_):
                """Interrupt the wait for the router once its check runs."""
                while not beat.exists():
                    time.sleep(0.02)
                raise KeyboardInterrupt

            with (
                mock.patch("autopcb.layout.engine_path", return_value=Path(folder)),
                mock.patch.object(subprocess.Popen, "communicate", interrupt),
                self.assertRaises(KeyboardInterrupt),
            ):
                self.layout(folder)._invoke("router", [])
            beat.unlink(missing_ok=True)
            time.sleep(0.3)
            self.assertFalse(beat.exists())

    def test_the_standard_budget_searches_with_two_workers(self):
        args = self.router_args(None)
        self.assertEqual(args[args.index("--workers") + 1], "2")
        self.assertEqual(args[args.index("--seconds-per-batch") + 1], "30")

    def test_the_low_budget_uses_one_worker_and_twice_the_batch_time(self):
        args = self.router_args(MachineBudget("low"))
        self.assertEqual(args[args.index("--workers") + 1], "1")
        self.assertEqual(args[args.index("--seconds-per-batch") + 1], "60")

    def test_route_accepts_only_known_budgets(self):
        parser = cli.CommandParser()()
        self.assertEqual(parser.parse_args(["route", "--budget", "low"]).budget, "low")
        with mock.patch("sys.stderr"), self.assertRaises(SystemExit):
            parser.parse_args(["route", "--budget", "tiny"])


@unittest.skipIf(os.name == "nt", "Windows cannot pause a command")
class PausedRouterTests(unittest.TestCase):
    """Tests for Ctrl-Z while the command waits for its router."""

    def setUp(self):
        """Write a router that notes its process ID until the file ``end`` exists."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.beat = self.folder / "beat"
        (self.folder / "router.py").write_text(
            "import os, pathlib, time\n"
            "while not pathlib.Path('end').exists():\n"
            "    pathlib.Path('beat').write_text(str(os.getpid())); time.sleep(0.02)\n"
            "print({})\n",
            encoding="utf-8",
        )

    def command(self, **group) -> subprocess.Popen:
        """A command, in a process group or session of its own, whose router runs."""
        code = (
            "import signal, sys; from pathlib import Path; from unittest import mock\n"
            "from verification.test_product import MachineBudgetTests\n"
            "signal.signal(signal.SIGHUP, signal.SIG_DFL)  # nohup ignores it\n"
            "with mock.patch('autopcb.layout.engine_path') as engine:\n"
            "    engine.return_value = Path(sys.argv[1])\n"
            "    print(MachineBudgetTests.layout(sys.argv[1])._invoke('router', []))"
        )
        command = subprocess.Popen(
            [sys.executable, "-B", "-c", code, str(self.folder)],
            cwd=Path(__file__).resolve().parents[1],
            stdout=subprocess.PIPE,
            text=True,
            **group,
        )
        self.addCleanup(command.stdout.close)
        self.addCleanup(command.wait, 30)
        self.addCleanup(command.send_signal, signal.SIGCONT)
        self.addCleanup((self.folder / "end").touch)
        while not self.beat.exists():
            time.sleep(0.05)
        return command

    def beating(self) -> bool:
        """Whether the router writes its file again after the file is removed."""
        time.sleep(0.2)
        self.beat.unlink(missing_ok=True)
        time.sleep(0.5)
        return self.beat.exists()

    def test_the_router_pauses_and_continues_with_its_command(self):
        command = self.command(preexec_fn=os.setpgrp)
        for _ in range(2):
            command.send_signal(signal.SIGTSTP)
            self.assertFalse(self.beating())
            command.send_signal(signal.SIGCONT)
            self.assertTrue(self.beating())
        (self.folder / "end").touch()
        self.assertEqual(command.communicate(timeout=30)[0], "{}\n")

    def test_a_command_that_nobody_could_continue_does_not_pause(self):
        self.command(start_new_session=True).send_signal(signal.SIGTSTP)
        self.assertTrue(self.beating())

    def test_a_paused_command_that_is_killed_leaves_no_router(self):
        command = self.command(preexec_fn=os.setpgrp)
        router = int(self.beat.read_text())
        command.send_signal(signal.SIGTSTP)
        self.assertFalse(self.beating())
        command.kill()
        with self.assertRaises(ProcessLookupError):
            for _ in range(100):
                os.kill(router, 0)
                time.sleep(0.1)


class ReferenceRoutingBudgetTests(unittest.TestCase):
    """Tests for the budgets and the outcome of the reference qualification run."""

    def start_patch(self, patch):
        """Start a patcher and stop it when the test ends.

        Inputs:
            patch: unstarted mock patcher.
        Outputs:
            The patched object.
        """
        self.addCleanup(patch.stop)
        return patch.start()

    def setUp(self):
        """Patch the qualification collaborators and prepare a layout comparison.

        The layout, apply exercise, job verification and source snapshot capture are
        patched. The layout comparison shows one footprint moved from (10, 12) to (10,
        14).
        """
        self.case = {}
        self.baseline = mock.Mock()
        self.layout = self.start_patch(
            mock.patch.object(qualification, "Layout")
        ).return_value
        self.apply = self.start_patch(
            mock.patch.object(qualification.ApplyExercise, "run")
        )
        self.verify = self.start_patch(mock.patch.object(jobs, "verify"))
        self.start_patch(
            mock.patch.object(SourceSnapshot, "capture", return_value=self.baseline)
        )
        self.layout.compare.return_value = {
            "before": {"tracks": [], "footprints": [{"at": [10, 12]}]},
            "after": {"tracks": [], "footprints": [{"at": [10, 14]}]},
        }

    def route(self, rounds=5):
        """Run the reference routing and return the first element of its result.

        The run uses 10 seconds and 2 GiB.

        Inputs:
            rounds: number of routing rounds.
        """
        initial = {"native": {"open_connections": 3}}
        return qualification.ReferenceRouting.run(
            mock.sentinel.native,
            mock.sentinel.project,
            mock.sentinel.storage,
            self.case,
            self.baseline,
            initial,
            rounds=rounds,
            seconds=10,
            memory_gib=2.0,
        )[0]

    def test_fresh_pass_uses_remaining_rounds_and_reads_back_each_saved_result(self):
        self.layout.preview.side_effect = [
            {"run_id": "first", "attempted_rounds": 2, "best_preview_opens": 1},
            {"run_id": "second", "attempted_rounds": 1, "best_preview_opens": 0},
        ]
        self.apply.side_effect = [{"reported_opens": 1}, {"reported_opens": 0}]
        self.verify.side_effect = [
            {
                "native": {
                    "open_connections": 1,
                    "findings": [{"check": "unconnected_items"}],
                }
            },
            {"native": {"open_connections": 0, "findings": []}},
        ]
        self.assertEqual(self.route()["native"]["open_connections"], 0)
        self.assertEqual(
            [c.kwargs["rounds"] for c in self.layout.preview.call_args_list], [5, 3]
        )
        self.assertEqual(
            [
                (p["starting_opens"], p["saved_opens"])
                for p in self.case["routing_passes"]
            ],
            [(3, 1), (1, 0)],
        )

    def test_stall_stops_even_when_it_spends_no_rounds(self):
        self.layout.preview.return_value = {
            "run_id": "blocked",
            "attempted_rounds": 0,
            "best_preview_opens": 3,
        }
        self.assertEqual(self.route()["native"]["open_connections"], 3)
        self.layout.preview.assert_called_once()
        self.apply.assert_not_called()

    def test_invalid_budget_or_open_count_stops_before_apply(self):
        for attempted, opens in ((6, 0), (-1, 0), (True, 0), (1, -1)):
            with self.subTest(attempted=attempted, opens=opens):
                self.layout.preview.return_value = {
                    "attempted_rounds": attempted,
                    "best_preview_opens": opens,
                }
                with self.assertRaisesRegex(RuntimeError, "invalid"):
                    self.route()
        self.apply.assert_not_called()

    def test_saved_board_disagreement_and_new_findings_stop_the_search(self):
        self.layout.preview.return_value = {
            "run_id": "trial",
            "attempted_rounds": 1,
            "best_preview_opens": 1,
        }
        self.apply.return_value = {"reported_opens": 1}
        for opens, findings, reason in (
            (2, [], "disagrees"),
            (1, [{"check": "violations"}], "native finding"),
        ):
            with self.subTest(opens=opens, findings=findings):
                self.verify.return_value = {
                    "native": {"open_connections": opens, "findings": findings}
                }
                with self.assertRaisesRegex(RuntimeError, reason):
                    self.route()

    def test_the_installer_checks_expect_the_blocker_of_a_missing_review(self):
        packaging = Path(__file__).resolve().parents[2] / "packaging"
        for check in ("check_installed.py", "check_windows_release.ps1"):
            text = (packaging / check).read_text(encoding="utf-8")
            self.assertIn(jobs.ElectricalReview.MISSING, text)

    def test_only_a_clean_connected_board_that_lacks_its_review_passes(self):
        review = jobs.ElectricalReview.MISSING
        good = {"saved_opens": 0, "native_passed": True, "blockers": [review]}
        self.assertEqual(qualification.ReferenceDesign.status(good), "passed")
        for change in (
            {"saved_opens": 1},
            {"native_passed": False},
            {"blockers": [review, "Reference copper is missing."]},
        ):
            with self.subTest(change=change):
                self.assertEqual(
                    qualification.ReferenceDesign.status({**good, **change}),
                    "incomplete",
                )


class ElectricalEvidenceTests(unittest.TestCase):
    """Tests for the electrical review evidence of the reference findings."""

    def test_current_reference_findings_cannot_be_omitted_or_reused(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            project = ProjectPaths(root / "Board.kicad_pcb")
            project.board.write_text("(kicad_pcb)", encoding="utf-8")
            scope = {
                "schema_version": 1,
                "high_speed_reviewed": True,
                "differential_pairs": [["P", "N"]],
            }
            profile = root / PROFILE_NAME
            review = root / "review.json"
            source = SourceSnapshot.capture(project)
            pass_check = {
                "status": "pass",
                "method": "Fixture measurements",
                "measurements": {"count": 1},
            }
            record = {
                "schema_version": 1,
                "sources": source.hashes,
                "policy_sha256": design.digest(scope),
                "reviewer": "Fixture",
                "checks": {
                    "electrical": pass_check,
                    "reference_copper": dict(pass_check),
                },
            }
            reference = {
                "pairs": [["P", "N"]],
                "findings": [{"id": "via_transition/current"}],
            }

            def evidence():
                """Write the review record and profile and return the evidence.

                Outputs:
                    The electrical review evidence for the current source and reference
                    findings.
                """
                review.write_text(json.dumps(record), encoding="utf-8")
                profile.write_text(
                    json.dumps(
                        {
                            **scope,
                            "electrical_review": {
                                "file": review.name,
                                "sha256": sha256(review.read_bytes()).hexdigest(),
                            },
                        }
                    ),
                    encoding="utf-8",
                )
                return jobs.ElectricalReview.evidence(
                    project, SourceSnapshot.capture(project), reference
                )

            self.assertIn("every current reference finding", evidence()[1])
            record["checks"]["reference_copper"]["findings"] = {
                "via_transition/old": "Reviewed launch"
            }
            self.assertIn("every current reference finding", evidence()[1])
            record["checks"]["reference_copper"]["findings"] = {
                "via_transition/current": "Reviewed launch"
            }
            self.assertIsNone(evidence()[1])
            project.board.write_text("(kicad_pcb (version 1))", encoding="utf-8")
            self.assertIn("other versions of: Board.kicad_pcb.", evidence()[1])

    def test_a_drafted_review_filled_in_and_attached_is_accepted(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            board = root / "results" / "projects" / "Board" / "Board.kicad_pcb"
            board.parent.mkdir(parents=True)
            board.write_text("(kicad_pcb)", encoding="utf-8")
            project = ProjectPaths(board)
            (project.root / PROFILE_NAME).write_text(
                json.dumps({"schema_version": 1, "design": "fixture"}),
                encoding="utf-8",
            )
            storage = ProjectStorage.managed(board, root)
            with self.assertRaisesRegex(FileNotFoundError, "Run verify"):
                jobs.ReviewDraft.draft(project, storage)
            reference = {
                "pairs": [["P", "N"]],
                "findings": [{"id": "via_transition/current"}],
            }
            storage.results.mkdir(parents=True)
            (storage.results / "verification.json").write_text(
                json.dumps(
                    {
                        "inputs": SourceSnapshot.capture(project).hashes,
                        "reference_screen": reference,
                    }
                ),
                encoding="utf-8",
            )
            path = Path(jobs.ReviewDraft.draft(project, storage)["file"])
            with self.assertRaisesRegex(FileExistsError, "Move it away"):
                jobs.ReviewDraft.draft(project, storage)
            report = json.loads(path.read_text(encoding="utf-8"))
            self.assertNotIn(PROFILE_NAME, report["sources"])
            self.assertEqual(
                report["checks"]["reference_copper"]["findings"],
                {"via_transition/current": ""},
            )
            report["reviewer"] = "Fixture"
            for check in report["checks"].values():
                check.update(status="pass", method="Bench", measurements={"count": 1})
            report["checks"]["reference_copper"]["findings"][
                "via_transition/current"
            ] = "Reviewed launch"
            path.write_text(json.dumps(report), encoding="utf-8")
            with mock.patch.object(
                jobs, "replace_file", wraps=jobs.replace_file
            ) as replace:
                jobs.ReviewDraft.attach(project, storage)
            # The user edits the project profile too.
            self.assertEqual(replace.call_args.kwargs, {"patient": False})

            def blocker():
                """The review blocker for the project as it is saved now."""
                return jobs.ElectricalReview.evidence(
                    project, SourceSnapshot.capture(project), reference, storage
                )[1]

            self.assertIsNone(blocker())
            # KiCad writes the project file when it closes a board, unsaved or not.
            board.write_text("(kicad_pcb (version 1))", encoding="utf-8")
            board.with_suffix(".kicad_pro").write_text("{}", encoding="utf-8")
            self.assertIn(
                "other versions of: Board.kicad_pcb, Board.kicad_pro.", blocker()
            )
            with self.assertRaisesRegex(RuntimeError, "verify again"):
                path.unlink()
                jobs.ReviewDraft.draft(project, storage)


class NativeProductTests(unittest.TestCase):
    """Tests for building products with the matched native toolchain."""

    @classmethod
    def setUpClass(cls):
        """Find the matched native toolchain.

        Outputs:
            Raises SkipTest when the toolchain is unavailable.
        """
        try:
            cls.native = Native.discover()
            cls.native.footprints()
        except (ValueError, RuntimeError, OSError) as error:
            raise unittest.SkipTest(
                f"Matched native toolchain unavailable: {error}"
            ) from error

    def test_a_board_that_kicad_cannot_read_is_refused_in_the_words_of_kicad(self):
        board = (
            '(kicad_pcb (version {}) (generator "pcbnew") (layers (0 "F.Cu" signal)))'
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text, told in (
                ("empty", "", "Unexpected .*in 'empty.kicad_pcb', line 1"),
                ("newer", board.format(20991231), "created with a more recent version"),
            ):
                with self.subTest(name=name):
                    project = root / name
                    project.mkdir()
                    (project / f"{name}.kicad_pro").write_text("{}")
                    (project / f"{name}.kicad_pcb").write_text(text)
                    with self.assertRaisesRegex(
                        RuntimeError, f"^KiCad cannot read {name}.kicad_pcb: .*{told}"
                    ) as caught:
                        jobs.inspect(self.native, ProjectPaths(project))
                    self.assertNotIn(tempfile.gettempdir(), str(caught.exception))
                    self.assertEqual(len(list(project.iterdir())), 2)

    def test_inspecting_tells_whether_a_board_can_be_routed(self):
        pad = (
            '(footprint "lib:one" (layer "F.Cu") (at {0} 5) (pad "1" smd rect (at 0 0) '
            '(size 1 1) (layers "F.Cu") (net {1})))'
        )
        with tempfile.TemporaryDirectory() as directory:
            project = ProjectPaths(Path(directory) / "two.kicad_pro")
            project.entry.write_text("{}")
            for version, net, schematic in (
                (20241229, "1", False),
                (20260206, "", True),
            ):
                with self.subTest(version=version):
                    pads = "".join(pad.format(x, f'{net} "A"'.strip()) for x in (5, 15))
                    nets = '(net 0 "") (net 1 "A")' if net else ""
                    project.board.write_text(
                        f'(kicad_pcb (version {version}) (generator "pcbnew") '
                        f'(layers (0 "F.Cu" signal) (2 "B.Cu" signal)) {nets} {pads})'
                    )
                    if schematic:
                        project.schematic.write_text(
                            '(kicad_sch (version 20250114) (generator "eeschema") '
                            '(paper "A4") (lib_symbols))'
                        )
                    result = jobs.inspect(self.native, project)
                    self.assertEqual(result["geometry"]["open_connections"], 1)
                    self.assertEqual(result["geometry"]["older_format"], not schematic)
                    self.assertEqual(result["schematic"], schematic)

    def test_native_compaction_moves_a_catalog_group_together_and_keeps_the_header_fixed(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            catalog = design.catalog()
            recipe = catalog["designs"]["temperature"]
            group = recipe["compact_outline"]["movable_groups"][0]
            for ref in group:
                recipe["parts"][ref]["position"][0] += 11
            custom = root / "catalog.json"
            custom.write_text(json.dumps(catalog), encoding="utf-8")
            request = design.propose(
                "Two-layer I2C temperature sensor at 3.3 V", catalog_file=custom
            )
            built = jobs.build(
                self.native, request, request["proposal_id"], root / "Sensor"
            )
            self.assertEqual(built["outline"]["size_mm"], recipe["minimum_mm"])
            self.assertEqual(built["outline"]["moved_footprints"], sorted(group))
            project = ProjectPaths(Path(built["project"]))
            geometry = jobs.inspect(self.native, project)["geometry"]
            left, top = map(min, strict_zip(*geometry["outline"][0]))
            shifts = {}
            for fp in geometry["footprints"]:
                x, y = fp["at"]
                start_x, start_y, _ = recipe["parts"][fp["ref"]]["position"]
                shifts[fp["ref"]] = (
                    round(x - left - start_x, 6),
                    round(y - top - start_y, 6),
                )
            self.assertEqual(shifts["J1"], (0, 0))
            self.assertEqual(len({shifts[ref] for ref in group}), 1)
            self.assertLess(shifts[group[0]][0], 0)
            findings = jobs.verify(self.native, project)["native"]["findings"]
            self.assertEqual(
                {finding["check"] for finding in findings}, {"unconnected_items"}
            )

    def test_reference_projects_build_and_export_as_drafts_with_live_opens(self):
        requirements = (
            ("Temperature Board", "Two-layer I2C temperature sensor at 3.3 V", 2),
            ("USB Board v1.0", "Four-layer full-speed Type-B USB breakout at 5 V", 4),
        )
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name, text, layers in requirements:
                with self.subTest(name=name):
                    proposal = design.propose(text)
                    build = jobs.build(
                        self.native, proposal, proposal["proposal_id"], root / name
                    )
                    project = ProjectPaths(Path(build["project"]))
                    original = SourceSnapshot.capture(project)
                    layout = jobs.inspect(self.native, project)["geometry"]
                    self.assertEqual(len(layout["copper_layers"]), layers)
                    self.assertEqual(
                        build["outline"]["size_mm"],
                        [28, 20] if layers == 2 else [30, 25],
                    )
                    self.assertEqual(build["outline"]["moved_footprints"], [])
                    told = []
                    findings = jobs.verify(self.native, project, watch=told.append)
                    checks = ["schematic check", "board check", "return path check"]
                    self.assertEqual(
                        told,
                        [
                            {"event": "stage", "message": f"Step {at} of 3: {check}"}
                            for at, check in enumerate(checks, 1)
                        ],
                    )
                    self.assertEqual(
                        {item["check"] for item in findings["native"]["findings"]},
                        {"unconnected_items"},
                    )
                    self.assertGreater(findings["native"]["open_connections"], 0)
                    self.assertFalse(findings["design_checks_passed"])
                    screen = findings["reference_screen"]
                    if layers == 4:
                        self.assertEqual(build["pair_layout"]["status"], "seeded")
                        self.assertEqual(screen["reference_net"], "/GND")
                        self.assertEqual(len(screen["pairs"]), 1)
                        self.assertEqual(screen["blockers"], [])
                        self.assertEqual(screen["status"], "needs_review")
                        self.assertEqual(findings["native"]["open_connections"], 1)
                        self.assertTrue(
                            all(
                                item["type"] == "sampled_reference_gap"
                                for item in screen["findings"]
                            )
                        )
                        # Each gap is the In1.Cu clearance ring around a through-hole connector pin.
                        self.assertEqual(
                            sorted(item["launch"] for item in screen["findings"]),
                            ["J1.2", "J1.3", "J2.2", "J2.3"],
                        )
                        self.assertTrue(
                            all(
                                0 < item["unreferenced_mm"] < 0.5
                                for item in screen["findings"]
                            )
                        )

                        pads = {
                            (fp["ref"], pad["number"]): pad
                            for fp in layout["footprints"]
                            for pad in fp["pads"]
                        }
                        flagged = []
                        for item in screen["findings"]:
                            (span,) = item["gap_spans"]
                            (pin,) = span["endpoint_pads"]
                            key = (pin["reference"], pin["pad"])
                            flagged.append(key)
                            self.assertEqual(
                                item["positions_mm"], [span["position_mm"]]
                            )
                            self.assertEqual(
                                item["missing_samples"], span["missing_samples"]
                            )
                            physical_pad = pads[key]
                            self.assertEqual(physical_pad["net"], item["net"])
                            self.assertTrue(physical_pad["contours"])
                            self.assertGreater(physical_pad["hole"]["width_mm"], 0)
                            probe = (span["position_mm"]["x"], span["position_mm"]["y"])
                            self.assertLess(
                                math.dist(physical_pad["at"], probe),
                                max(physical_pad["size"]) / 2
                                + proposal["pair_layout"]["clearance_mm"],
                            )
                        self.assertCountEqual(
                            flagged,
                            [("J1", "2"), ("J1", "3"), ("J2", "2"), ("J2", "3")],
                        )
                    else:
                        self.assertEqual(screen["status"], "not_applicable")
                    fabrication = root / (name + " fab")
                    with self.assertRaisesRegex(
                        RuntimeError, "Manufacturing export blocked"
                    ):
                        jobs.export(self.native, project, fabrication, draft=False)
                    self.assertFalse(fabrication.exists())
                    told.clear()
                    report = jobs.export(
                        self.native,
                        project,
                        fabrication,
                        draft=True,
                        watch=told.append,
                    )
                    self.assertEqual(
                        [record["message"] for record in told[2:]],
                        [
                            "Step 3 of 5: return path check",
                            "Step 4 of 5: Gerber and drill files",
                            "Step 5 of 5: parts lists and drawings",
                        ],
                    )
                    self.assertEqual(report["status"], "draft")
                    self.assertEqual(report["blockers"], findings["blockers"])
                    self.assertIn("evidence/reference.json", report["artifacts"])
                    self.assertEqual(
                        {path.name for path in (fabrication / "drills").iterdir()},
                        {
                            f"{project.board.stem}-{kind}.drl"
                            for kind in ("PTH", "NPTH")
                        },
                    )
                    drawing = (fabrication / "assembly.pdf").read_bytes()
                    self.assertEqual(
                        {
                            color
                            for stream in re.findall(
                                rb"stream\r?\n(.*?)\nendstream", drawing, re.DOTALL
                            )
                            for color in re.findall(
                                rb"([\d.]+ [\d.]+ [\d.]+) (?:rg|RG)\b",
                                zlib.decompress(stream),
                            )
                        },
                        {b"0 0 0", b"1 1 1"},
                    )
                    self.assertEqual(
                        report,
                        json.loads(
                            (fabrication / "manifest.json").read_text(encoding="utf-8")
                        ),
                    )
                    for item, digest in report["artifacts"].items():
                        self.assertEqual(
                            sha256((fabrication / item).read_bytes()).hexdigest(),
                            digest,
                        )
                    original.verify_unchanged()

    def test_bottom_side_catalog_part_is_built_on_the_bottom_layer(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            spec = design.catalog()
            spec["designs"]["temperature"]["parts"]["R1"].update(
                position=[12, 5, 270], side="bottom"
            )
            catalog = root / "catalog.json"
            catalog.write_text(json.dumps(spec), encoding="utf-8")
            proposal = design.propose(
                "Two-layer I2C temperature sensor at 3.3 V", catalog_file=catalog
            )
            build = jobs.build(
                self.native, proposal, proposal["proposal_id"], root / "Bottom Part"
            )
            project = ProjectPaths(Path(build["project"]))
            sides = {
                fp["ref"]: fp["layer"]
                for fp in jobs.inspect(self.native, project)["geometry"]["footprints"]
            }
            self.assertEqual((sides["R1"], sides["R2"]), ("B.Cu", "F.Cu"))
            findings = jobs.verify(self.native, project)["native"]["findings"]
            self.assertEqual(
                {item["check"] for item in findings}, {"unconnected_items"}
            )

    def test_exhausted_pair_seed_preserves_the_unrouted_project(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            spec = design.catalog()
            spec["designs"]["usb"]["pair_layout"]["max_launch_mm"] = 0.01
            catalog = root / "catalog.json"
            catalog.write_text(json.dumps(spec), encoding="utf-8")
            proposal = design.propose(
                "Four-layer full-speed Type-B USB breakout at 5 V", catalog_file=catalog
            )
            build = jobs.build(
                self.native,
                proposal,
                proposal["proposal_id"],
                root / "USB Short Escapes",
            )
            self.assertEqual(build["pair_layout"]["status"], "deferred")
            self.assertEqual(build["outline"]["mode"], "catalog_fallback")
            self.assertEqual(build["outline"]["size_mm"], proposal["size_mm"])
            project = ProjectPaths(Path(build["project"]))
            manifest = jobs.verify(self.native, project)
            self.assertGreater(manifest["native"]["open_connections"], 1)
            self.assertEqual(len(manifest["reference_screen"]["blockers"]), 2)
            self.assertEqual(
                jobs.inspect(self.native, project)["geometry"]["tracks"], []
            )

    def test_explicit_and_historical_outlines_preserve_the_requested_size(self):
        with tempfile.TemporaryDirectory() as folder:
            for source, label in (("35 mm by 25 mm", "Fixed"), ("", "Historical")):
                proposal = design.propose(
                    "Two-layer temperature sensor at 3.3 V " + source
                )
                if not source:
                    proposal.pop("compact_outline")
                    proposal.pop("proposal_id")
                    proposal["proposal_id"] = design.digest(proposal)
                build = jobs.build(
                    self.native, proposal, proposal["proposal_id"], Path(folder) / label
                )
                self.assertEqual(build["outline"]["mode"], "fixed")
                self.assertEqual(build["outline"]["size_mm"], [35, 25])

    def test_native_compaction_moves_only_the_authorized_group(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            catalog = design.catalog()
            recipe = catalog["designs"]["temperature"]
            (group,) = recipe["compact_outline"]["movable_groups"]
            for ref in group:
                recipe["parts"][ref]["position"][0] += 10
            file = root / "catalog.json"
            file.write_text(json.dumps(catalog), encoding="utf-8")
            proposal = design.propose("Temperature sensor at 3.3 V", catalog_file=file)
            built = jobs.build(
                self.native, proposal, proposal["proposal_id"], root / "Moved group"
            )
            self.assertEqual(built["outline"]["size_mm"], [28, 20])
            self.assertEqual(built["outline"]["moved_footprints"], sorted(group))
            geometry = jobs.inspect(self.native, ProjectPaths(Path(built["project"])))[
                "geometry"
            ]
            positions = {fp["ref"]: fp["at"] for fp in geometry["footprints"]}
            self.assertEqual(positions["J1"], [24, 26])
            for ref in group:
                for axis in (0, 1):
                    offset = positions[ref][axis] - positions["U1"][axis]
                    self.assertAlmostEqual(
                        offset,
                        recipe["parts"][ref]["position"][axis]
                        - recipe["parts"]["U1"]["position"][axis],
                    )


if __name__ == "__main__":
    unittest.main()
