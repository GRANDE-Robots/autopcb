"""edit.py: edit the width fields of ordinary segments in a board source.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from core.kicad_campaign import CampaignPlanner
from core.kicad_sexpr import parse


class WidthEdit:
    """Edits the width fields of ordinary segments in a board source."""

    @staticmethod
    def candidate(project: Path, widths: dict[str, int]) -> bytes:
        """Edit only width fields on ordinary existing segments; never narrow copper.

        Inputs:
            project: Folder of the KiCad project.
            widths: Mapping from segment uuid to its new width, in nm.
        Outputs:
            The board bytes; unchanged when no width differs. Raises ValueError for a
            width that is not an integer from 150000 to 20000000, a uuid that is not a
            segment, a narrower width or a locked segment.
        """
        planner = CampaignPlanner(project)
        source = planner.document_path("pcb").read_bytes()
        root = parse(source.decode("utf-8"))
        tracks = {
            form.children("uuid")[0].atoms()[1].value: form
            for form in root.children("segment")
        }
        changes = []
        for uid, width in sorted(widths.items()):
            if (
                isinstance(width, bool)
                or not isinstance(width, int)
                or not 150000 <= width <= 20000000
            ):
                raise ValueError("Invalid width target")
            if uid not in tracks:
                raise ValueError(
                    "Width repair requires an ordinary segment, not an arc or via"
                )
            item = tracks[uid]
            old = Decimal(item.children("width")[0].atoms()[1].value) * 1000000
            if width < old:
                raise ValueError("Width repair cannot narrow existing copper")
            if width == old:
                continue
            if item.children("locked"):
                raise ValueError("Width repair cannot modify locked copper")
            changes.append(
                {
                    "op": "replace",
                    "target": {"kind": "segment", "uuid": uid},
                    "path": ["width"],
                    "expression": f"(width {width / 1e6:g})",
                }
            )
        return planner.plan("pcb", changes).after if changes else source
