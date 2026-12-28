"""rules_check.py: refuse a board whose custom rules KiCad cannot read.

One mistake in a rules file makes KiCad drop every rule in it, and ``kicad-cli`` then checks
the board without them and says nothing. A result that passes such a check could break any
of the designer's rules.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import re
import shutil
import tempfile
from pathlib import Path

from core.kicad_sexpr import quote


class RulesCheck:
    """Adds a rule of its own to a rules file and sees whether KiCad applies it."""

    CLEARANCE_NM = 7_654_321

    def __call__(self, board, path: Path) -> None:
        """Check a rules file.

        Inputs:
            board: loaded board that the file belongs to, for the names of its layers. It
                can still be used afterwards.
            path: .kicad_dru file; one that is missing or only has comments passes. The
                .kicad_pro file beside it holds the text variables that it can use.
        Outputs:
            Raises ValueError when KiCad cannot read the file.
        """
        import pcbnew

        source = path.read_bytes() if path.is_file() else b""
        rules = re.sub(rb"(?m)^[ \t]*#.*$", b"", source)
        if not rules.strip():
            return
        try:
            rules.decode()
        except UnicodeDecodeError as error:
            line = source.count(b"\n", 0, error.start) + 1
            raise ValueError(
                f"{path.name} is not saved as UTF-8, so KiCad can skip a rule in it (line "
                f"{line}). Save the file as UTF-8 in a text editor."
            ) from error
        with tempfile.TemporaryDirectory(prefix="autopcb-rules-") as folder:
            target = Path(folder) / "probe.kicad_pcb"
            target.write_text(self._empty_board(board), encoding="utf-8")
            project = path.with_suffix(".kicad_pro")
            if project.is_file():
                shutil.copyfile(project, target.with_suffix(".kicad_pro"))
            # Byte for byte, because the encoding can be what KiCad cannot read.
            target.with_suffix(".kicad_dru").write_bytes(
                source + b'\n(rule "AutoPCB reads this file"\n'
                b"  (constraint clearance (min %fmm)))\n" % (self.CLEARANCE_NM / 1e6)
            )
            read = pcbnew.LoadBoard(str(target))
            track = pcbnew.PCB_TRACK(read)
            read.Add(track)
            if track.GetOwnClearance(pcbnew.F_Cu) != self.CLEARANCE_NM:
                raise ValueError(
                    f"KiCad cannot read {path.name} and would check the board without any "
                    "of its rules. In KiCad's PCB editor, open File > Board Setup > "
                    "Custom Rules, choose Check Rule Syntax and correct what it names."
                )

    @staticmethod
    def _empty_board(board) -> str:
        """The text of a board with nothing but the layers of another one.

        ``pcbnew.BOARD()`` would close the project of the board that is in use.
        """
        import pcbnew

        layers = "".join(
            f"({layer} {quote(pcbnew.LSET.Name(layer))} "
            f"{'signal' if pcbnew.IsCopperLayer(layer) else 'user'} "
            f"{quote(str(board.GetLayerName(layer)))})"
            # KiCad reads the copper layers first.
            for layer in sorted(
                board.GetEnabledLayers().Seq(),
                key=lambda layer: not pcbnew.IsCopperLayer(layer),
            )
        )
        return (
            f"(kicad_pcb (version {pcbnew.SEXPR_BOARD_FILE_VERSION}) "
            f'(generator "autopcb") (layers {layers}))'
        )


check_rules = RulesCheck()
