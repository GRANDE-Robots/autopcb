"""coupled_pairs.py: find the pairs of nets that need two tracks side by side.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from collections.abc import Iterator

from core.pcb_io import net_classes
from pcb.net_routing.class_dimensions import ClassDimensions
from pcb.net_routing.protection import WorkingScope, working_connectivity_classes
from pcb.pair_tracks import PairTracks
from pcb.route_native import native_zones


class CoupledPairs:
    """Lists the open pairs of a board with their dimensions, and why one is left alone.

    A pair is declared in the project's profile, or KiCad knows it by its names and the
    policy's working scope leaves out both nets.
    """

    DRAWN = "it already has tracks or a pour; finish it in KiCad or remove them"
    SUPPLY = (
        "its net class asks for wide tracks, as for a supply; "
        "declare it in autopcb.project.json, with high_speed_reviewed set to true, if "
        "it is a pair"
    )

    def __call__(
        self,
        board,
        declared: tuple[tuple[str, str], ...],
        opened: set[str],
        left_out: set[str],
    ) -> list[dict]:
        """List the pairs.

        Inputs:
            board: loaded board beside its project file and policy.
            declared: pairs of net names that the profile declares.
            opened: nets with an open connection.
            left_out: nets that the run may not route, and those of unplaced parts.
        Outputs:
            A record for each pair with an open net, as the state of a run keeps it:
            its ``nets``, the positive one first when KiCad knows them; the ``width_nm``
            of its tracks and the ``gap_nm`` that is drawn between them; the clearance
            ``between_nm`` its nets and the ``clearance_nm`` to other nets; the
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
            supply, dimensions = self._dimensions(board, pair)
            reason = None
            if not drawn.isdisjoint(pair):
                reason = self.DRAWN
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
    def _dimensions(board, pair: tuple[str, str]) -> tuple[bool, dict]:
        """The dimensions that the net classes of a pair give it, in nm.

        Outputs:
            Whether a class asks for tracks more than twice as wide as those of a pair,
            and the dimensions as a record has them, raised to the board's minima.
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
        mate = board.DpCoupledNet(board.FindNet(pair[0]))
        if mate is None or mate.GetNetname() != pair[1]:
            gap = max(gap, clearance)
        between = min(gap, clearance)
        size, drill = map(max, zip(*(ClassDimensions.via(limits, c) for c in classes)))
        # A class without a gap between vias gives -1.
        via_gap = max(clearance, *(c.GetDiffPairViaGap() for c in classes))
        return supply, {
            "width_nm": max(limits.m_TrackMinWidth, width if width > 0 else track),
            "gap_nm": gap,
            "between_nm": between,
            "clearance_nm": clearance,
            "vias_nm": {
                "size": size,
                "drill": drill,
                "clearance": max(
                    clearance, limits.m_HoleClearance - (size - drill) // 2
                ),
                "pitch": max(size + via_gap, drill + limits.m_HoleToHoleMin),
                "to_mate": max(
                    (size + 1) // 2 + between, (drill + 1) // 2 + limits.m_HoleClearance
                ),
            },
        }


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


coupled_pairs, drawn_pairs = CoupledPairs(), DrawnPairs()
