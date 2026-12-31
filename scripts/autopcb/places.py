"""places.py: the main places of the desktop window, an icon and a word each.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from PySide6.QtCore import QObject, QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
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


class PlaceButton(QToolButton):
    """The button of one place, no wider than its word needs, so that five fit a row."""

    def sizeHint(self) -> QSize:
        """The size for the icon above the word."""
        words = self.fontMetrics().horizontalAdvance(self.text())
        return QSize(max(48, words + 10), super().sizeHint().height())

    def minimumSizeHint(self) -> QSize:
        """As ``sizeHint``; the word stays whole."""
        return self.sizeHint()


class PlaceBar(QWidget):
    """The buttons of the places: a column as wide as the widest of them, or a row."""

    def __init__(self, parent: QWidget):
        """Create an empty bar with the name that a screen reader says for it."""
        super().__init__(parent)
        self.setObjectName("places")
        self.setAccessibleName("Places")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.row = Reflow(self, spacing=4, column=True)
        self.row.setContentsMargins(4, 4, 4, 4)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)

    def lay(self, narrow: bool) -> None:
        """Lay the buttons in a row across the bottom, or in a column at the left.

        Inputs:
            narrow: Whether the window is narrow; the row then goes on in a second one
                when the words are large.
        """
        self.row.column = not narrow
        policy = QSizePolicy.Policy
        self.setSizePolicy(
            policy.Preferred if narrow else policy.Fixed,
            policy.Minimum if narrow else policy.Preferred,
        )
        self.row.invalidate()
        self.updateGeometry()

    def widest(self) -> int:
        """The width of the column: the widest button, its breathing room and the
        margins, in pixels.
        """
        margins = self.row.contentsMargins()
        widths = (item.sizeHint().width() for _, item in self.row.shown())
        return max(widths, default=0) + 16 + margins.left() + margins.right()

    def sizeHint(self) -> QSize:
        """The size of the column, or of one row."""
        if not self.row.column:
            return self.row.sizeHint()
        return QSize(self.widest(), self.row.heightForWidth(self.widest()))

    def minimumSizeHint(self) -> QSize:
        """A column is never narrower than its widest button; a row can wrap."""
        if not self.row.column:
            return self.row.minimumSize()
        return self.sizeHint()


class Places(QObject):
    """The main places of the window: a button for each page, one of them current."""

    changed = Signal(int)

    def __init__(self, parent: QWidget):
        """Create the bar of the buttons and the widget that holds the pages.

        Only the current page is shown, so that the others take no room.
        """
        super().__init__(parent)
        self.bar = PlaceBar(parent)
        self.pages = QWidget(parent)
        self.stack = QVBoxLayout(self.pages)
        self.stack.setContentsMargins(0, 0, 0, 0)
        self.buttons: list[QToolButton] = []
        self.shown: list[QWidget] = []
        self.current = 0

    @property
    def page(self) -> QWidget:
        """The page on screen."""
        return self.shown[self.current]

    def word(self, index: int) -> str:
        """The name of a place."""
        return self.buttons[index].text()

    def add(self, page: QWidget, word: str, drawing: QPainterPath) -> QToolButton:
        """Add a place after those that there are.

        Inputs:
            page: What the place shows.
            word: Its name, one word.
            drawing: Its icon, on a 24 by 24 grid.
        Outputs:
            Its button.
        """
        button = PlaceButton(self.bar)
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
        button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        index = len(self.buttons)
        button.clicked.connect(lambda: self.show_page(index))
        self.buttons.append(button)
        self.bar.row.addWidget(button)
        self.shown.append(page)
        self.stack.addWidget(page)
        page.setVisible(not index)
        button.setChecked(not index)
        return button

    def lay(self, narrow: bool) -> None:
        """Put the places at the bottom of a narrow window, else at its left."""
        self.bar.lay(narrow)

    def show_page(self, index: int) -> None:
        """Show the page of a place and mark its button.

        The keyboard's focus follows from one place button to another, or two of them
        would look chosen. It also moves to the button when the page that has it goes,
        which would else leave it on whatever comes next.
        """
        focus = QApplication.focusWidget()
        leaves = index != self.current and focus and self.page.isAncestorOf(focus)
        if focus in self.buttons or leaves:
            self.buttons[index].setFocus()
        self.buttons[index].setChecked(True)
        if index != self.current:
            self.page.hide()
            self.current = index
            self.page.show()
            self.changed.emit(index)
