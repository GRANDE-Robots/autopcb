"""board_view.py: draw one board in the desktop window.

Positions and sizes are in mm, from the inspect and compare jobs.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from PySide6.QtCore import QElapsedTimer, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QApplication,
    QGraphicsEllipseItem,
    QGraphicsScene,
    QGraphicsView,
)

from autopcb.board_picture import BoardColors, BoardFrame


class BoardView(QGraphicsView):
    """A zoomable drawing of one board's outline, tracks, vias, pads and front silkscreen.

    It shows the whole board, also after the window changes its size, until the user
    zooms or a point is located. A double-click or the Home key shows it again. Linked
    views show the same place of their boards.
    """

    # With more open connections than this, only their lines are drawn.
    MARKED_ENDS = 20
    HOLE = QColor(BoardColors.HOLE)

    @staticmethod
    def contour_path(rings: list) -> QPainterPath:
        """A painter path from polygon rings.

        Inputs:
            rings: Lists of [x, y] points in mm. Every non-empty ring is closed.
        """
        path = QPainterPath()
        for ring in rings:
            if ring:
                path.moveTo(*ring[0])
                for point in ring[1:]:
                    path.lineTo(*point)
                path.closeSubpath()
        return path

    @staticmethod
    def round_stroke(scene, start, end, width: float, color: QColor):
        """Draw a round-capped line, or a dot when its ends coincide.

        Inputs:
            scene: Scene to draw into.
            start: Start (x, y) in mm.
            end: End (x, y) in mm.
            width: Line width in mm.
            color: Line colour.
        Outputs:
            The scene item.
        """
        x, y = start
        if start == end:
            return scene.addEllipse(
                x - width / 2,
                y - width / 2,
                width,
                width,
                QPen(Qt.PenStyle.NoPen),
                color,
            )
        pen = QPen(color, width)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        return scene.addLine(x, y, *end, pen)

    def __init__(self, hint: str):
        """Create an empty, antialiased view that scrolls by dragging.

        Inputs:
            hint: What to do to see a board here, shown while there is none.
        """
        super().__init__()
        self.hint, self.fitted, self.linked = hint, True, None
        self.setScene(QGraphicsScene(self))
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setBackgroundBrush(self.HOLE)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        # A zoomed drawing keeps its middle when the preview takes half its width.
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        # The Home key works after a zoom without a click on the board.
        self.setFocusPolicy(Qt.FocusPolicy.WheelFocus)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.highlight, self.located = None, QElapsedTimer()

    def tell(self, hint: str) -> None:
        """Show another hint from now on while there is no board."""
        self.hint = hint
        self.viewport().update()

    def link(self, other: BoardView) -> None:
        """Let this view and another one show the same place from now on."""
        self.linked, other.linked = other, self

    def share(self) -> None:
        """Let the linked view show the place that this one shows, if it has a board."""
        other = self.linked
        if other is None or not other.scene().items():
            return
        other.fitted = self.fitted
        if self.fitted:
            other.fit()
        else:
            other.setTransform(self.transform())
            other.centerOn(self.mapToScene(self.viewport().rect().center()))

    def show_board(self, board: dict) -> None:
        """Draw a board. A view that the user zoomed stays on a board of the same size,
        and a view linked to such a one shows the same place.

        Inputs:
            board: Geometry from the inspect job, in mm, or the preview of the compare
                job with its open connections. An empty record, or a board without an
                edge, pads and tracks, clears the view.
        """
        scene = self.scene()
        scene.clear()
        self.highlight = None
        frame = BoardFrame()
        box = frame(board) if board else None
        if not box:
            scene.setSceneRect(QRectF())
            return
        x0, y0, x1, y1 = box
        edge = QPen(QColor(BoardColors.EDGE), 0.10)
        surface, gold = QColor(BoardColors.SURFACE), QColor(BoardColors.PAD)
        no_pen = QPen(Qt.PenStyle.NoPen)
        scene.addPath(BoardView.contour_path(frame.surface(board)), edge, surface)
        for track in board["tracks"]:
            self.add_track(track)
        for fp in board["footprints"]:
            for rings in fp.get("front_silk", ()):
                scene.addPath(
                    BoardView.contour_path(rings), no_pen, QColor(BoardColors.SILK)
                ).setZValue(4)
            for pad in fp["pads"]:
                if "contours" in pad:
                    item = scene.addPath(
                        BoardView.contour_path(pad["contours"]),
                        no_pen,
                        gold,
                    )
                else:
                    x, y = pad["at"]
                    w, h = pad["size"]
                    item = scene.addRect(x - w / 2, y - h / 2, w, h, no_pen, gold)
                item.setZValue(5)
                item.setToolTip(f"{fp['ref']}.{pad['number']} · {pad['net']}")
                if pad.get("hole"):
                    drill = pad["hole"]
                    hole = BoardView.round_stroke(
                        scene,
                        drill["start"],
                        drill["end"],
                        drill["width_mm"],
                        self.HOLE,
                    )
                    hole.setZValue(6)
                    hole.setToolTip(item.toolTip())
            text = scene.addText(fp["ref"], QFont("Inter", 9))
            text.setDefaultTextColor(QColor(BoardColors.LABEL))
            text.setScale(0.12)
            label_at = fp.get("label_at", fp["at"])
            text.setPos(
                QPointF(*label_at) - text.boundingRect().center() * text.scale()
            )
            text.setZValue(7)
        missing = board.get("open", ())
        few = len(missing) <= self.MARKED_ENDS
        for connection in missing:
            self.add_open(connection, width=2 if few else 1, ends=few)
        region = QRectF(x0, y0, x1 - x0, y1 - y0).adjusted(-3, -3, 3, 3)
        moved = region != scene.sceneRect()
        scene.setSceneRect(region)
        other = self.linked
        if other and not other.fitted and other.sceneRect() == region:
            other.share()
        elif moved or self.fitted:
            self.fit()

    def add_track(self, track: dict) -> list:
        """Draw a track, arc or via with its drill hole.

        Inputs:
            track: One of the tracks of a board's geometry.
        Outputs:
            The items of the scene that show it.
        """
        scene, layer = self.scene(), track["layer"]
        color = QColor(BoardColors.PAD if track["via"] else BoardColors.copper(layer))
        if "contours" in track:
            item = scene.addPath(
                BoardView.contour_path(track["contours"]),
                QPen(Qt.PenStyle.NoPen),
                color,
            )
        else:
            width = track.get("width_mm", 0.2)
            item = BoardView.round_stroke(
                scene, track["start"], track["end"], width, color
            )
        item.setZValue(4 if track["via"] else {"F.Cu": 3, "B.Cu": 1}.get(layer, 2))
        items = [item]
        if track.get("drill_mm", 0) > 0:
            at, drill = track["start"], track["drill_mm"]
            items.append(BoardView.round_stroke(scene, at, at, drill, self.HOLE))
            items[1].setZValue(6)
        for item in items:
            item.setToolTip(f"{track['net']} · {layer}")
        return items

    def add_open(self, connection: dict, *, width: int, ends: bool) -> list:
        """Draw a dashed line for an open connection, as wide on screen at every zoom.

        Inputs:
            connection: Its ends in mm and its label.
            width: Width of the line in pixels.
            ends: Whether both ends get a ring.
        Outputs:
            The items of the scene that show it.
        """
        missing = QPen(QColor(BoardColors.OPEN), width)
        missing.setCosmetic(True)
        places = connection["start"], connection["end"]
        dashed = QPen(missing)
        dashed.setDashPattern([2.5, 2.5])
        items = [self.scene().addLine(*places[0], *places[1], dashed)]
        for place in places if ends else ():
            ring = self.scene().addEllipse(-6, -6, 12, 12, missing)
            ring.setFlag(ring.GraphicsItemFlag.ItemIgnoresTransformations)
            ring.setPos(*place)
            items.append(ring)
        for item in items:
            item.setZValue(8)
            item.setToolTip(f"Open: {connection['label']}")
        return items

    def fit(self) -> None:
        """Show the whole board."""
        self.fitted = True
        self.fitInView(self.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)

    def resizeEvent(self, event):
        """Keep showing the whole board, unless the user zoomed."""
        super().resizeEvent(event)
        if self.fitted:
            self.fit()

    def mouseDoubleClickEvent(self, event):
        """Show the whole board again, unless the click before it located a point."""
        event.accept()
        pause = QApplication.doubleClickInterval()
        if self.located.isValid() and not self.located.hasExpired(pause):
            return
        self.fit()
        self.share()

    def mouseMoveEvent(self, event):
        """Move the board, and the linked one with it, while it is dragged."""
        super().mouseMoveEvent(event)
        if event.buttons():
            self.share()

    def keyPressEvent(self, event):
        """Zoom on plus and minus, show the whole board on Home, move it on the arrows."""
        if event.key() == Qt.Key.Key_Home:
            self.fit()
        elif event.key() in (Qt.Key.Key_Plus, Qt.Key.Key_Minus):
            self.zoom(
                event.key() == Qt.Key.Key_Plus,
                QGraphicsView.ViewportAnchor.AnchorViewCenter,
            )
        else:
            super().keyPressEvent(event)
        self.share()

    def drawForeground(self, painter, rect):
        """Write the hint in the middle of an empty view."""
        super().drawForeground(painter, rect)
        if not self.scene().items():
            painter.resetTransform()
            painter.setPen(QColor("#8fa79b"))
            painter.drawText(
                self.viewport().rect().adjusted(24, 24, -24, -24),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                self.hint,
            )

    def locate(self, x: float, y: float) -> None:
        """Mark a point and centre it, first zooming to a 14 mm square when the view is larger.

        The mark is a pale ring on a wider dark one, so that it shows on every colour.

        Inputs:
            x: Horizontal position in mm.
            y: Vertical position in mm.
        """
        self.fitted = False
        for view in filter(None, (self, self.linked)):
            view.located.start()
        self.setFocus()
        if self.highlight:
            self.scene().removeItem(self.highlight)
        self.highlight = self.scene().addEllipse(
            x - 0.9, y - 0.9, 1.8, 1.8, QPen(QColor("#fff4bc"), 0.2)
        )
        self.highlight.setZValue(100)
        dark = QGraphicsEllipseItem(self.highlight.rect(), self.highlight)
        dark.setPen(QPen(self.HOLE, 0.5))
        dark.setFlag(dark.GraphicsItemFlag.ItemStacksBehindParent)
        visible = self.mapToScene(self.viewport().rect()).boundingRect()
        if min(visible.width(), visible.height()) > 14:
            self.fitInView(
                QRectF(x - 7, y - 7, 14, 14), Qt.AspectRatioMode.KeepAspectRatio
            )
        self.centerOn(QPointF(x, y))
        self.share()

    def zoom(self, closer: bool, about: QGraphicsView.ViewportAnchor) -> None:
        """Zoom by 15 percent, in or out, about a place that stays where it is."""
        self.fitted = False
        factor = 1.15 if closer else 1 / 1.15
        self.setTransformationAnchor(about)
        self.scale(factor, factor)

    def wheelEvent(self, event):
        """Zoom by one step about the cursor."""
        self.zoom(
            event.angleDelta().y() > 0, QGraphicsView.ViewportAnchor.AnchorUnderMouse
        )
        self.share()
        event.accept()
