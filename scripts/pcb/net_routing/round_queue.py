"""round_queue.py: order, pair, defer and split the queued search rounds.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from copy import deepcopy
from core.compat import strict_zip
from pcb.net_routing.recovery import RecoveryPolicy
from pcb.net_routing.recovery import next_stage
from pcb.net_routing.recovery import recovery_preference


class RoundQueue:
    """Operations on the queue of pending search rounds; each round is a list of
    requests."""

    @staticmethod
    def targets(batch: list) -> tuple[str, ...]:
        """Count repair neighbors as dependencies, not as independent targets."""
        if not isinstance(batch, list) or not batch:
            raise ValueError("A queued routing round must contain requests")
        names = []
        for request in batch:
            if not isinstance(request, dict):
                raise ValueError("A queued routing request must be an object")
            nets = request.get("nets")
            if not isinstance(nets, list) or not nets:
                raise ValueError("A queued routing request needs target nets")
            targets = (
                nets[:1] if request.get("rip_up") or request.get("movable") else nets
            )
            for item in targets:
                name = item.get("name") if isinstance(item, dict) else None
                if not isinstance(name, str) or not name:
                    raise ValueError("A queued target needs a net name")
                if name not in names:
                    names.append(name)
        return tuple(names)

    @staticmethod
    def pop_fair(queue: list, attempts: dict, priorities: dict) -> list:
        """Try less-explored, higher-priority, simpler searches before repairs."""
        if (
            not isinstance(queue, list)
            or not queue
            or not isinstance(attempts, dict)
            or not isinstance(priorities, dict)
        ):
            raise ValueError(
                "Fair scheduling needs a queue, attempt counts and priorities"
            )
        if any(
            not isinstance(name, str)
            or isinstance(value, bool)
            or not isinstance(value, int)
            or value < 0
            for name, value in attempts.items()
        ):
            raise ValueError("Target attempt counts must be nonnegative integers")
        if any(
            not isinstance(name, str)
            or isinstance(value, bool)
            or not isinstance(value, int)
            for name, value in priorities.items()
        ):
            raise ValueError("Target priorities must be integers")

        def rank(index: int) -> tuple[int, int, int, int]:
            """Return the sort key of a queued round: fewest attempts, best priority,
            lowest recovery stage, queue position."""
            names = RoundQueue.targets(queue[index])
            early = set()
            for request in queue[index]:
                flag = request.get("early_rework", False)
                if not isinstance(flag, bool) or (
                    flag and request.get("recovery_stage") != 4
                ):
                    raise ValueError("Invalid early rework marker")
                if flag:
                    early.update(RoundQueue.targets([request]))
            effective = {
                name: max(0, attempts.get(name, 0) - int(name in early))
                for name in names
            }
            minimum = min(effective.values())
            priority = min(
                priorities.get(name, 100)
                for name in names
                if effective[name] == minimum
            )
            stages = []
            for request in queue[index]:
                stage = request.get("recovery_stage", 0)
                if isinstance(stage, bool) or not isinstance(stage, int) or stage < 0:
                    raise ValueError("Recovery stages must be nonnegative integers")
                if any(
                    effective[name] == minimum and priorities.get(name, 100) == priority
                    for name in RoundQueue.targets([request])
                ):
                    stages.append(-1 if request.get("early_rework", False) else stage)
            return minimum, priority, min(stages), index

        return queue.pop(min(range(len(queue)), key=rank))

    @staticmethod
    def pair_ordinary(
        queue: list, primary: list, attempts: dict, priorities: dict, workers: int
    ) -> list:
        """Pair different ordinary retries as independent, competing previews."""
        if workers not in {1, 2}:
            raise ValueError("Use one or two workers")

        def ordinary(batch):
            """Say whether a round is one ordinary request below the repair stage."""
            return (
                len(batch) == 1
                and not batch[0].get("rip_up")
                and not batch[0].get("movable")
                and batch[0].get("recovery_stage", 0) < 4
            )

        if workers == 1 or not ordinary(primary):
            return primary
        primary_nets = set(RoundQueue.targets(primary))
        ranked = list(queue)
        while ranked:
            candidate = RoundQueue.pop_fair(ranked, attempts, priorities)
            if ordinary(candidate) and primary_nets.isdisjoint(
                RoundQueue.targets(candidate)
            ):
                index = next(i for i, item in enumerate(queue) if item is candidate)
                return [*primary, *queue.pop(index)]
        return primary

    @staticmethod
    def deferred_position(queue: list, target: str, required: int) -> int:
        """Find a place after a number of distinct other pending targets."""
        seen = set()
        position = 0
        while position < len(queue) and len(seen) < required:
            for request_index, request in enumerate(queue[position]):
                nets = request.get("nets")
                if not nets:
                    seen.add(("pending", position, request_index))
                    continue
                targets = (
                    nets[:1]
                    if request.get("rip_up") or request.get("movable")
                    else nets
                )
                seen.update(item["name"] for item in targets if item["name"] != target)
            position += 1
        return position

    @staticmethod
    def defer_alternatives(
        queue: list, candidates: list[dict], *, defer_rounds: int
    ) -> None:
        """Give distinct other targets a turn between costly repair alternatives."""
        for index, candidate in enumerate(candidates):
            target = candidate["nets"][0]["name"]
            required = (index + 1) * defer_rounds
            position = (
                RoundQueue.deferred_position(queue, target, required)
                if required
                else min(index, len(queue))
            )
            queue.insert(position, [candidate])

    @staticmethod
    def invalidate_compiled(queue: list) -> None:
        """Replace old-board repair hypotheses with one fresh marker per target."""
        result, seen = [], set()
        for batch in queue:
            ordinary = []
            for request in batch:
                if request.get("recovery_stage") != 4:
                    ordinary.append(request)
                    continue
                if ordinary:
                    result.append(ordinary)
                    ordinary = []
                target = request["nets"][0]["name"]
                if target in seen:
                    continue
                seen.add(target)
                marker = deepcopy(request)
                marker["nets"] = marker["nets"][:1]
                marker["checkpoint_offset"] = 0
                for field in ("rip_up", "movable", "orders", "recovery_preference"):
                    marker.pop(field, None)
                result.append([marker])
            if ordinary:
                result.append(ordinary)
        queue[:] = result

    @staticmethod
    def drop_connected(queue: list, open_nets) -> None:
        """Remove connected nets, and work left without a net, from the queue.

        Inputs:
            queue: Queued rounds without compiled repairs, changed in place.
            open_nets: Names of the nets that still have an open connection.
        """
        result = []
        for batch in queue:
            remaining = [
                {
                    **request,
                    "nets": [n for n in request["nets"] if n["name"] in open_nets],
                }
                for request in batch
            ]
            if remaining := [request for request in remaining if request["nets"]]:
                result.append(remaining)
        queue[:] = result

    @staticmethod
    def unfinished_combined(requests: list[dict], result: dict) -> list[dict]:
        """Retain failed work when another independent batch was accepted."""
        attempts = result.get("attempts")
        if (
            not isinstance(attempts, list)
            or len(attempts) != len(requests)
            or any(not isinstance(attempt, dict) for attempt in attempts)
        ):
            raise RuntimeError("Combined preview has incomplete batch attempts")
        completed = {"geometric_candidate_only", "already_connected"}
        retryable = {"no_complete_candidate_found", "checkpoint_exhausted"}
        unfinished = []
        for request, attempt in strict_zip(requests, attempts):
            status = attempt.get("status")
            if status in retryable:
                unfinished.append(request)
            elif status not in completed:
                raise RuntimeError(
                    f"Unsupported combined batch attempt status: {status!r}"
                )
        return unfinished

    @staticmethod
    def rejected_retries(
        fresh: list, previous: object, recovery: RecoveryPolicy
    ) -> list:
        """Rebuild rejected searches from the current plan, never old geometry."""
        if not isinstance(previous, dict) or previous.get("outcome") != "rejected":
            return []
        targets = {}
        for attempt in previous.get("attempts", []):
            if (
                not isinstance(attempt, dict)
                or attempt.get("status") != "geometric_candidate_only"
            ):
                continue
            for checkpoint in attempt.get("checkpoints", []):
                if not isinstance(checkpoint, dict):
                    continue
                name, stage, index = (
                    checkpoint.get("net"),
                    checkpoint.get("stage"),
                    checkpoint.get("index", 0),
                )
                if (
                    isinstance(name, str)
                    and name
                    and isinstance(stage, int)
                    and not isinstance(stage, bool)
                    and 0 <= stage <= 4
                    and isinstance(index, int)
                    and not isinstance(index, bool)
                    and index >= 0
                ):
                    targets.setdefault(name, (stage, index))
        retries = []
        for group in fresh:
            for request in group:
                for net in request["nets"]:
                    if net["name"] not in targets:
                        continue
                    stage, index = targets.pop(net["name"])
                    rebuilt = deepcopy(request)
                    rebuilt["nets"] = [deepcopy(net)]
                    while rebuilt.get("recovery_stage", 0) < stage:
                        rebuilt = next_stage(rebuilt, recovery)
                        if rebuilt is None:
                            break
                    if rebuilt is not None:
                        rebuilt["checkpoint_offset"] = index
                        retries.append([rebuilt])
        return retries

    @staticmethod
    def split_failed(
        queue: list,
        requests: list[dict],
        island_counts: dict[str, int],
        result: dict | None = None,
        recovery: RecoveryPolicy | None = None,
    ) -> None:
        """Requeue the parts of a failed round.

        Inputs:
            queue: Pending rounds, changed in place.
            requests: Requests of the failed round.
            island_counts: Copper island count by net name.
            result: The round's result, or None.
            recovery: Recovery policy, or the default.
        Outputs:
            None. A round of several requests becomes one round each. A request for
            several nets is split by net. A single net advances its checkpoint offset
            or escalates to the next recovery stage, and may add an early-rework
            marker. One proved cut off goes straight to the repair stage. Split parts go
            to the front of the queue, an escalated request waits behind other pending
            targets. A repair transaction and a joint plan for the whole board are
            dropped.
        """
        if any(
            request.get("joint") or request.get("recovery_stage", 0) == 4
            for request in requests
        ):
            # A target and its obstructing neighbor form one transaction. Splitting
            # them would discard the coordinated repair and repeat known failures.
            # The nets of a failed joint plan each have their own round in the queue.
            return
        if len(requests) > 1:
            queue[:0] = [[request] for request in requests]
        elif len(requests[0]["nets"]) > 1:
            RoundQueue._split_nets(queue, requests[0], island_counts, result, recovery)
        else:
            RoundQueue._retry_net(queue, requests[0], island_counts, result, recovery)

    @staticmethod
    def _split_nets(
        queue: list,
        request: dict,
        island_counts: dict[str, int],
        result: dict | None,
        recovery: RecoveryPolicy | None,
    ) -> None:
        """Queue each net of a failed request on its own, first.

        A net that failed without copper of the others in its way is retried as
        ``split_failed`` retries a single net.

        Inputs: as for ``split_failed``, with its one request of several nets.
        """
        independent_failures = {
            search["net"]
            for attempt in (result or {}).get("attempts", [])
            for trial in attempt.get("trials", [])
            for order in trial.get("orders", [])
            for search in order.get("searches", [])
            if (
                not search.get("prior_nets")
                and search.get("candidates") == 0
                and search.get("budget_limited") is False
            )
        }
        for net in reversed(request["nets"]):
            portion = {**request, "nets": [net]}
            portion.pop("orders", None)
            if "rip_up" in request:
                portion["rip_up"] = {
                    name: items
                    for name, items in request["rip_up"].items()
                    if name == net["name"]
                }
            if net["name"] in independent_failures:
                RoundQueue.split_failed(
                    queue, [portion], island_counts, result, recovery
                )
            else:
                queue.insert(0, [portion])

    @staticmethod
    def _retry_net(
        queue: list,
        request: dict,
        island_counts: dict[str, int],
        result: dict | None,
        recovery: RecoveryPolicy | None,
    ) -> None:
        """Queue the next try of a failed single net.

        Inputs: as for ``split_failed``, with its one request of one net.
        Outputs:
            None. The next checkpoint offset goes first; past the last, the next
            recovery stage waits behind other targets. An early-rework marker may
            follow.
        """
        recovery = recovery or RecoveryPolicy()
        name = request["nets"][0]["name"]
        count = island_counts.get(name, 0)
        offset = request.get("checkpoint_offset", 0)
        attempts = (result or {}).get("attempts", [])
        if attempts and all(
            item.get("status") == "unsupported_request" for item in attempts
        ):
            return
        available = [
            item["count"]
            for attempt in attempts
            for item in attempt.get("checkpoints", [])
            if item.get("net") == name
        ]
        choices = min(available) if available else count * (count - 1) // 2
        exhausted = any(
            item.get("status") == "checkpoint_exhausted" for item in attempts
        )
        cut_off = any(
            name in trial.get("cut_off", ())
            for attempt in attempts
            for trial in attempt.get("trials", [])
        )
        if not (exhausted or cut_off) and offset + 1 < min(
            choices, recovery.alternatives_per_stage
        ):
            queue.insert(0, [{**request, "checkpoint_offset": offset + 1}])
        else:
            RoundQueue._escalate(queue, request, recovery, cut_off)
        if (
            recovery.early_rework
            and not cut_off
            and request.get("recovery_stage", 0) == 0
            and (recovery.rip_up_candidates or recovery.placement_candidates)
        ):
            RoundQueue._mark_early_rework(queue, request, recovery)

    @staticmethod
    def _escalate(
        queue: list, request: dict, recovery: RecoveryPolicy, cut_off: bool
    ) -> None:
        """Queue the next recovery stage of a net, if it has one."""
        escalated = next_stage(request, recovery)
        # No wider or finer search can join a net proved cut off.
        while cut_off and escalated and escalated["recovery_stage"] < 4:
            escalated = next_stage(escalated, recovery)
        if escalated is not None:
            # Other pending nets get a turn before an expanded search. The
            # new corridor is run alone, so it cannot overlap a parallel job.
            queue.insert(
                RoundQueue.deferred_position(
                    queue, request["nets"][0]["name"], recovery.defer_rounds
                ),
                [escalated],
            )

    @staticmethod
    def _mark_early_rework(
        queue: list, request: dict, recovery: RecoveryPolicy
    ) -> None:
        """Queue a marker for an early repair of the request's net, unless one waits."""
        name = request["nets"][0]["name"]
        marker = deepcopy(request)
        marker.update(recovery_stage=4, checkpoint_offset=0, early_rework=True)
        preference = recovery_preference(request)
        for key in ("orders", "rip_up", "movable", "recovery_preference"):
            marker.pop(key, None)
        if preference is not None:
            marker["recovery_preference"] = preference
        if not any(
            len(group) == 1
            and group[0].get("early_rework")
            and RoundQueue.targets(group) == (name,)
            for group in queue
        ):
            queue.insert(
                RoundQueue.deferred_position(queue, name, recovery.defer_rounds),
                [marker],
            )
