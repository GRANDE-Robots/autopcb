"""preview_judge.py: decide whether a preview improves the board and which
alternative to keep.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations


class PreviewJudge:
    """Decides whether native preview results improve a board and which alternative to
    keep."""

    @staticmethod
    def is_improvement(
        previous_opens: int, candidate_opens: int, reference: dict
    ) -> bool:
        """Say whether a candidate improves the retained board.

        Inputs:
            previous_opens: Open connections of the retained board.
            candidate_opens: Open connections of the candidate.
            reference: Reference-copper comparison of the candidate.
        Outputs:
            False when the reference copper degraded or the candidate has more opens.
            True when it has fewer opens. With equal opens, True only when the
            comparable missing reference samples decreased.
        """
        if reference.get("status") == "degraded":
            return False
        if candidate_opens < previous_opens:
            return True
        if candidate_opens != previous_opens:
            return False
        counts = reference.get("comparable_missing_samples")
        return (
            isinstance(counts, list)
            and len(counts) == 2
            and all(
                isinstance(value, int) and not isinstance(value, bool) and value >= 0
                for value in counts
            )
            and counts[1] < counts[0]
        )

    @staticmethod
    def repair_alternatives(
        candidates: list[dict], workers: int
    ) -> tuple[list[dict], list[dict]]:
        """Try independent repair kinds concurrently without merging their copper."""
        if not isinstance(candidates, list) or workers not in {1, 2}:
            raise ValueError("Repair alternatives need a list and one or two workers")
        if not candidates:
            return [], []
        indices = [0]
        if workers > 1 and len(candidates) > 1:
            first_is_move = bool(candidates[0].get("movable"))
            other = next(
                (
                    i
                    for i in range(1, len(candidates))
                    if bool(candidates[i].get("movable")) != first_is_move
                ),
                1,
            )
            indices.append(other)
        return (
            [candidates[i] for i in indices],
            [item for i, item in enumerate(candidates) if i not in indices],
        )

    @staticmethod
    def select_alternative(results: list[dict], previous_opens: int) -> dict:
        """Select one checked preview; alternative board changes are never combined."""
        if not results:
            raise ValueError("A repair selection needs at least one result")
        valid = [
            item
            for item in results
            if item.get("status") == "validated_preview"
            and not item.get("new_style_issues")
            and PreviewJudge.is_improvement(
                previous_opens,
                item["validation"]["candidate_unconnected"],
                item["validation"].get("reference_comparison", {}),
            )
        ]
        if valid:
            return min(
                valid, key=lambda item: item["validation"]["candidate_unconnected"]
            )
        neutral = next(
            (
                item
                for item in results
                if PreviewJudge.neutral_eligible(item, previous_opens)
            ),
            None,
        )
        if neutral is not None:
            return neutral
        return next(
            (item for item in results if item.get("status") == "validated_preview"),
            next(
                (item for item in results if item.get("status") == "rejected"),
                results[0],
            ),
        )

    @staticmethod
    def neutral_eligible(result: dict, best_opens: int) -> bool:
        """Use an equal-open preview only as a temporary, validated search branch."""
        validation = result.get("validation", {})
        reference = validation.get("reference_comparison", {})
        return (
            result.get("status") == "validated_preview"
            and result.get("new_style_issues") in ((), [])
            and validation.get("status") == "no_new_drc_violations"
            and validation.get("schematic_parity_checked") is True
            and validation.get("candidate_unconnected") == best_opens
            and reference.get("status")
            in {"unchanged_sampled", "unverified", "no_high_speed_classification"}
            and not PreviewJudge.is_improvement(best_opens, best_opens, reference)
        )
