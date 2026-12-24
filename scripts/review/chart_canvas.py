"""chart_canvas.py: draw the progress chart as a PNG with Pillow.

This is the only module of the routing records that needs Pillow, which KiCad's Python
does not have on macOS. It is imported when a chart is drawn.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


class ChartCanvas:
    """A supersampled drawing surface for the progress chart."""

    def __init__(self, width: int, height: int, scale: int = 2):
        """Create a white canvas.

        Inputs:
            width: Output width in pixels.
            height: Output height in pixels.
            scale: Supersampling factor; every coordinate is multiplied by it.
        """
        self.scale = scale
        self.width, self.height = width, height
        self.image = Image.new("RGB", (width * scale, height * scale), "white")
        self.draw = ImageDraw.Draw(self.image)

    def xy(self, value: float) -> int:
        """Convert a chart coordinate to a supersampled pixel."""
        return round(value * self.scale)

    @staticmethod
    def font(
        size: int, bold: bool = False
    ) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
        """Load a Windows UI font of ``size`` pixels, or the default font when none is installed."""
        names = (
            [r"C:\Windows\Fonts\seguisb.ttf", r"C:\Windows\Fonts\arialbd.ttf"]
            if bold
            else [r"C:\Windows\Fonts\segoeui.ttf", r"C:\Windows\Fonts\arial.ttf"]
        )
        for name in names:
            try:
                return ImageFont.truetype(name, size)
            except OSError:
                pass
        return ImageFont.load_default(size=size)

    def text(
        self,
        x: float,
        y: float,
        value: str,
        size: int,
        color: str,
        *,
        bold: bool = False,
        anchor: str | None = None,
    ) -> None:
        """Draw text with its anchor at (``x``, ``y``) in chart coordinates."""
        self.draw.text(
            (self.xy(x), self.xy(y)),
            value,
            fill=color,
            font=self.font(self.xy(size), bold),
            anchor=anchor,
        )

    def line(
        self,
        vertices: list[tuple[float, float]],
        color: str,
        pattern: tuple[int, ...] | None,
        thickness: int = 3,
    ) -> None:
        """Draw a polyline, solid or dashed.

        Inputs:
            vertices: Chart coordinates; fewer than two draw nothing.
            color: Line color.
            pattern: Alternating dash and gap lengths, or None for a solid line.
            thickness: Line width in chart units.
        """
        xy, draw = self.xy, self.draw
        if len(vertices) < 2:
            return
        if pattern is None:
            draw.line(
                [(xy(x), xy(y)) for x, y in vertices],
                fill=color,
                width=xy(thickness),
                joint="curve",
            )
            return
        index, used = 0, 0.0
        for (x1, y1), (x2, y2) in zip(vertices, vertices[1:]):
            dx, dy = x2 - x1, y2 - y1
            length = math.hypot(dx, dy)
            position = 0.0
            while position < length:
                distance = min(pattern[index] - used, length - position)
                if index % 2 == 0 and distance > 0:
                    a, b = position / length, (position + distance) / length
                    draw.line(
                        (
                            xy(x1 + dx * a),
                            xy(y1 + dy * a),
                            xy(x1 + dx * b),
                            xy(y1 + dy * b),
                        ),
                        fill=color,
                        width=xy(thickness),
                    )
                position += distance
                used += distance
                if used >= pattern[index] - 1e-8:
                    index = (index + 1) % len(pattern)
                    used = 0.0

    def marker(
        self, x: float, y: float, color: str, shape: str, radius: float = 4
    ) -> None:
        """Draw a circle, square, diamond or (for any other shape) triangle marker."""
        xy, draw = self.xy, self.draw
        box = (xy(x - radius), xy(y - radius), xy(x + radius), xy(y + radius))
        if shape == "circle":
            draw.ellipse(box, fill="white", outline=color, width=xy(2))
        elif shape == "square":
            draw.rectangle(box, fill="white", outline=color, width=xy(2))
        elif shape == "diamond":
            draw.polygon(
                [
                    (xy(x), xy(y - radius)),
                    (xy(x + radius), xy(y)),
                    (xy(x), xy(y + radius)),
                    (xy(x - radius), xy(y)),
                ],
                fill=color,
            )
        else:
            draw.polygon(
                [
                    (xy(x), xy(y - radius)),
                    (xy(x + radius), xy(y + radius)),
                    (xy(x - radius), xy(y + radius)),
                ],
                fill=color,
            )

    def save(self, output: Path) -> None:
        """Downsample to the output size, write an optimized PNG and check the file."""
        self.image.resize((self.width, self.height), Image.Resampling.LANCZOS).save(
            output, format="PNG", optimize=True
        )
        with Image.open(output) as picture:
            picture.verify()

    @staticmethod
    def is_valid(path: Path) -> bool:
        """Say whether ``path`` is a readable, intact PNG."""
        try:
            with Image.open(path) as picture:
                if picture.format != "PNG":
                    return False
                picture.verify()
            return True
        except (OSError, ValueError):
            return False
