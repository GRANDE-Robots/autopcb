#!/usr/bin/env python3
"""turntable.py: photograph a board in 3D with KiCad, alone or while it turns.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from autopcb.native import Native


class Turntable:
    """Renders one board with ``kicad-cli pcb render`` on a transparent background."""

    TILT = 40

    def __init__(self, native: Native, board: Path, width: int, height: int):
        """Prepare the pictures of a board.

        Inputs:
            native: KiCad toolchain.
            board: ``.kicad_pcb`` file.
            width: Width of the pictures in pixels.
            height: Height of the pictures in pixels.
        """
        self.native, self.board = native, board
        self.size = ("--width", str(width), "--height", str(height))

    def picture(self, target: Path, tilt: float, turn: float, zoom: float) -> None:
        """Render one picture, unless the file exists.

        Inputs:
            target: PNG file to write.
            tilt: Angle in degrees between the line of sight and the board's normal.
            turn: Angle in degrees by which the board is turned.
            zoom: Zoom of the camera.
        """
        if target.exists():
            return
        self.native.call(
            *("pcb", "render", "--side", "top", "--perspective", "--quality", "high"),
            *("--background", "transparent", "--rotate", f"-{tilt:g},0,{turn:g}"),
            *("--zoom", f"{zoom:g}", *self.size, "--output", target, self.board),
            output=target,
        )

    def turn(self, folder: Path, count: int, zoom: float) -> None:
        """Render a whole turn.

        Inputs:
            folder: Folder for ``000.png`` and the pictures after it.
            count: Number of pictures.
            zoom: Zoom of the camera.
        """
        folder.mkdir(parents=True, exist_ok=True)
        with ThreadPoolExecutor(2) as pool:
            list(
                pool.map(
                    lambda index: self.picture(
                        folder / f"{index:03d}.png",
                        self.TILT,
                        360 * index / count,
                        zoom,
                    ),
                    range(count),
                )
            )


class TurntableCommand:
    """The command line of the turntable."""

    def __call__(self, argv: list[str] | None = None) -> int:
        """Render a board while it turns."""
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("board", type=Path, help="KiCad board file")
        parser.add_argument(
            "output",
            type=Path,
            help="folder for the pictures; those that it has already are kept",
        )
        parser.add_argument("--count", type=int, default=90, help="pictures of a turn")
        parser.add_argument("--zoom", type=float, default=0.8)
        parser.add_argument("--size", type=int, nargs=2, default=(1240, 1000))
        args = parser.parse_args(argv)
        table = Turntable(Native.discover(), args.board.resolve(), *args.size)
        table.turn(args.output.resolve(), args.count, args.zoom)
        return 0


if __name__ == "__main__":
    raise SystemExit(TurntableCommand()())
