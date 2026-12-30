"""attempt_summary.py: condense the search attempts of a preview for the run record.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import collections


class AttemptSummary:
    """Condenses the attempts of a preview result for the run record."""

    def __call__(self, result: dict) -> list[dict]:
        """Summarize a result's search attempts.

        Inputs:
            result: Preview result with attempts and, when rejected, its validation.
        Outputs:
            One summary per attempt, limited to four trials and four orders each and
            three
            rejected candidates. A rejected native validation adds one summary that
            lists the new violations, parity findings and connections that are not there.
        """
        summaries = [self._search(attempt) for attempt in result.get("attempts", [])]
        validation = result.get("validation", {})
        if result.get("status") == "rejected" and validation:
            summaries.append(self._rejection(validation))
        return summaries

    @staticmethod
    def _search(attempt: dict) -> dict:
        """The record of one search attempt."""
        search = attempt.get("search", {})
        orders = [
            {
                "order": trial.get("order", [])[:20],
                "nets_reached": trial.get("nets_reached", 0),
                "complete_candidates": trial.get("complete_candidates", 0),
            }
            for placement in attempt.get("trials", [])[:4]
            for trial in placement.get("orders", [])[:4]
        ]
        ignored_zones = max(
            (
                placement.get("ignored_zone_count", 0)
                for placement in attempt.get("trials", [])
            ),
            default=0,
        )
        zone_count = max(
            (
                placement.get("zone_count", placement.get("ignored_zone_count", 0))
                for placement in attempt.get("trials", [])
            ),
            default=0,
        )
        zone_modes = {
            placement.get("zone_connectivity", "unfilled")
            for placement in attempt.get("trials", [])
        }
        joint = next(
            (
                placement["joint_plan"]
                for placement in attempt.get("trials", [])
                if placement.get("joint_plan")
            ),
            None,
        )
        return {
            "status": attempt.get("status"),
            "reason": attempt.get("reason"),
            "joint_plan": joint,
            "limits_hit": search.get("limits_hit", []),
            "failures": search.get("failures", {}),
            "failure_details": search.get("failure_details", {}),
            "cut_off": sorted(
                {
                    name
                    for placement in attempt.get("trials", [])
                    for name in placement.get("cut_off", [])
                }
            ),
            "checkpoints": attempt.get("checkpoints", []),
            "orders": orders,
            "ignored_zone_count": ignored_zones,
            "zone_count": zone_count,
            "zone_connectivity": "refilled"
            if zone_modes == {"refilled"}
            else "unfilled",
            "rejected_candidates": attempt.get("rejected_candidates", [])[:3],
            "routing_cost": attempt.get("routing_cost"),
            "rework_cost": attempt.get("rework_cost"),
            "path_calls": search.get("path_calls"),
            "elapsed_seconds": search.get("elapsed_seconds"),
        }

    def _rejection(self, validation: dict) -> dict:
        """The record of a native validation that refused the candidate."""
        representative_findings = {}
        for item in validation.get("new_violations", []):
            representative_findings.setdefault(
                (item.get("severity"), item.get("type")), item
            )
        parity = validation.get("new_schematic_parity", [])
        reasons = self._reasons(validation, parity)
        return {
            "status": "native_validation_rejected",
            "reason": "Native validation: "
            + ("; ".join(reasons) or "candidate failed native checks"),
            "rejected_candidates": [
                {
                    "reason": f"{item.get('type', 'finding')}: {item.get('description', '')}"[
                        :600
                    ],
                    "items": item.get("items", [])[:4],
                }
                for item in list(representative_findings.values())[:8]
            ]
            + [
                {
                    "reason": f"Schematic parity: {item.get('description', item.get('type', 'finding'))}"[
                        :600
                    ]
                }
                for item in parity[:3]
            ]
            + [
                {
                    "reason": f"Existing connection on {item.get('net', 'unknown net')} would be broken",
                    "net": item.get("net"),
                    "representative": item.get("representative"),
                    "disconnected_items": item.get("disconnected_items", []),
                }
                for item in validation.get("broken_existing_connections", [])[:3]
            ],
            "path_calls": 0,
            "elapsed_seconds": 0,
        }

    @staticmethod
    def _reasons(validation: dict, parity: list) -> list[str]:
        """What the native validation found against the candidate, in words."""
        counts = collections.Counter(
            f"{item.get('severity', 'finding')} {item.get('type', 'unknown')}"
            for item in validation.get("new_violations", [])
        )
        reasons = [f"{count} new {kind}" for kind, count in sorted(counts.items())]
        if parity:
            reasons.append(f"{len(parity)} new schematic parity findings")
        if validation.get("new_style_issues"):
            reasons.append(
                "new routing style issues: " + ", ".join(validation["new_style_issues"])
            )
        if validation.get("unjoined_nets"):
            reasons.append(
                "new tracks that leave parts of their net apart: "
                + ", ".join(validation["unjoined_nets"])
            )
        for field, label in (
            ("net_identity_changes", "changed net assignments"),
            ("broken_existing_connections", "broken existing connections"),
        ):
            if validation.get(field):
                reasons.append(f"{len(validation[field])} {label}")
        before, after = (
            validation.get("baseline_unconnected"),
            validation.get("candidate_unconnected"),
        )
        if isinstance(before, int) and isinstance(after, int) and after > before:
            reasons.append(f"open connections increased from {before} to {after}")
        if validation.get("reference_comparison", {}).get("status") == "degraded":
            reasons.append("reference copper degraded")
        if validation.get("misplaced_parts"):
            reasons.append(
                "a moved part stands on another part, off the board or further "
                f"from the chip it supplies: {', '.join(validation['misplaced_parts'])}"
            )
        return reasons


summarize_attempts = AttemptSummary()
