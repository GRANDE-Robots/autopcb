"""coupled_pairs.py: find the pairs of nets that need two tracks side by side.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from collections.abc import Iterator

from core.pcb_io import net_classes
from pcb.net_routing.class_dimensions import ClassDimensions
from pcb.net_routing.protection import WorkingScope, working_connectivity_classes
from pcb.net_routing.rules import RoutingRules
from pcb.pair_tracks import PairTracks
from pcb.route_native import native_zones


class CoupledPairs:
    """Lists the open pairs of a board with their dimensions, and why one is left alone.

    A pair is declared in the project's profile, or KiCad knows it by its names and the
    policy's working scope leaves out both nets.
    """

    DRAWN = "it already has tracks or a pour; finish it in KiCad or remove them"
    SIDES = (
        "the custom rules give it another width or gap on the back than on the front, "
        "which AutoPCB does not draw; route it by hand in KiCad"
    )
    SUPPLY = (
        "its net class asks for wide tracks, as for a supply; "
        "declare it in autopcb.project.json, with high_speed_reviewed set to true, if "
        "it is a pair"
    )

    def __call__(
        self,
        board,
        rules: RoutingRules,
        declared: tuple[tuple[str, str], ...],
        opened: set[str],
        left_out: set[str],
    ) -> list[dict]:
        """List the pairs.

        Inputs:
            board: loaded board beside its project file and policy.
            rules: its net classes and custom rules.
            declared: pairs of net names that the profile declares.
            opened: nets with an open connection.
            left_out: nets that the run may not route, and those of unplaced parts.
        Outputs:
            A record for each pair with an open net, as the state of a run keeps it:
            its ``nets``, the positive one first when KiCad knows them; the ``width_nm``
            of its tracks and the ``gap_nm`` that is drawn between them; the clearance
            ``between_nm`` its tracks, the ``mate_nm`` between its nets without a custom
            rule and the ``clearance_nm`` to other nets, also without one; the
            dimensions ``vias_nm`` of ``PairVias``; the ``reason`` why it is left alone,
            or None; whether it is ``pending``; the time limit ``retry_above_s`` in s
            above which a resumed run tries it again, or None when that is of no use;
            the ``legs`` that were drawn; and the reason for each part ``unreached`` by
            them.
        """
        drawn = {item.GetNetname() for item in board.GetTracks()}
        drawn |= {z.GetNetname() for z in native_zones(board) if not z.GetIsRuleArea()}
        known = {net for pair in declared for net in pair}
        records = []
        for pair in (*declared, *filter(known.isdisjoint, self._outside_scope(board))):
            if opened.isdisjoint(pair) or not left_out.isdisjoint(pair):
                continue
            supply, sides, dimensions = self._dimensions(board, rules, pair)
            reason = None
            if not drawn.isdisjoint(pair):
                reason = self.DRAWN
            elif len(sides) > 1:
                reason = self.SIDES
            elif supply and known.isdisjoint(pair):
                reason = self.SUPPLY
            records.append(
                {
                    "nets": list(pair),
                    **dimensions,
                    "reason": reason,
                    "pending": reason is None,
                    "retry_above_s": None,
                    "legs": [],
                    "unreached": {},
                }
            )
        return records

    @staticmethod
    def _outside_scope(board) -> Iterator[tuple[str, str]]:
        """The pairs that KiCad knows by their names and that the scope leaves out."""
        classes = working_connectivity_classes(board)
        if classes is None:
            return
        outside = WorkingScope.exclusions(board, classes)
        for name in sorted(outside):
            mate = board.DpCoupledNet(board.FindNet(name))
            if (
                mate
                and mate.GetNetname() in outside
                and PairTracks.NAME.fullmatch(name)
            ):
                yield name, mate.GetNetname()

    @staticmethod
    def _dimensions(
        board, rules: RoutingRules, pair: tuple[str, str]
    ) -> tuple[bool, set, dict]:
        """The dimensions that the net classes and custom rules of a pair give it, in nm.

        Outputs:
            Whether a class asks for tracks more than twice as wide as those of a pair;
            the width and gap for each side of the board where they differ; and the
            dimensions as a record has them.
        """
        limits, default = board.GetDesignSettings(), net_classes(board)["Default"]
        classes = [board.FindNet(name).GetNetClassSlow() for name in pair]
        clearance = max(limits.m_MinClearance, *(c.GetClearance() for c in classes))
        # A class without a value has that of Default, and -1 when that has none either.
        sizes = [(c.GetDiffPairWidth(), c.GetDiffPairGap()) for c in classes]
        width, gap = map(max, zip(*sizes))
        gap = max(limits.m_MinClearance, gap if gap > 0 else clearance)
        track = max(c.GetTrackWidth() for c in classes)
        # A class without a track width has that of Default, which says nothing here.
        chosen = track if track != default.GetTrackWidth() else 0
        supply = 0 < 2 * width < chosen
        if {*sizes} == {(default.GetDiffPairWidth(), default.GetDiffPairGap())}:
            width = max(width, chosen)
        # KiCad allows a gap below the clearance only between nets that it pairs itself.
        mate = min(gap, clearance) if rules.mates.get(pair[0]) == pair[1] else clearance
        sides = [
            rules.pair_size(pair, side, width if width > 0 else track, gap, mate)
            for side in ("F.Cu", "B.Cu")
        ]
        width, gap, between = map(max, zip(*sides))
        size, drill = map(max, zip(*(ClassDimensions.via(limits, c) for c in classes)))
        # A class without a gap between vias gives -1.
        via_gap = max(
            clearance,
            rules.pair_clearance(pair, ("Via", "Via"), mate),
            *(c.GetDiffPairViaGap() for c in classes),
        )
        return (
            supply,
            {side[:2] for side in sides},
            {
                "width_nm": width,
                "gap_nm": gap,
                "between_nm": between,
                "mate_nm": mate,
                "clearance_nm": clearance,
                "vias_nm": {
                    "size": size,
                    "drill": drill,
                    "clearance": max(
                        clearance, limits.m_HoleClearance - (size - drill) // 2
                    ),
                    "pitch": max(size + via_gap, drill + limits.m_HoleToHoleMin),
                    "to_mate": max(
                        (size + 1) // 2
                        + rules.pair_clearance(pair, ("Via", "Track"), mate),
                        (drill + 1) // 2 + limits.m_HoleClearance,
                    ),
                },
            },
        )


class DrawnPairs:
    """Names the nets of the pairs that a run drew side by side."""

    def __call__(self, state: dict) -> frozenset[str]:
        """Collect the nets of the pairs with legs.

        Inputs:
            state: state of a run; one from before pairs were listed has none.
        """
        return frozenset(
            net
            for pair in state.get("coupled_pairs", ())
            if pair["legs"]
            for net in pair["nets"]
        )


class RemeasuredPair:
    """Gives a pair that a run already worked on the dimensions of today's rules."""

    def __call__(self, tried: dict, listed: dict) -> dict:
        """Join two records of a pair.

        Inputs:
            tried: the record in the state of the run.
            listed: the record that ``CoupledPairs`` makes of the board now, or an empty
                one when the pair has no open net.
        """
        now = {name: value for name, value in listed.items() if name.endswith("_nm")}
        return {**tried, **now}


coupled_pairs, drawn_pairs = CoupledPairs(), DrawnPairs()
remeasured_pair = RemeasuredPair()
