"""steps.py: tell the process that waits for a native worker what the worker does now.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from collections.abc import Callable
from time import monotonic


class StepNews:
    """Tells the listener of a worker which step it is at.

    A step that goes on is told again only now and then, a new one at once.
    """

    PAUSE_S = 1.0
    TEXTS = {
        "plan": "Planning the nets together, pass {turn}: net {done} of {total}",
        "draw": "Drawing tracks: net {done} of {total}",
        "search": "Running {total} searches at the same time",
        "again": "Trying open connections again: net {done} of {total}",
        "check": "Checking the new tracks with KiCad",
        "pair": "Routing {nets} side by side",
        "pads": "Joining the open pads of {nets}",
    }

    def __init__(self):
        """Start without a listener: outside a worker nobody waits for the news."""
        self.listener: Callable[[dict], None] | None = None
        self._step, self._time = "", 0.0

    @classmethod
    def record(cls, step: str, **values: int | str) -> dict:
        """The progress record of a step.

        Inputs:
            step: key of ``TEXTS``.
            values: what its text needs.
        """
        message = cls.TEXTS[step].format(**values)
        return {"event": "step", "step": step, "message": message, **values}

    def __call__(self, step: str, **values: int | str) -> None:
        """Tell a step, with the inputs of ``record``."""
        now = monotonic()
        goes_on = step == self._step and now - self._time < self.PAUSE_S
        if self.listener is None or goes_on:
            return
        self._step, self._time = step, now
        self.listener(self.record(step, **values))


tell_step = StepNews()
