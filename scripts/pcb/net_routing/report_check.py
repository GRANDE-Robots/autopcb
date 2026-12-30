"""report_check.py: compare the native DRC findings of a resumed candidate with
those of its baseline.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import collections
import json
from pcb.route_validation import _new_dangling_indices
from pcb.route_validation import added_violation_keys
from pcb.route_validation import changed_errors


class NativeErrorCheck:
    """Compares the native errors of a resumed candidate with its baseline."""

    def __call__(self, baseline: dict, candidate: dict) -> None:
        """Allow resolved errors and clearances that have not shrunk; refuse changed, new
        or unidentified errors."""

        def error_evidence(summary: dict) -> list[dict]:
            """Return the native errors of a DRC summary; raise RuntimeError when the
            evidence is incomplete."""
            try:
                error_count = sum(
                    value[1] == "error" for value in summary["violation_keys"]
                )
            except (KeyError, IndexError, TypeError) as error:
                raise RuntimeError("Incomplete native error evidence") from error
            if summary.get("errors", error_count) != error_count:
                raise RuntimeError("Incomplete native error evidence")
            details = summary.get("error_details")
            if details is None and not error_count:
                return []
            if not isinstance(details, list) or len(details) != error_count:
                raise RuntimeError("Incomplete native error evidence")
            findings = []
            for detail in details:
                try:
                    finding = json.loads(detail)
                    items = finding.get("items")
                    if (
                        finding.get("severity") != "error"
                        or not finding.get("type")
                        or not finding.get("description")
                        or not isinstance(items, list)
                        or not items
                        or any(
                            not isinstance(item, dict)
                            or not isinstance(item.get("uuid"), str)
                            or not item["uuid"]
                            for item in items
                        )
                    ):
                        raise ValueError("unidentified finding")
                except (TypeError, ValueError, AttributeError) as error:
                    raise RuntimeError("Incomplete native error evidence") from error
                findings.append(finding)
            return findings

        changed = changed_errors(error_evidence(baseline), error_evidence(candidate))
        if changed:
            raise RuntimeError(
                "The preview adds, changes or worsens a KiCad error: "
                + changed[0]["description"]
            )


verify_unchanged_native_errors = NativeErrorCheck()


class ResumeReportCheck:
    """Compares the native DRC findings of a resumed candidate with its baseline."""

    def __call__(
        self,
        baseline: dict,
        candidate: dict,
        *,
        expected_opens: int,
        identical_inputs: bool = False,
        stable_connection_items: dict[str, str] | None = None,
        allow_open_increase: bool = False,
    ) -> None:
        """Compare independent native DRC findings, including identities, on resume."""
        if not isinstance(allow_open_increase, bool):
            raise ValueError("Open-increase permission must be boolean")
        if identical_inputs:
            self._check_identical(baseline, candidate)
        self._check_opens(baseline, candidate, expected_opens, allow_open_increase)
        if candidate.get("ignored_checks") != baseline.get("ignored_checks"):
            raise RuntimeError("Resumed candidate changed ignored DRC checks")
        compare_ends = self._check_dangling_ends(baseline, candidate)
        for field, label in (
            ("violation_keys", "violations"),
            ("parity_keys", "schematic parity"),
        ):
            old = self._counted_keys(
                baseline, field, label, compare_ends, identical_inputs
            )
            new = self._counted_keys(
                candidate, field, label, compare_ends, identical_inputs
            )
            added_keys = added_violation_keys(
                old, new, stable_connection_items if field == "violation_keys" else None
            )
            if added_keys:
                additions = collections.Counter()
                for finding, count in added_keys.items():
                    additions[f"{finding[1]} {finding[0]}"] += count
                detail = ", ".join(
                    f"{count} {kind}" for kind, count in sorted(additions.items())
                )
                raise RuntimeError(
                    f"Resumed candidate introduces native {label}: {detail}"
                )
        verify_unchanged_native_errors(baseline, candidate)

    @staticmethod
    def _check_identical(baseline: dict, candidate: dict) -> None:
        """Refuse counts that differ although both boards are the same."""
        fields = (
            "open_connections",
            "errors",
            "warnings",
            "exclusions",
            "parity_findings",
        )
        if any(
            field not in baseline or baseline.get(field) != candidate.get(field)
            for field in fields
        ):
            raise RuntimeError("Identical-source DRC counts disagree")

    @staticmethod
    def _check_opens(
        baseline: dict, candidate: dict, expected_opens: int, allow_open_increase: bool
    ) -> None:
        """Refuse an open-connection count other than the expected one."""
        baseline_opens = baseline.get("open_connections")
        if (
            isinstance(baseline_opens, bool)
            or not isinstance(baseline_opens, int)
            or baseline_opens < 0
            or isinstance(expected_opens, bool)
            or not isinstance(expected_opens, int)
            or expected_opens < 0
            or candidate.get("open_connections") != expected_opens
            or (not allow_open_increase and expected_opens > baseline_opens)
        ):
            raise RuntimeError(
                "Resumed candidate open-connection count does not match native DRC"
            )

    @staticmethod
    def _check_dangling_ends(baseline: dict, candidate: dict) -> bool:
        """Refuse new dangling-track ends where both summaries list them.

        Outputs:
            Whether they do, so that the violation keys leave these ends out.
        """
        old_ends, new_ends = (
            baseline.get("dangling_warnings"),
            candidate.get("dangling_warnings"),
        )
        compare_ends = isinstance(old_ends, list) and isinstance(new_ends, list)
        if compare_ends:
            try:
                added_ends = _new_dangling_indices(old_ends, new_ends)
                if added_ends:
                    raise RuntimeError(
                        f"Resumed candidate introduces native violations: {len(added_ends)} dangling-track endpoints"
                    )
            except (TypeError, ValueError) as error:
                raise RuntimeError(
                    "Incomplete native dangling-track evidence"
                ) from error
        return compare_ends

    @staticmethod
    def _counted_keys(
        summary: dict,
        field: str,
        label: str,
        compare_ends: bool,
        identical_inputs: bool,
    ) -> collections.Counter:
        """Count the finding keys of one field of a DRC summary.

        Inputs:
            summary: DRC summary.
            field: violation_keys or parity_keys.
            label: Its name in the refusal of incomplete evidence.
            compare_ends: Whether dangling-track ends are compared on their own.
            identical_inputs: Whether both boards are the same.
        """
        try:

            def key(value):
                """Return a violation key; the connection-width warnings of an
                identical board ignore their items."""
                # KiCad can attach a connection-width warning to a different
                # adjacent segment when rerunning the *identical* board.
                if (
                    identical_inputs
                    and field == "violation_keys"
                    and value[0] == "connection_width"
                    and value[1] == "warning"
                ):
                    return value[0], value[1], ()
                return value[0], value[1], tuple(value[2])

            return collections.Counter(
                key(value)
                for value in summary[field]
                if not (
                    compare_ends
                    and field == "violation_keys"
                    and value[0] == "track_dangling"
                )
            )
        except (TypeError, KeyError, IndexError) as error:
            raise RuntimeError(f"Incomplete native {label} evidence") from error


verify_resume_reports = ResumeReportCheck()
