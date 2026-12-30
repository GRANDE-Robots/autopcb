"""places.py: the main places of the desktop window, an icon and a word each.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from PySide6.QtCore import QObject, QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QToolButton,
    QWidget,
)

from autopcb.reflow import Reflow


class PlaceIcons:
    """Draws the icon of each place in the colours of an unchecked and a checked button."""

    INK = "#204639"
    PAPER = "#f9fffb"

    @staticmethod
    def pencil() -> QPainterPath:
        """A pencil on a line, for writing what a board should do."""
        path = QPainterPath()
        for start, *points in (
            ((4, 20), (5, 16), (16, 5), (19, 8), (8, 19), (4, 20)),
            ((13, 20), (20, 20)),
        ):
            path.moveTo(*start)
            for point in points:
                path.lineTo(*point)
        return path

    @staticmethod
    def parts() -> QPainterPath:
        """A list of parts."""
        path = QPainterPath()
        for top in (4, 10.5, 17):
            path.addRect(4, top, 3, 3)
            path.moveTo(11, top + 1.5)
            path.lineTo(20, top + 1.5)
        return path

    @staticmethod
    def track() -> QPainterPath:
        """A track between two pads."""
        path = QPainterPath()
        path.addEllipse(2.5, 16.5, 5, 5)
        path.addEllipse(16.5, 2.5, 5, 5)
        path.moveTo(5, 16.5)
        path.lineTo(5, 14)
        path.lineTo(14, 5)
        path.lineTo(16.5, 5)
        return path

    @staticmethod
    def tick() -> QPainterPath:
        """A check mark in a circle."""
        path = QPainterPath()
        path.addEllipse(3, 3, 18, 18)
        path.moveTo(7.5, 12.5)
        path.lineTo(10.5, 15.5)
        path.lineTo(16.5, 9)
        return path

    @staticmethod
    def package() -> QPainterPath:
        """An arrow that leaves a box."""
        path = QPainterPath()
        for start, *points in (
            ((5, 11), (5, 20), (19, 20), (19, 11)),
            ((12, 15), (12, 4)),
            ((8, 8), (12, 4), (16, 8)),
        ):
            path.moveTo(*start)
            for point in points:
                path.lineTo(*point)
        return path

    def __call__(self, drawing: QPainterPath) -> QIcon:
        """An icon of a drawing on a 24 by 24 grid."""
        icon = QIcon()
        for state, color in (
            (QIcon.State.Off, self.INK),
            (QIcon.State.On, self.PAPER),
        ):
            pixmap = QPixmap(96, 96)
            pixmap.fill(Qt.GlobalColor.transparent)
            painter = QPainter(pixmap)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.scale(4, 4)
            pen = QPen(QColor(color), 2)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.drawPath(drawing)
            painter.end()
            icon.addPixmap(pixmap, QIcon.Mode.Normal, state)
        return icon


class PlaceBar(QWidget):
    """The buttons of the places, in a column as wide as the widest of them."""

    def __init__(self, parent: QWidget):
        """Create an empty bar with the name that a screen reader says for it."""
        super().__init__(parent)
        self.setObjectName("places")
        self.setAccessibleName("Places")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.row = Reflow(self, spacing=4, column=True)
        self.row.setContentsMargins(4, 4, 4, 4)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)

    def widest(self) -> int:
        """The width of the widest button with the margins, in pixels."""
        margins = self.row.contentsMargins()
        widths = (item.sizeHint().width() for _, item in self.row.shown())
        return max(widths, default=0) + margins.left() + margins.right()

    def sizeHint(self) -> QSize:
        """The size of the column."""
        return QSize(self.widest(), self.row.heightForWidth(self.widest()))

    def minimumSizeHint(self) -> QSize:
        """A column is never narrower than its widest button."""
        return self.sizeHint()


class Places(QObject):
    """The main places of the window: a button for each page, one of them current."""

    changed = Signal(int)

    def __init__(self, parent: QWidget):
        """Create the bar of the buttons and the stack of the pages."""
        super().__init__(parent)
        self.bar = PlaceBar(parent)
        self.pages = QStackedWidget(parent)
        self.buttons: list[QToolButton] = []

    @property
    def current(self) -> int:
        """The index of the page on screen."""
        return self.pages.currentIndex()

    def word(self, index: int) -> str:
        """The name of a place."""
        return self.buttons[index].text()

    def add(self, page: QWidget, word: str, drawing: QPainterPath) -> QToolButton:
        """Add a place after those that there are.

        Inputs:
            page: What the place shows; it scrolls when the window is too low.
            word: Its name, one word.
            drawing: Its icon, on a 24 by 24 grid.
        Outputs:
            Its button.
        """
        button = QToolButton(self.bar)
        button.setObjectName("place")
        button.setText(word)
        button.setIcon(PlaceIcons()(drawing))
        button.setIconSize(QSize(24, 24))
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        button.setCheckable(True)
        # The arrow keys then move between the places.
        button.setAutoExclusive(True)
        button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        # A tool button keeps its own width unless its policy lets it grow.
        button.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        index = len(self.buttons)
        button.clicked.connect(lambda: self.show_page(index))
        self.buttons.append(button)
        self.bar.row.addWidget(button)
        area = QScrollArea(widgetResizable=True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        area.setWidget(page)
        self.pages.addWidget(area)
        if not index:
            button.setChecked(True)
        return button

    def show_page(self, index: int) -> None:
        """Show the page of a place and mark its button."""
        self.buttons[index].setChecked(True)
        if index != self.current:
            self.pages.setCurrentIndex(index)
            self.changed.emit(index)
