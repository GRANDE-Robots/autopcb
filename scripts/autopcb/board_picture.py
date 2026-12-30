"""board_picture.py: draw one board as a picture for the phone page.

Positions and sizes are in mm, from the inspect and compare jobs. The desktop's
board view takes its colors and its frame from here, so that both draw a board alike.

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


class BoardFrame:
    """Finds the part of the plane that a drawing of a board has to show."""

    @staticmethod
    def surface(board: dict) -> list:
        """The rings of the board's surface in mm.

        Outputs:
            The outline, or the box around the edge when the edge is not closed. Empty
            for a board without an edge.
        """
        (x0, y0), (x1, y1) = board["bounds"]
        if not (x1 > x0 and y1 > y0):
            return []
        return board.get("outline") or [[(x0, y0), (x1, y0), (x1, y1), (x0, y1)]]

    @staticmethod
    def size(board: dict) -> str:
        """The width and height in mm, or an empty text for an edge that is not closed.

        The bounds of the board would add the width of the line that draws its edge.
        """
        points = [point for ring in board["outline"] for point in ring]
        if not points:
            return ""
        width, height = (max(axis) - min(axis) for axis in zip(*points))
        return f"{round(width, 2):g} × {round(height, 2):g} mm"

    def __call__(self, board: dict) -> tuple[float, float, float, float] | None:
        """The left, top, right and bottom in mm of what there is to see.

        Inputs:
            board: Geometry from the inspect or compare job.
        Outputs:
            The box around the edge, or around the pads and tracks of a board that has
            no edge yet. None for a board without any of them.
        """
        if self.surface(board):
            points = board["bounds"]
        else:
            points = [
                point
                for part in board["footprints"]
                for pad in part["pads"]
                for ring in pad.get("contours", [[pad["at"]]])
                for point in ring
            ]
            for track in board["tracks"]:
                points += track["start"], track["end"]
        if not points:
            return None
        xs, ys = zip(*points)
        return min(xs), min(ys), max(xs), max(ys)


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
        """An open connection, as wide on screen at every zoom.

        Outputs:
            A dashed line of 2 pixels, or a dot of 8 pixels when the ends coincide, as
            they do for a connection to a copper area.
        """
        start, end = connection["start"], connection["end"]
        width = 8 if start == end else 2
        line = self.line(start, end, width, BoardColors.OPEN).removesuffix("/>")
        return f'{line} vector-effect="non-scaling-stroke" stroke-dasharray="5 5"/>'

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
            The SVG document. It shows the board's frame and a margin around it.
        """
        frame = BoardFrame()
        x0, y0, x1, y1 = frame(board) or (0, 0, 0, 0)
        surface = self.area(frame.surface(board), BoardColors.SURFACE)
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
