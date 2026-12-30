"""worker_modules.py: let the workers in KiCad's Python compile AutoPCB's modules once.

A worker may write neither into AutoPCB's folder nor into KiCad's, both of which may be
signed or protected, so it would compile every module at each start. Python can keep the
compiled modules in a folder of the user instead.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil

from autopcb.workspace import UserData


class WorkerModules:
    """Chooses the folder of compiled modules for the workers of one engine and KiCad.

    Python takes a compiled module for current when its source has the time and size it
    had, which an update can keep. So every content of the sources has its own folder,
    and so has every place of the engine, which macOS can change at each start.
    """

    PACKAGES = ("autopcb", "core", "pcb", "review")
    KEPT_FOLDERS = 4
    # On a full disk, Python 3.9 and 3.12.3 keep incomplete modules, which end the next
    # worker.
    FREE_BYTES = 100_000_000

    def __call__(self, engine: Path, kicad_version: str) -> dict[str, str]:
        """The variables with which KiCad's Python keeps or does not keep its modules.

        Inputs:
            engine: Folder that holds the AutoPCB packages.
            kicad_version: Version of KiCad, whose modules are kept too.
        Outputs:
            Variables for the environment of a worker, which hands them on to its own
            workers. The folder is made when it is missing, and the oldest ones are
            deleted. Nothing is kept when the folder cannot be written or its disk is
            nearly full.
        """
        try:
            folder = UserData()() / "Modules" / self._key(engine, kicad_version)
            if not folder.is_dir():
                folder.mkdir(parents=True, exist_ok=True)
                self._delete_oldest(folder.parent)
            # Tells the latest use, and fails in a folder of another user.
            os.utime(folder)
            kept = shutil.disk_usage(folder).free >= self.FREE_BYTES
        except (OSError, RuntimeError):
            kept = False
        if not kept:
            return {"PYTHONDONTWRITEBYTECODE": "1"}
        return {"PYTHONDONTWRITEBYTECODE": "", "PYTHONPYCACHEPREFIX": str(folder)}

    def forget(self, variables: dict[str, str]) -> None:
        """Delete the modules of a worker that failed.

        A power loss can cut a compiled module short, and Python would end every later
        worker at it.

        Inputs:
            variables: What the worker got from this object.
        """
        if folder := variables.get("PYTHONPYCACHEPREFIX"):
            shutil.rmtree(folder, ignore_errors=True)

    def _key(self, engine: Path, kicad_version: str) -> str:
        """A digest of KiCad's version, the engine's place and the content of its sources."""
        digest = hashlib.sha256(kicad_version.encode() + b"\n" + os.fsencode(engine))
        for package in self.PACKAGES:
            for source in sorted((engine / package).rglob("*.py")):
                content = hashlib.sha256(source.read_bytes()).hexdigest()
                name = source.relative_to(engine).as_posix()
                digest.update(f"\n{name} {content}".encode())
        return digest.hexdigest()[:16]

    def _delete_oldest(self, modules: Path) -> None:
        """Delete all but the folders that were used last."""
        folders = sorted(modules.iterdir(), key=lambda path: path.stat().st_mtime_ns)
        for folder in folders[: -self.KEPT_FOLDERS]:
            shutil.rmtree(folder, ignore_errors=True)


worker_modules = WorkerModules()
