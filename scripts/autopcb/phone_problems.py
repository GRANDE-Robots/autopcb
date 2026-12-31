"""phone_problems.py: list the findings of the last check of a project for the phone page.

The list is read from the report that ``autopcb verify`` publishes, so it is there for a
check of the phone, the desktop or the terminal, also after the server started again.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path

from autopcb.findings import VerificationFindings
from core.project import ProjectPaths, SourceSnapshot


class LastProblems:
    """The findings of the last published check, grouped by message, the worst first."""

    # One message can be at hundreds of places, as that of open connections is.
    PLACES = 50

    def __call__(self, paths: ProjectPaths, report: Path) -> dict:
        """List the findings of a check report.

        Inputs:
            paths: The project's files now.
            report: The report that verify published; it need not exist.
        Outputs:
            ``checked``, when that check was published in seconds since 1970, or None
            without one, and then ``rows``: for each message its check, severity,
            whether its places are on the board, their number and at most PLACES of
            them, each with a name and [x, y] in mm, or None without a position. With a
            check also ``changed``: whether files differ from the checked ones. Raises
            ValueError when the report cannot be read.
        """
        try:
            checked = report.stat().st_mtime
            found = json.loads(report.read_text(encoding="utf-8"))
            inputs = found["inputs"]
            rows = VerificationFindings(found).rows()
        except FileNotFoundError:
            return {"checked": None, "rows": []}
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError(
                f"The report of the last check cannot be read: {report}"
            ) from error
        changed = True  # files that cannot be read are not the checked ones
        with contextlib.suppress(OSError, ValueError):
            changed = SourceSnapshot.capture(paths).hashes != inputs
        return {
            "checked": checked,
            "changed": changed,
            "rows": [
                {
                    "check": row.check,
                    "severity": row.severity,
                    "message": row.message,
                    "on_board": row.on_board,
                    "count": len(row.places),
                    "places": [
                        {"name": name, "at": at}
                        for name, at in row.places[: self.PLACES]
                    ],
                }
                for row in rows
            ],
        }
