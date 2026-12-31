"""autopcb.spec: describe the AutoPCB program folder that PyInstaller builds.

``build_desktop.py`` runs it with the icon file and, on Windows, the file of the
programs' version resource. The folder holds the command-line program ``AutoPCB``, on
Windows also ``AutoPCBw``, which opens the desktop window without a console, and the
engine's Python sources without their tests.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import sys
from pathlib import Path

PACKAGING = Path(SPECPATH)
SOURCES = PACKAGING.parent / "scripts"
TESTS = [path.name for path in (SOURCES / "verification").glob("test_*.py")]

analysis = Analysis(
    [str(SOURCES / "autopcb" / "__main__.py")],
    pathex=[str(SOURCES)],
    datas=[
        (str(SOURCES / "autopcb" / name), "autopcb")
        for name in ("autopcb.svg", "catalog.json", "phone_sentences.json", "serve.html")
    ],
    hookspath=[str(PACKAGING / "hooks")],
    # AutoPCB uses none of these, and Qt Network brings an OpenSSL from wherever the
    # building computer has one.
    excludes=["PySide6.QtNetwork", "readline", "setuptools"],
)
if sys.platform == "linux":
    # The Debian package depends on the packages that hold these.
    analysis.exclude_system_libraries()
elif sys.platform == "win32":
    # Windows 10 and later contain the C runtime.
    analysis.binaries = [
        entry
        for entry in analysis.binaries
        if not Path(entry[0]).name.lower().startswith(("api-ms-win-", "ucrtbase"))
    ]

archive = PYZ(analysis.pure)
programs = [
    EXE(
        archive,
        analysis.scripts,
        exclude_binaries=True,
        name=name,
        console=console,
        icon=sys.argv[1],
        version=sys.argv[2] if sys.platform == "win32" else None,
    )
    for name, console in (("AutoPCB", True), ("AutoPCBw", False))
    if console or sys.platform == "win32"
]
COLLECT(
    *programs,
    analysis.binaries,
    analysis.datas,
    Tree(
        str(SOURCES),
        prefix="engine",
        excludes=["__pycache__", "desktop.ini", "*.pyc", "*.egg-info", *TESTS],
    ),
    name="AutoPCB",
)
