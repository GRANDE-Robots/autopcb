"""findings.py: turn a verification report into the rows and counts that AutoPCB shows.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class Finding:
    """One message of a check, with every place that has it.

    Each place is the names of the items there and their first (x, y) in mm, or None.
    """

    check: str
    message: str
    severity: str
    on_board: bool = True
    places: list[tuple[str, tuple[float, float] | None]] = field(default_factory=list)

    WORDS = {"blocked": "Switched off"}

    @property
    def label(self) -> str:
        """How serious the finding is and which check made it, for the list."""
        word = self.WORDS.get(self.severity, self.severity.capitalize())
        return f"{word} · {self.check}"


class LastCheck:
    """The verdict of the last check of a project, and whether it still holds."""

    def __init__(self, nothing: str):
        """Start without a check, and show ``nothing`` as long as there is none."""
        self.nothing = nothing
        self.summary = self.checked = ""
        self.inputs = self.loaded = None

    def found(self, report: dict, at: datetime) -> None:
        """Take over a new verify report that ended at a local time."""
        self.summary = VerificationFindings(report).summary()
        self.checked, self.inputs = f"{at:%Y-%m-%d %H:%M}", report["inputs"]

    @property
    def newer(self) -> bool:
        """Whether the check read other files than the board on screen, if there is one."""
        return self.loaded is not None and self.loaded != self.inputs

    def __call__(self, *, running: bool = False) -> str:
        """The verdict with its age.

        Inputs:
            running: Whether a new check is running.
        """
        if running:
            old = f" The list is that of {self.checked}." if self.checked else ""
            return f"Checking…{old}"
        if not self.checked:
            return self.nothing
        changed = " · The files have changed since this check" if self.newer else ""
        return f"{self.summary} · checked {self.checked}{changed}"


class VerificationFindings:
    """Groups the findings of a verification report by message, the worst first."""

    CHECKS = {
        "erc": "Schematic",
        "ERC": "Schematic",
        "violations": "Board",
        "DRC": "Board",
        "unconnected_items": "Open connection",
        "schematic_parity": "Board and schematic",
    }
    RANKS = {"error": 0, "blocked": 1, "warning": 2, "review": 3}
    REFERENCE = {
        "sampled_reference_gap": "Gap in sampled reference copper",
        "via_transition": "Layer transition needs return-path review",
        "unsupported_trace": "Trace geometry needs reference review",
    }

    def __init__(self, report: dict):
        """Group the findings of a verify report."""
        self.report = report
        self.groups: dict[tuple, Finding] = {}
        for item in report["native"]["findings"]:
            self._add(
                self.CHECKS.get(item["check"], item["check"]),
                item["description"],
                item["severity"],
                item["positions_mm"],
                on_board=item["check"] != "erc",
            )
        reference = report.get("reference_screen") or {}
        for message in reference.get("blockers", []):
            self._add("Return path", message, "review", [])
        for finding in reference.get("findings", []):
            self._add_reference(finding)
        if blocker := report.get("electrical_review_blocker"):
            self._add("Electrical review", blocker, "review", [])

    def _add(self, check, message, severity, positions, *, on_board=True) -> None:
        """Add one finding to the group of its message.

        Inputs:
            check: Name of the check for the list.
            message: What was found.
            severity: KiCad's severity, ``blocked`` for a check that the project
                ignores, or ``review``.
            positions: Places in mm, with the name of the item when it has one.
            on_board: False when the places are on a schematic sheet.
        """
        group = self.groups.setdefault(
            (check, message, severity), Finding(check, message, severity, on_board)
        )
        names = " and ".join(
            place["description"] for place in positions if place.get("description")
        )
        at = (positions[0]["x"], positions[0]["y"]) if positions else None
        group.places.append((names, at))

    def _add_reference(self, finding: dict) -> None:
        """Add a finding of the reference-copper screen, one for each gap along a trace."""
        route = f"{finding['net']} on {finding['signal_layer']}"
        spans = finding.get("gap_spans")
        for span in spans or ():
            pads = ", ".join(
                f"{pad['reference']}.{pad['pad']}" for pad in span["endpoint_pads"]
            )
            detail = f"Gap on {finding['reference_layer']}" + (
                f" at {pads}" if pads else ""
            )
            self._add(
                "Return path", f"{route} · {detail}", "review", [span["position_mm"]]
            )
        if not spans:
            detail = (
                "No single reference polygon spans the trace on "
                f"{finding['reference_layer']}"
                if spans == []
                else self.REFERENCE[finding["type"]]
            )
            self._add(
                "Return path",
                f"{route} · {detail}",
                "review",
                finding["positions_mm"],
            )

    def rows(self) -> list[Finding]:
        """The grouped findings, the worst first."""
        return sorted(
            self.groups.values(),
            key=lambda row: self.RANKS.get(row.severity, len(self.RANKS)),
        )

    def counts(self) -> list[str]:
        """How many findings of each kind there are besides open connections."""
        count = Counter()
        for row in self.groups.values():
            if row.check != self.CHECKS["unconnected_items"]:
                count[row.severity] += len(row.places)
        native = self.report["native"]
        error = "other error" if native["open_connections"] else "error"
        return [
            f"{number} {one if number == 1 else many}"
            for number, one, many in (
                (count["error"], error, f"{error}s"),
                (count["warning"], "warning", "warnings"),
                (count["blocked"], "check switched off", "checks switched off"),
                (count["review"], "point to review", "points to review"),
            )
            if number > 0 or (not native["passed"] and one == error)
        ]

    def summary(self) -> str:
        """What the checks found, in one sentence."""
        opens = self.report["native"]["open_connections"]
        first = (
            "KiCad's checks pass"
            if self.report["native"]["passed"]
            else f"{opens} open connection" + ("" if opens == 1 else "s")
        )
        return " · ".join([first, *self.counts()])
