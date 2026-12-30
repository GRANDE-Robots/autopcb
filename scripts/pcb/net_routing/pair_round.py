"""pair_round.py: draw each coupled pair in a round of its own.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from pcb.net_routing.attempt_summary import summarize_attempts
from pcb.net_routing.controller import conflict_policy
from pcb.net_routing.isolation import run_native
from pcb.net_routing.native_preview import NativePreview
from pcb.net_routing.search_round import SearchRound
from pcb.net_routing.steps import StepNews


class PairRound(SearchRound):
    """A round that joins the parts of one coupled pair with two tracks side by side, or
    the pads that these tracks leave open.

    The pairs come before all other rounds, while their tracks still have room. They do
    not count toward the round limit, which would leave the other nets of a board with
    many pairs without a round.
    """

    LOOKS_AHEAD = False
    COUNTS = False

    @staticmethod
    def due(state: dict) -> dict | None:
        """The record of the next pair that waits for a round, or None.

        The tracks of every pair come before the pads that they leave open.

        Inputs:
            state: State of a run; one from before pairs were listed has none.
        """
        pending = [pair for pair in state.get("coupled_pairs", ()) if pair["pending"]]
        return min(pending, key=lambda pair: bool(pair["legs"]), default=None)

    def select(self) -> bool:
        """Take the next pair. No request in the queue is for its nets."""
        self.pair = self.due(self.run.state)
        self.names = self.pair["nets"]
        self.requests = []
        self.parallel_repair = self.parallel_ordinary = self.combined_ordinary = False
        return True

    def recover(self) -> None:
        """Do nothing: this round has no queued request to compile."""

    def announce(self) -> None:
        """Report the pair. Its round has no number."""
        run = self.run
        if run.progress:
            run.progress(
                {
                    "event": "search",
                    "run_id": run.run_id,
                    "nets": self.names,
                    "preview_opens": run.state["best_preview_opens"],
                    "saved_opens": run.state["saved_board_opens"],
                }
            )
            step = "pads" if self.pair["legs"] else "pair"
            run.progress(StepNews.record(step, nets=" / ".join(self.names)))

    def preview(self) -> None:
        """Draw the pair and check it. An error ends the turn of this pair only."""
        run = self.run
        try:
            self.result = run_native(
                NativePreview.preview_pair,
                run.snapshot.directory,
                run.policy,
                run.state["reference"],
                self.pair,
                workers=run.workers,
                critical_nets=run.critical_nets(),
                limits=run.search_limits,
                seconds=run.seconds_per_batch,
                progress=run.progress,
            )
        except MemoryError:
            raise
        except (RuntimeError, ValueError) as error:
            self.result = NativePreview.no_pair(
                "pair_failed",
                "its search stopped with an error, so a resumed run tries it again: "
                f"{error}",
                [],
            )

    def retry_failed(self) -> None:
        """Keep the reason why there are no legs. This run does not try the pair again.

        A resumed run does after an error, and with more time when the time was up.
        """
        attempts = summarize_attempts(self.result)
        self.pair["pending"] = False
        if any("seconds" in one.get("limits_hit", ()) for one in attempts):
            self.pair["retry_above_s"] = self.run.search_seconds
        elif attempts[-1]["status"] == "pair_failed":
            self.pair["retry_above_s"] = 0
        if not self.pair["legs"]:
            if self.result["status"] == "rejected":
                reason = f"KiCad's checks refuse its tracks: {self._refusal()}"
            elif self.result["status"] == "validated_preview":
                reason = f"its tracks were not kept: {self.reason}"
            else:
                reason = attempts[-1]["reason"]
            self.pair["reason"] = reason
        self._explain()
        blocked, texts = self.run.state["blocked_nets"], self.run.policy["open_pairs"]
        blocked.update((name, texts[name]) for name in self.names if name in blocked)

    def _refusal(self) -> str:
        """What KiCad's checks found, with one finding of each kind."""
        if "reason" in self.result:
            return self.result["reason"]
        validation, found = self.result["validation"], {}
        for item in validation.get("new_violations", ()):
            found.setdefault(item["type"], item["description"])
        for item in validation.get("broken_existing_connections", ()):
            found[item["net"]] = f"the net {item['net']} would come apart"
        return "; ".join(found.values()) or summarize_attempts(self.result)[-1][
            "reason"
        ].removeprefix("Native validation: ")

    def requeue_accepted(self) -> None:
        """Keep the legs and plan the other nets around them."""
        state = self.run.state
        for key in ("legs", "unreached"):
            self.pair[key] = self.result.get(key, self.pair[key])
        self._explain()
        super().requeue_accepted()
        self.pair["pending"] = any(name in state["blocked_nets"] for name in self.names)

    def _explain(self) -> None:
        """Renew what the work plan says about the nets of the pairs."""
        run = self.run
        run.policy = conflict_policy(run.policy, {}, run.state["coupled_pairs"])
