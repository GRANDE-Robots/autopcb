"""third_party.py: put the license of everything in the desktop bundle next to it.

PyInstaller records the source of every file and module it bundles. Each source belongs
to AutoPCB, to Python or to an installed Python distribution, and the last two need
their license texts in the bundle, with the address of their source code.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import ast
from importlib import metadata
from pathlib import Path
import platform
import re
import shutil
import sys

ROOT = Path(__file__).resolve().parents[1]
TEXTS = ROOT / "packaging" / "licenses"
PUBLISHER = "GRANDE Robots"
COPYRIGHT = f"Copyright (C) 2026 {PUBLISHER} and Aaron John Sabu"


class ThirdPartyLicenses:
    """Writes the ``licenses`` folder of one bundle."""

    # Texts that a distribution needs and does not bring itself.
    ADDED = {
        "PySide6_Essentials": ("LGPL-3.0.txt", "qt.txt"),
        "shiboken6": ("LGPL-3.0.txt", "qt.txt"),
        "cffi": ("libffi.txt",),
        "cryptography": ("cryptography.txt",),
    }
    TEXT = re.compile(
        r"\.dist-info/(sboms/|.*(licen[cs]e|copying|notice)[^/]*$)", re.IGNORECASE
    )
    PYSIDE = (
        "https://download.qt.io/official_releases/QtForPython/pyside6/"
        "PySide6-{version}-src/"
    )
    # Where the source code of a part is, unless it is at PyPI. PySide6_Essentials holds
    # the Qt of the same version.
    ADDRESSES = {
        "Python": ("https://www.python.org/ftp/python/{version}/",),
        "PySide6_Essentials": (
            "https://download.qt.io/archive/qt/{minor}/{version}/single/",
            PYSIDE,
        ),
        "shiboken6": (PYSIDE,),
    }
    INTRODUCTION = """\
AutoPCB. {copyright}.

AutoPCB is free software: you may change and share it under the terms of the GNU General
Public License as published by the Free Software Foundation, version 3 or, at your option,
any later version. It comes without any warranty. GPL-3.0.txt is the license, and the
source code of this version is at
https://github.com/GRANDE-Robots/autopcb/tree/v{version}

As additional permissions under section 7 of the license, you may:

- use, change and share without conditions the parts of AutoPCB that it copies into your
  designs, reports and production files. What you make with AutoPCB is yours.
- share AutoPCB, also with your changes, together with the Microsoft Visual C++ runtime,
  which its Windows installer contains, without giving that runtime's source code.

AutoPCB contains the software below. Each part keeps its own license, and its folder holds
the texts. The addresses lead to the source code of the version that is here.

Qt, PySide6 and Shiboken are used under the GNU Lesser General Public License, version 3,
which adds permissions to GPL-3.0.txt. They are separate library files that you may
replace with your own builds. Qt comes inside PySide6_Essentials.

"""

    def __call__(self, work: Path, bundle: Path, version: str) -> Path:
        """Write the license texts of a bundle.

        Inputs:
            work: PyInstaller's work folder of the build, with its ``.toc`` files.
            bundle: The program folder that PyInstaller wrote.
            version: The version of AutoPCB.
        Outputs:
            The new ``licenses`` folder in the bundle. Raises ValueError for a bundled
            file of unknown origin or a distribution without a license text.
        """
        target = bundle / "licenses"
        target.mkdir()
        shutil.copyfile(ROOT / "LICENSE", target / "GPL-3.0.txt")
        python = platform.python_version()
        lines = [f"Python {python}: PSF-2.0", *self.addresses("Python", python)]
        self._copy([TEXTS / "python.txt"], target / "Python")
        if sys.platform == "win32":
            lines.append("Microsoft Visual C++ runtime: see the folder Microsoft")
            self._copy([TEXTS / "microsoft.txt"], target / "Microsoft")
        for part in self.distributions(self.sources(work)):
            name = part.metadata["Name"]
            texts = [
                Path(part.locate_file(file))
                for file in part.files or ()
                if self.TEXT.search(file.as_posix())
            ]
            texts += [TEXTS / text for text in self.ADDED.get(name, ())]
            if not texts:
                raise ValueError(f"{name} is bundled but has no license text.")
            self._copy(texts, target / name)
            terms = part.metadata["License-Expression"] or part.metadata["License"]
            lines.append(f"{name} {part.version}: {terms or 'see its folder'}")
            lines += self.addresses(name, part.version)
        (target / "README.txt").write_text(
            self.INTRODUCTION.format(copyright=COPYRIGHT, version=version)
            + "\n".join(lines)
            + "\n",
            encoding="utf-8",
        )
        return target

    @classmethod
    def addresses(cls, name: str, version: str) -> list[str]:
        """Return the indented addresses of the source code of one part's version."""
        found = cls.ADDRESSES.get(
            name, (f"https://pypi.org/project/{name}/{version}/#files",)
        )
        minor = version.rpartition(".")[0]
        return [
            f"  {address.format(version=version, minor=minor)}" for address in found
        ]

    @staticmethod
    def sources(work: Path) -> set[Path]:
        """Return the resolved source of every file and module that PyInstaller bundled."""
        return {
            Path(source).resolve()
            for name in ("COLLECT-00.toc", "PYZ-00.toc")
            for entries in ast.literal_eval((work / name).read_text(encoding="utf-8"))
            if isinstance(entries, list)
            for _, source, _ in entries
            if Path(source).is_absolute() and work.resolve() not in Path(source).parents
        }

    @staticmethod
    def distributions(sources: set[Path]) -> list[metadata.Distribution]:
        """Return the installed distributions the sources belong to, without AutoPCB.

        Raises ValueError when a source is not from AutoPCB, Python or a distribution.
        """
        owners = {
            Path(part.locate_file(file)).resolve(): part
            for part in metadata.distributions()
            for file in part.files or ()
        }
        python = Path(sys.base_prefix).resolve()
        found, unknown = {}, []
        for source in sorted(sources):
            part = owners.get(source)
            if part:
                found[part.metadata["Name"].lower()] = part
            elif ROOT not in source.parents and python not in source.parents:
                unknown.append(str(source))
        if unknown:
            raise ValueError(f"Bundled files of unknown origin: {', '.join(unknown)}")
        found.pop("autopcb", None)
        return [found[name] for name in sorted(found)]

    @staticmethod
    def _copy(texts: list[Path], folder: Path) -> None:
        """Copy license texts to a new folder, without the file modes some packages have."""
        folder.mkdir()
        for text in texts:
            shutil.copyfile(text, folder / text.name)
