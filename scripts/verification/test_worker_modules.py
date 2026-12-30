"""test_worker_modules.py: check that workers compile AutoPCB's modules once, and never run old ones.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import ast
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from autopcb.native import Native, engine_path
from autopcb.worker_modules import WorkerModules, worker_modules
from core.native_command import NativeCommandError


class WorkerModulesTests(unittest.TestCase):
    """Tests with a small engine, whose workers run in this Python."""

    def setUp(self):
        """Write an engine with a module, and take a new folder for the user's data."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.engine, self.data = Path(folder.name, "engine"), Path(folder.name, "data")
        self.source = self.engine / "core" / "part.py"
        for package in ("autopcb", "core"):
            (self.engine / package).mkdir(parents=True)
            (self.engine / package / "__init__.py").touch()
        self.source.write_text("VALUE = 1\n", encoding="utf-8")
        user = mock.patch(
            "autopcb.worker_modules.UserData", return_value=lambda: self.data
        )
        user.start()
        self.addCleanup(user.stop)

    def value(self) -> str:
        """The value that a worker of a worker reads from the engine's module."""
        inner = "import core.part; print(core.part.VALUE)"
        outer = (
            "import subprocess, sys\n"
            f"subprocess.run([sys.executable, '-c', {inner!r}], check=True)"
        )
        return subprocess.run(
            [sys.executable, "-c", outer],
            cwd=self.engine,
            env={
                **os.environ,
                "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONPATH": str(self.engine),
                **worker_modules(self.engine, "10.0.9"),
            },
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def compiled(self) -> list[Path]:
        """The kept files of the engine's module."""
        return list(self.data.rglob("part.*.pyc"))

    def test_a_module_is_compiled_once_and_not_beside_its_source(self):
        self.assertEqual(self.value(), "1")
        (kept,) = self.compiled()
        written = kept.stat().st_mtime_ns
        self.assertEqual(self.value(), "1")
        self.assertEqual(self.compiled(), [kept])
        self.assertEqual(kept.stat().st_mtime_ns, written)
        self.assertEqual(list(self.engine.rglob("__pycache__")), [])

    def test_an_update_that_keeps_the_time_and_size_of_a_file_takes_effect(self):
        before = self.source.stat()
        self.assertEqual(self.value(), "1")
        self.source.write_text("VALUE = 2\n", encoding="utf-8")
        os.utime(self.source, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertEqual(self.source.stat().st_size, before.st_size)
        self.assertEqual(self.value(), "2")

    def test_another_kicad_or_place_has_modules_of_its_own(self):
        moved = self.engine.with_name("moved")
        shutil.copytree(self.engine, moved)
        folders = {
            worker_modules(engine, version)["PYTHONPYCACHEPREFIX"]
            for engine in (self.engine, moved, self.engine)
            for version in ("10.0.9", "10.0.10")
        }
        self.assertEqual(len(folders), 4)

    def test_nothing_is_kept_without_a_folder_or_on_a_full_disk(self):
        nothing = {"PYTHONDONTWRITEBYTECODE": "1"}
        with mock.patch("shutil.disk_usage", return_value=mock.Mock(free=1_000_000)):
            self.assertEqual(worker_modules(self.engine, "10.0.9"), nothing)
        self.data = self.source  # a file, so no folder can be made below it
        self.assertEqual(worker_modules(self.engine, "10.0.9"), nothing)

    def test_only_the_folders_that_were_used_last_stay(self):
        folders = []
        for number in range(WorkerModules.KEPT_FOLDERS + 1):
            chosen = worker_modules(self.engine, f"10.0.{number}")
            folders.append(Path(chosen["PYTHONPYCACHEPREFIX"]))
            os.utime(folders[-1], (number, number))
            if number == 1:
                worker_modules(self.engine, "10.0.0")  # used again after 10.0.1
        self.assertEqual(
            [folder.is_dir() for folder in folders], [True, False, True, True, True]
        )

    def test_a_module_that_was_cut_short_ends_only_one_worker(self):
        (self.engine / "autopcb" / "native_worker.py").write_text(
            "import core.part\n", encoding="utf-8"
        )
        native = Native(Path("kicad-cli"), Path(sys.executable), "10.0.9")
        with (
            mock.patch("autopcb.native.engine_path", return_value=self.engine),
            mock.patch.dict(os.environ, {"PYTHONDONTWRITEBYTECODE": "1"}),
        ):
            native.worker("inspect")
            (kept,) = self.compiled()
            kept.write_bytes(kept.read_bytes()[:-9])
            with self.assertRaises(NativeCommandError):
                native.worker("inspect")
            native.worker("inspect")

    def test_every_package_that_a_worker_can_import_counts(self):
        scripts, imported = engine_path(), set()
        for package in WorkerModules.PACKAGES:
            for source in (scripts / package).rglob("*.py"):
                for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
                    if isinstance(node, ast.ImportFrom):
                        imported.add((node.module or "").partition(".")[0])
                    elif isinstance(node, ast.Import):
                        imported.update(
                            name.name.partition(".")[0] for name in node.names
                        )
        own = {name for name in imported if (scripts / name / "__init__.py").is_file()}
        self.assertEqual(own, set(WorkerModules.PACKAGES))


if __name__ == "__main__":
    unittest.main()
