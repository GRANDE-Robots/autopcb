"""mend.py: join the pieces of pours that a round's new tracks cut apart.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from collections.abc import Container
from pathlib import Path
import shutil
import tempfile

from core.kicad_campaign import CampaignPlanner
from core.kicad_sexpr import parse
from pcb.net_routing.checkpoint import CheckpointChooser
from pcb.net_routing.model import Site
from pcb.net_routing.native import Snapshot, load_board
from pcb.net_routing.workflow import plan_nets
from pcb.route_optimizer import Point


class Added:
    """Names the tracks and vias that changes add."""

    def __call__(self, changes: list[dict]) -> dict[str, dict]:
        """The changes that add a track or via, by its UUID."""
        return {
            parse(change["expression"]).children("uuid")[0].atoms()[1].value: change
            for change in changes
            if change.get("op") == "insert"
        }


added = Added()


class Settled:
    """Joins two lists of changes, the second of which may split copper of the first."""

    def __call__(
        self, first: list[dict], second: list[dict], saved: Container[str]
    ) -> list[dict]:
        """Write both lists as changes to the board that the first one starts from.

        Inputs:
            first: changes to a saved board.
            second: changes to the board that results.
            saved: UUIDs of the tracks and vias on the saved board.
        Outputs:
            Both lists, without the copper that the first adds and the second removes.
        """
        gone = {
            change["target"]["uuid"] for change in second if change["op"] == "remove"
        }
        dropped = [change for uuid, change in added(first).items() if uuid in gone]
        return [
            *(change for change in first if change not in dropped),
            *(
                change
                for change in second
                if change["op"] != "remove" or change["target"]["uuid"] in saved
            ),
        ]


settled = Settled()


class PourMender:
    """Routes tracks between the pieces of pours on a copy of the round's board."""

    def __call__(
        self, snapshot: Snapshot, changes: list[dict], request: dict
    ) -> dict | None:
        """Join what is left of the pours of some nets.

        Inputs:
            snapshot: the board the round started from.
            changes: the round's changes to it.
            request: a joint search for the nets over the whole board.
        Outputs:
            The planner's result with its contracts at the pads' places on the first
            board, or None when it finds no way for new tracks.
        """
        with tempfile.TemporaryDirectory(prefix="autopcb-mend-") as directory:
            project = Path(directory)
            shutil.copytree(snapshot.directory, project, dirs_exist_ok=True)
            board = project / snapshot.board_path.name
            board.write_bytes(
                CampaignPlanner(snapshot.directory).plan("pcb", changes).after
            )
            result = plan_nets(request, project, include_changes=True)
            if result["status"] != "geometric_candidate_only":
                return None
            if any(change["op"] not in {"insert", "remove"} for change in changes):
                boards = load_board(snapshot.board_path), load_board(board)
                for contract in result["route_contracts"]:
                    self._bind(contract, *boards)
        return result

    @staticmethod
    def _bind(contract: dict, original, moved) -> None:
        """Move the ends of a contract from the places of moved pads to the old ones."""
        for end in ("start", "end"):
            site = CheckpointChooser.original_anchor(
                original,
                moved,
                contract["net"],
                Site(Point(*contract[end]), contract[f"{end}_layer"]),
            )
            contract[end] = (site.point.x, site.point.y)


mend_pours = PourMender()
