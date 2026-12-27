"""pair_tracks.py: which nets that look like a pair got ordinary tracks from routing.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import re
from collections.abc import Set

from core.kicad_sexpr import Form, parse


class PairTracks:
    """Lists the pairs of nets, by their names, that a routed board draws one by one.

    A pair whose signals need a coupled route should then be declared in the project
    profile, so that a new run draws it side by side. The names cannot tell such a pair
    from other nets that differ in a sign, such as BAT+ and BAT-.
    """

    NAME = re.compile(r"(.*)([+Pp])([0-9_]*)", re.DOTALL)
    MATES = {"+": "-", "P": "NM", "p": "nm"}

    def __call__(
        self, before: bytes, after: bytes, coupled: Set[str] = frozenset()
    ) -> list[list[str]]:
        """Compare the tracks of two boards.

        Inputs:
            before, after: Contents of two board files of KiCad 10. A track that both
                hold has one UUID.
            coupled: Nets that were drawn as pairs, which are left out.
        Outputs:
            The two names of every pair that has tracks on both nets in ``after``, of
            which at least one is new.
        """
        saved, drawn = self._tracks(before), self._tracks(after)
        nets = set(drawn.values()) - coupled
        new = {net for id_, net in drawn.items() if id_ not in saved}
        return [
            [name, mate]
            for name in sorted(nets)
            if (split := self.NAME.fullmatch(name))
            for sign in self.MATES[split[2]]
            if (mate := split[1] + sign + split[3]) in nets and new & {name, mate}
        ]

    @staticmethod
    def _tracks(board: bytes) -> dict[str, str]:
        """The net of every straight track and arc of a board file by UUID."""

        def value(track: Form, name: str) -> str:
            """The last word of a track's entry."""
            return track.children(name)[0].atoms()[-1].value

        root = parse(board.decode("utf-8-sig"))
        return {
            value(track, "uuid"): value(track, "net")
            for kind in ("segment", "arc")
            for track in root.children(kind)
            if track.children("net")
        }


pair_tracks = PairTracks()
