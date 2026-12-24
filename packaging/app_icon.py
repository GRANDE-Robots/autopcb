"""app_icon.py: convert the SVG application icon to the formats of Windows and macOS.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from pathlib import Path
import struct


class AppIcon:
    """Writes ``.ico`` and ``.icns`` files, which hold one PNG image per size."""

    WINDOWS_SIZES = (16, 24, 32, 48, 64, 128, 256)
    MAC_TYPES = {b"ic07": 128, b"ic08": 256, b"ic09": 512, b"ic10": 1024}
    MAC_MARGIN = 100 / 1024
    """Empty share on each side, which macOS expects in the icon of an app."""

    def __call__(self, svg: Path, target: Path) -> Path:
        """Render an SVG file into an icon file.

        Inputs:
            svg: The drawing.
            target: The file to write; its suffix, ``.ico`` or ``.icns``, sets the format.
        Outputs:
            ``target``.
        """
        write = {".ico": self._windows, ".icns": self._mac}[target.suffix]
        target.write_bytes(write(svg))
        return target

    def _windows(self, svg: Path) -> bytes:
        """The bytes of an ``.ico`` file: a directory of images, then the images."""
        images = [(size, self.png(svg, size)) for size in self.WINDOWS_SIZES]
        offset = 6 + 16 * len(images)
        entries = b""
        for size, image in images:
            side = size % 256  # The format writes 256 as 0.
            entries += struct.pack(
                "<4B2H2I", side, side, 0, 0, 1, 32, len(image), offset
            )
            offset += len(image)
        head = struct.pack("<3H", 0, 1, len(images))
        return head + entries + b"".join(image for _, image in images)

    def _mac(self, svg: Path) -> bytes:
        """The bytes of an ``.icns`` file: typed images, each with its length."""
        body = b""
        for kind, size in self.MAC_TYPES.items():
            image = self.png(svg, size, margin=self.MAC_MARGIN)
            body += kind + struct.pack(">I", 8 + len(image)) + image
        return b"icns" + struct.pack(">I", 8 + len(body)) + body

    @staticmethod
    def png(svg: Path, size: int, *, margin: float = 0) -> bytes:
        """Render the drawing as a PNG image.

        Inputs:
            svg: The drawing.
            size: Width and height in pixels.
            margin: Share of the size to leave empty on each side.
        Outputs:
            The bytes of the PNG file.
        """
        from PySide6.QtCore import QBuffer, QIODevice, QRectF, Qt
        from PySide6.QtGui import QImage, QPainter
        from PySide6.QtSvg import QSvgRenderer

        image = QImage(size, size, QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        edge, side = size * margin, size * (1 - 2 * margin)
        QSvgRenderer(str(svg)).render(painter, QRectF(edge, edge, side, side))
        painter.end()
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        image.save(buffer, "PNG")
        return bytes(buffer.data())
