"""proofs.py: prove that an edit changed only what it was meant to change.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from core.kicad_sexpr import parse


class ConnectivityRegression(RuntimeError):
    """A width increase disconnected copper after a fresh zone fill."""


class EditProofs:
    """Proofs that an edit changed only what it was meant to change."""

    @staticmethod
    def routing_style(before, after) -> None:
        """Use the shared semantic identities; existing defects still block completion.

        Inputs:
            before, after: Routing-style audits of the boards.
        Outputs:
            None. Raises ConnectivityRegression when the edit introduces a routing-style
            defect.
        """
        from pcb.net_routing.controller import new_style_issues

        issues = new_style_issues(before, after)
        if issues:
            raise ConnectivityRegression(
                "Detour introduced a routing-style defect: " + ", ".join(issues)
            )

    @staticmethod
    def tap_lines(block: str) -> set[str]:
        """The proven branch tap rules of a rule block.

        Inputs:
            block: Compiled rule text.
        Outputs:
            The stripped rule lines that name a tap.
        """
        return {
            line.strip()
            for line in block.splitlines()
            if line.lstrip().startswith("(rule ") and " tap " in line
        }

    @staticmethod
    def tap_proofs(before: str, after: str) -> None:
        """Added same-net contacts must not invalidate a published branch allowance.

        Inputs:
            before, after: Compiled rule text before and after the edit.
        Outputs:
            None. Raises ConnectivityRegression when a tap rule disappeared.
        """

        proofs = EditProofs.tap_lines
        if proofs(before) - proofs(after):
            raise ConnectivityRegression(
                "Width change invalidated an existing branch current proof"
            )

    @staticmethod
    def covered_edit(before: bytes, after: bytes, removed: set[str]) -> None:
        """Covered deletion must leave all retained copper and native fills exact.

        Inputs:
            before, after: Board bytes before and after the edit.
            removed: Uuids of the removed segments.
        Outputs:
            None. Raises ConnectivityRegression when retained copper or the filled zones
            changed.
        """
        from pcb.route_validation import _zone_refill_changes

        if EditProofs.copper_forms(after) != {
            uid: value
            for uid, value in EditProofs.copper_forms(before).items()
            if uid not in removed
        }:
            raise ConnectivityRegression("Covered cleanup changed retained copper")
        if _zone_refill_changes(before, after):
            raise ConnectivityRegression("Covered cleanup changed filled copper")

    @staticmethod
    def copper_forms(data: bytes) -> dict:
        """Canonical form of every track, via and arc of a board.

        Inputs:
            data: Board bytes.
        Outputs:
            Mapping from uuid to the canonical form.
        """
        from pcb.route_validation import _canonical

        root = parse(data.decode("utf-8-sig"))
        return {
            form.children("uuid")[0].atoms()[1].value: _canonical(form)
            for kind in ("segment", "via", "arc")
            for form in root.children(kind)
        }
