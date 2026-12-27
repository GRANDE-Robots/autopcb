"""board_picture.py: draw one board as a picture for the phone page.

Positions and sizes are in mm, from the inspect and compare jobs. The desktop's
board view takes its colors from here, so that both draw a board alike.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from xml.sax.saxutils import escape


class BoardColors:
    """The colors of a drawn board, as hexadecimal RGB."""

    HOLE = "#131c21"
    SURFACE = "#15372f"
    EDGE = "#7c9a8c"
    SILK = "#d9e9d7"
    PAD = "#e9c674"
    LABEL = "#ecf1e9"
    OPEN = "#ff7ae6"

    @staticmethod
    def copper(layer: str) -> str:
        """The color of the tracks on a layer; the inner layers share one."""
        return {"F.Cu": "#f08a68", "B.Cu": "#67c5df"}.get(layer, "#b7a1d8")


class BoardPicture:
    """Turns a board's geometry into an SVG image, from the back copper to the labels."""

    MARGIN_MM = 3
    LABEL_MM = 1.44

    @staticmethod
    def area(rings: list, color: str) -> str:
        """A filled area.

        Inputs:
            rings: Lists of [x, y] points in mm; a ring inside another one is a hole.
            color: Fill color.
        """
        path = "".join(
            "M" + "L".join(f"{x:.3f},{y:.3f}" for x, y in ring) + "Z"
            for ring in rings
            if ring
        )
        return f'<path d="{path}" fill="{color}" fill-rule="evenodd"/>'

    @staticmethod
    def line(start, end, width: float, color: str) -> str:
        """A round-capped line, which is a dot when its ends coincide; all in mm."""
        (x0, y0), (x1, y1) = start, end
        return (
            f'<path d="M{x0:.3f},{y0:.3f}L{x1:.3f},{y1:.3f}" stroke="{color}"'
            f' stroke-width="{width:.3f}" stroke-linecap="round"/>'
        )

    def track(self, track: dict) -> str:
        """A track, arc or via without its drill hole."""
        color = BoardColors.PAD if track["via"] else BoardColors.copper(track["layer"])
        if "contours" in track:
            return self.area(track["contours"], color)
        width = track.get("width_mm", 0.2)
        return self.line(track["start"], track["end"], width, color)

    def pad(self, pad: dict) -> str:
        """A pad without its drill hole; a rectangle when its contours are not known."""
        rings = pad.get("contours")
        if rings is None:
            (x, y), (w, h) = pad["at"], pad["size"]
            left, right, top, bottom = x - w / 2, x + w / 2, y - h / 2, y + h / 2
            rings = [[(left, top), (right, top), (right, bottom), (left, bottom)]]
        return self.area(rings, BoardColors.PAD)

    def label(self, part: dict) -> str:
        """The reference of a part, centered on its place in the silkscreen."""
        x, y = part.get("label_at", part["at"])
        return (
            f'<text x="{x:.3f}" y="{y:.3f}" fill="{BoardColors.LABEL}"'
            f' font-size="{self.LABEL_MM}" font-family="sans-serif"'
            ' text-anchor="middle" dominant-baseline="central">'
            f"{escape(part['ref'])}</text>"
        )

    def missing(self, connection: dict) -> str:
        """An open connection, two pixels wide at every zoom."""
        line = self.line(
            connection["start"], connection["end"], 2, BoardColors.OPEN
        ).removesuffix("/>")
        return f'{line} vector-effect="non-scaling-stroke"/>'

    def drills(self, board: dict) -> list[str]:
        """The drill holes of the vias and pads."""
        vias = [
            self.line(item["start"], item["start"], item["drill_mm"], BoardColors.HOLE)
            for item in board["tracks"]
            if item.get("drill_mm", 0) > 0
        ]
        pads = [
            self.line(hole["start"], hole["end"], hole["width_mm"], BoardColors.HOLE)
            for part in board["footprints"]
            for pad in part["pads"]
            if (hole := pad.get("hole"))
        ]
        return vias + pads

    def __call__(self, board: dict) -> str:
        """Draw a board.

        Inputs:
            board: Geometry from the inspect job, in mm, or a board of the compare job
                with its open connections.
        Outputs:
            The SVG document. It shows the board's bounds and a margin around them.
        """
        (x0, y0), (x1, y1) = board["bounds"]
        corners = [[(x0, y0), (x1, y0), (x1, y1), (x0, y1)]]
        surface = self.area(board.get("outline", corners), BoardColors.SURFACE)
        heights = {"B.Cu": 0, "F.Cu": 2}
        tracks = sorted(
            board["tracks"],
            key=lambda item: 3 if item["via"] else heights.get(item["layer"], 1),
        )
        shapes = [
            surface.replace("/>", f' stroke="{BoardColors.EDGE}" stroke-width="0.1"/>'),
            *(self.track(item) for item in tracks),
            *(
                self.area(rings, BoardColors.SILK)
                for part in board["footprints"]
                for rings in part.get("front_silk", ())
            ),
            *(self.pad(pad) for part in board["footprints"] for pad in part["pads"]),
            *self.drills(board),
            *(self.label(part) for part in board["footprints"]),
            *(self.missing(connection) for connection in board.get("open", ())),
        ]
        margin = self.MARGIN_MM
        width, height = x1 - x0 + 2 * margin, y1 - y0 + 2 * margin
        view = f"{x0 - margin:.3f} {y0 - margin:.3f} {width:.3f} {height:.3f}"
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{view}"'
            f' width="{width * 10:.0f}" height="{height * 10:.0f}">'
            + "".join(shapes)
            + "</svg>"
        )
