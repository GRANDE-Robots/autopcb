"""about.py: the copyright, license and source code of this AutoPCB.

The command line shows them for ``--version`` and the desktop in Help > About AutoPCB.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from importlib import metadata
from pathlib import Path
import sys

from autopcb.version import VERSION


class About:
    """What AutoPCB says about itself."""

    COPYRIGHT = "Copyright (C) 2026 GRANDE Robots and Aaron John Sabu"
    SOURCE = f"https://github.com/GRANDE-Robots/autopcb/tree/v{VERSION}"
    # The lines that GNU programs print for --version.
    VERSION_TEXT = f"""\
AutoPCB {VERSION}
{COPYRIGHT}
License GPLv3+: GNU GPL version 3 or later <https://gnu.org/licenses/gpl.html>.
This is free software: you are free to change and redistribute it.
There is NO WARRANTY, to the extent permitted by law."""

    @staticmethod
    def license_texts() -> list[Path]:
        """Return the files and folders that hold the license texts.

        An installed program has them in its ``licenses`` folder, a source checkout in
        ``LICENSE`` and ``packaging/licenses``, and a Python package only the GPL.
        """
        if getattr(sys, "frozen", False):
            return [Path(sys.executable).resolve().parent / "licenses"]
        root = Path(__file__).resolve().parents[2]
        if (root / "packaging" / "licenses").is_dir():
            return [root / "LICENSE", root / "packaging" / "licenses"]
        package = metadata.distribution("autopcb")
        return [
            Path(package.locate_file(file))
            for file in package.files or ()
            if file.name == "LICENSE"
        ]
