"""run_outcome.py: what a routing run reached and what its user can do next.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RunOutcome:
    """Tells in plain sentences how a routing run of the desktop ended.

    Inputs:
        saved_opens: Open connections of the saved board.
        preview_opens: Open connections of the best preview.
        more_to_try: Whether the search can go on from that preview, or None when
            another run came after it.
        parts_fixed: Whether the run kept every part in its place.
    """

    saved_opens: int
    preview_opens: int
    more_to_try: bool | None
    parts_fixed: bool

    SAVE = "Apply preview saves what is done; you can draw the rest in KiCad."

    def __call__(self) -> str:
        """The outcome and the next steps, for the status line."""
        if not self.saved_opens:
            return "The saved board has no open connections. Verify checks it."
        if not self.preview_opens:
            routed = f"All {self.saved_opens} open connections are"
            if self.saved_opens == 1:
                routed = "The open connection is"
            return f"{routed} routed. Apply preview saves the board to KiCad."
        better = self.preview_opens < self.saved_opens
        if better:
            remain = "remains" if self.preview_opens == 1 else "remain"
            opens = (
                f"{self.preview_opens} of {self.saved_opens} open connections {remain}, "
                f"drawn in pink. {self.SAVE}"
            )
        else:
            opens = "This run closed no connection, and the saved board is unchanged."
        return " ".join(filter(None, (opens, self._search(better))))

    def _search(self, better: bool) -> str:
        """What another search can do.

        Inputs:
            better: Whether the preview has fewer open connections than the saved board.
        """
        if self.more_to_try is None:
            return ""
        if self.more_to_try:
            return "Resume preview searches on."
        room = "" if better else "Give the parts more room in KiCad. "
        if self.parts_fixed:
            return (
                "The search found nothing more to try with the parts where they are. "
                f'{room}Or tick "Let routing move parts" and press Preview routing.'
            )
        return f"The search found nothing more to try. {room}".strip()
