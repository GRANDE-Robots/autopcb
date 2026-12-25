"""schedule.py: try net orders and keep alternate earlier board states.

A beam search retains several partial board plans per order so that a failed
cheap branch can be abandoned without losing earlier choices.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Callable

from pcb.net_routing.model import Budget, BudgetExhausted, Net, NetPlan


@dataclass(frozen=True)
class BoardPlan:
    """The net plans chosen so far for one board.

    Inputs:
        plans: One plan per planned net, in routing order.
    """

    plans: tuple[NetPlan, ...] = ()

    @property
    def cost(self) -> float:
        """Total cost of the planned nets."""
        return sum(p.cost for p in self.plans)

    @property
    def signature(self) -> tuple:
        """Order-independent identity of the planned nets, used to merge duplicate
        boards."""
        return tuple(sorted(p.signature for p in self.plans))

    @property
    def left_open(self) -> int:
        """Number of islands that the plans of the nets do not join."""
        return sum(len(p.left_open) for p in self.plans)

    @property
    def rank(self) -> tuple:
        """Sort key: the fewest islands left open, then the lowest cost."""
        return self.left_open, self.cost, self.signature


class NetOrders:
    """Chooses the net orders to try."""

    def __call__(
        self, nets: tuple[Net, ...], budget: Budget, requested: object = None
    ) -> tuple[tuple[str, ...], ...]:
        """Return the distinct net orders to try.

        Inputs:
            nets: Nets to order. Their names must be nonempty and distinct.
            budget: Search budget; its limits give order_trials and the random seed.
            requested: Explicit orders as lists of net names, or None to generate them.
        Outputs:
            Up to order_trials distinct tuples of net names. Generated orders are the
            given order, its reverse, nets with the most islands first, then seeded
            random shuffles. Raises ValueError for empty or repeated names, a malformed
            explicit order, an order that does not list every net once, or more
            explicit orders than order_trials.
        """
        names = tuple(net.name for net in nets)
        if not names or len(set(names)) != len(names):
            raise ValueError("Net names must be nonempty and distinct")
        if requested is not None:
            if not isinstance(requested, list) or not requested:
                raise ValueError(
                    "orders must be a nonempty array of complete net orders"
                )
            result = []
            for order in requested:
                if not isinstance(order, list) or any(
                    not isinstance(n, str) for n in order
                ):
                    raise ValueError("Each order must list net names")
                if len(order) != len(names) or set(order) != set(names):
                    raise ValueError(
                        "Each order must contain every requested net exactly once"
                    )
                if tuple(order) not in result:
                    result.append(tuple(order))
            if len(result) > budget.limits.order_trials:
                raise ValueError("Explicit orders exceed order_trials")
            return tuple(result)
        choices = [
            names,
            tuple(reversed(names)),
            tuple(
                n.name for n in sorted(nets, key=lambda n: (-len(n.islands), n.name))
            ),
        ]
        rng = random.Random(budget.limits.seed)
        unique: list[tuple[str, ...]] = []
        for index in range(budget.limits.order_trials * 20):
            order = (
                choices[index]
                if index < len(choices)
                else tuple(rng.sample(names, len(names)))
            )
            if order not in unique:
                unique.append(order)
            if len(unique) == budget.limits.order_trials:
                break
        return tuple(unique)


net_orders = NetOrders()


class OrderSearch:
    """Searches net orders with a beam over partial board plans."""

    def __call__(
        self,
        nets: tuple[Net, ...],
        budget: Budget,
        solve: Callable[[Net, tuple[NetPlan, ...]], tuple[NetPlan, ...]],
        requested: object = None,
        *,
        preferred_first: frozenset[str] = frozenset(),
        skip_failed: bool = False,
    ) -> tuple[tuple[BoardPlan, ...], tuple[dict, ...]]:
        """A beam retains earlier choices so a failed cheap branch can be abandoned.

        Inputs:
            nets, budget, requested: As for NetOrders.
            solve: Returns the candidate plans of a net beside the nets planned so far.
            preferred_first: Nets that generated orders start with.
            skip_failed: Go on without a net that has no candidate or that used up its
                share of the time, and return the boards that join at least one net.
        Outputs:
            The best boards, with every net unless skip_failed is set, and a record of
            each order tried.
        """
        by_name = {net.name: net for net in nets}
        complete: dict[tuple, BoardPlan] = {}
        trials = []
        # Alternate orders must not repeat an identical failed empty-board search.
        # The cache belongs to this snapshot, placement, checkpoint and budget only.
        independent: dict[str, tuple[NetPlan, ...]] = {}
        if requested is None:
            ordered_nets = tuple(n for n in nets if n.name in preferred_first) + tuple(
                n for n in nets if n.name not in preferred_first
            )
        else:
            ordered_nets = nets
        orders = []
        for proposed_order in net_orders(ordered_nets, budget, requested):
            # Nets with one surviving island need only an electrical/rework check.
            # Check them first so they do not reserve a full routing time slice.
            order = tuple(
                name for name in proposed_order if len(by_name[name].islands) <= 1
            ) + tuple(name for name in proposed_order if len(by_name[name].islands) > 1)
            if order in orders:
                continue
            orders.append(order)
        for order_index, order in enumerate(orders):
            frontier = [BoardPlan()]
            reached = 0
            trial_costs = []
            searches = []
            with budget.order_slice(reserve_alternative=order_index + 1 < len(orders)):
                try:
                    for position, name in enumerate(order):
                        proposed: dict[tuple, BoardPlan] = {}
                        for board in frontier:
                            budget.check()
                            prior_limits = budget.limit_events
                            cached = not board.plans and name in independent
                            if cached:
                                candidates = independent[name]
                            else:
                                try:
                                    with budget.net_slice(len(order) - position):
                                        candidates = solve(by_name[name], board.plans)
                                except BudgetExhausted:
                                    if not skip_failed:
                                        raise
                                    # The check above ends the order once all the
                                    # time is used up, not only this net's share.
                                    candidates = ()
                                if (
                                    not board.plans
                                    and budget.limit_events == prior_limits
                                ):
                                    independent[name] = candidates
                            searches.append(
                                {
                                    "net": name,
                                    "prior_nets": [p.net for p in board.plans],
                                    "candidates": len(candidates),
                                    "cached": cached,
                                    "budget_limited": budget.limit_events
                                    > prior_limits,
                                }
                            )
                            for candidate in candidates:
                                if candidate.net != name:
                                    raise ValueError(
                                        "Net backend returned the wrong net"
                                    )
                                result = BoardPlan((*board.plans, candidate))
                                proposed[result.signature] = result
                                if len(result.plans) == len(nets):
                                    complete[result.signature] = result
                                    trial_costs.append(result.cost)
                        if not proposed and skip_failed:
                            continue
                        budget.pruned += max(
                            0, len(proposed) - budget.limits.board_beam
                        )
                        frontier = sorted(proposed.values(), key=lambda b: b.rank)[
                            : budget.limits.board_beam
                        ]
                        if not frontier:
                            break
                        reached += 1
                except BudgetExhausted:
                    pass
            if skip_failed:
                complete.update(
                    (board.signature, board)
                    for board in frontier
                    if any(len(by_name[plan.net].islands) > 1 for plan in board.plans)
                )
            trials.append(
                {
                    "order": list(order),
                    "nets_reached": reached,
                    "complete_candidates": sum(
                        len(b.plans) == len(nets) for b in frontier
                    ),
                    "best_complete_cost": min(trial_costs) if trial_costs else None,
                    "searches": searches,
                }
            )
            if budget.limits_hit.intersection({"seconds", "path_calls"}):
                break
            # Bound retained complete boards across order trials as well.
            complete = dict(
                sorted(complete.items(), key=lambda item: item[1].rank)[
                    : budget.limits.board_beam
                ]
            )
        return tuple(
            sorted(complete.values(), key=lambda b: b.rank)[: budget.limits.board_beam]
        ), tuple(trials)


search_orders = OrderSearch()
