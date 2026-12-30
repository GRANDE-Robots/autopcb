"""batches.py: choose which widenings to keep when trial checks conflict.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from collections import deque

from pcb.widths.proofs import ConnectivityRegression


class WidthBatches:
    """Chooses which widenings to keep when trial checks conflict."""

    @staticmethod
    def reduce_conflicts(
        targets: dict[str, int], minima: dict[str, int], conflicts: list[dict]
    ) -> tuple[dict[str, int], set[str]]:
        """Try the required minimum before deferring a conflicting widening.

        Inputs:
            targets: Mapping from uuid to the trial width, in nm.
            minima: Mapping from uuid to the required width, in nm.
            conflicts: New findings of the trial.
        Outputs:
            (revised targets, deferred uuids). A conflicting target above its minimum
            falls back to the minimum; one already at its minimum is deferred. Raises
            RuntimeError when no conflict names a target.
        """
        implicated = set()
        for finding in conflicts:
            hits = {item["uuid"] for item in finding.get("items", [])} & set(targets)
            implicated.update(hits)
        if not implicated:
            raise RuntimeError("A new finding is unattributed to the width edits")
        result, deferred = dict(targets), set()
        for uid in implicated:
            if result[uid] > minima[uid]:
                result[uid] = minima[uid]
            else:
                del result[uid]
                deferred.add(uid)
        return result, deferred

    @staticmethod
    def select(
        targets: dict[str, int],
        minima: dict[str, int],
        check,
        *,
        max_checks: int,
        progress=print,
    ) -> tuple[dict[str, int], set[str]]:
        """Keep accepted copper while partitioning interacting or obstructed edits.

        Inputs:
            targets: Mapping from uuid to the trial width, in nm.
            minima: Mapping from uuid to the required width, in nm.
            check: Callable that takes a proposal and returns its new findings, an empty
                list when it passes.
            max_checks: Most checks to run.
            progress: Callable that receives progress text.
        Outputs:
            (accepted widths, deferred uuids).
        """
        accepted, pending = {}, deque([dict(targets)] if targets else [])
        for iteration in range(max_checks):
            if not pending:
                break
            batch = pending.popleft()
            progress(
                f"Width batch {iteration + 1}: checking {len(batch)} edits, {len(accepted)} retained"
            )
            try:
                conflicts = check(accepted | batch)
            except ConnectivityRegression as error:
                progress(f"  Rejected trial: {error}")
                conflicts = None
            if conflicts == []:
                accepted.update(batch)
                progress(f"  Retained {len(accepted)} checked repairs")
                continue
            if conflicts:
                try:
                    revised, _ = WidthBatches.reduce_conflicts(batch, minima, conflicts)
                except RuntimeError:
                    revised = None
                if revised is not None:
                    if revised:
                        pending.appendleft(revised)
                    continue
            if any(width > minima[uid] for uid, width in batch.items()):
                pending.appendleft({uid: minima[uid] for uid in batch})
            elif len(batch) > 1:
                keys = sorted(batch)
                middle = len(keys) // 2
                pending.appendleft({uid: batch[uid] for uid in keys[middle:]})
                pending.appendleft({uid: batch[uid] for uid in keys[:middle]})
            progress(
                "  Separating interacting widenings; saved copper remains unchanged"
            )
        return accepted, set(targets) - set(accepted)
