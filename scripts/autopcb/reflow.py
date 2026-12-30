"""reflow.py: a row of widgets that goes on in further rows when it gets narrow.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtWidgets import QLayout, QLayoutItem, QWidget


class Reflow(QLayout):
    """A row of widgets that goes on in further rows when they do not fit one.

    A widget that expands takes what its row leaves over. In one row without such a
    widget, what follows ``addStretch`` is pushed to the right; in several rows the
    widgets of each row share it, so that they form a grid.
    """

    def __init__(
        self, parent: QWidget | None = None, spacing: int = 8, column: bool = False
    ):
        """Create an empty row without margins.

        Inputs:
            parent: Widget that the row lays out, or None.
            spacing: Space between the widgets in pixels.
            column: Whether each widget gets a row of its own at any width.
        """
        super().__init__(parent)
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(spacing)
        self.column = column
        self.entries: list[QLayoutItem] = []
        self.gap = None

    def addItem(self, item: QLayoutItem) -> None:
        """Take over an item; Qt calls this for ``addWidget``."""
        self.entries.append(item)

    def addStretch(self) -> None:
        """Push what is added from now on to the right while all is in one row."""
        self.gap = len(self.entries)

    def count(self) -> int:
        """The number of items."""
        return len(self.entries)

    def itemAt(self, index: int) -> QLayoutItem | None:
        """The item at an index, or None."""
        return self.entries[index] if 0 <= index < len(self.entries) else None

    def takeAt(self, index: int) -> QLayoutItem | None:
        """Take the item at an index out, or give None."""
        return self.entries.pop(index) if 0 <= index < len(self.entries) else None

    def expandingDirections(self) -> Qt.Orientation:
        """Neither way asks for more room than its widgets need."""
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        """The height depends on how many rows the width allows."""
        return True

    def shown(self) -> list[tuple[int, QLayoutItem]]:
        """The items that are not hidden, with their index."""
        return [
            (at, item) for at, item in enumerate(self.entries) if not item.isEmpty()
        ]

    def _padded(self, width: int, height: int) -> QSize:
        """A size with the margins added."""
        margins = self.contentsMargins()
        return QSize(width, height).grownBy(margins)

    def sizeHint(self) -> QSize:
        """The size of one row with every widget at its preferred size."""
        hints = [item.sizeHint() for _, item in self.shown()]
        width = sum(hint.width() for hint in hints)
        return self._padded(
            width + self.spacing() * max(0, len(hints) - 1),
            max((hint.height() for hint in hints), default=0),
        )

    def minimumSize(self) -> QSize:
        """The width of the widest smallest widget, so that the row can get narrow."""
        sizes = [item.minimumSize() for _, item in self.shown()]
        return self._padded(
            max((size.width() for size in sizes), default=0),
            max((size.height() for size in sizes), default=0),
        )

    @staticmethod
    def expands(item: QLayoutItem) -> bool:
        """Whether an item takes what its row leaves over."""
        return bool(item.expandingDirections() & Qt.Orientation.Horizontal)

    def wanted(self, item: QLayoutItem) -> int:
        """The width in pixels that an item needs in a row: its preferred one, or for
        one that expands its smallest, but never less than its longest word.
        """
        if not self.expands(item):
            return item.sizeHint().width()
        widget = item.widget()
        word = widget.minimumSizeHint().width() if widget else 0
        return max(item.minimumSize().width(), word)

    def rows(self, width: int) -> list[list[list]]:
        """The rows at a width in pixels.

        Outputs:
            For each widget of a row its index, item, width and the space before it
            beyond the usual spacing.
        """
        rows, row, used = [], [], 0
        for index, item in self.shown():
            wide = min(self.wanted(item), width)
            if row and (self.column or used + self.spacing() + wide > width):
                rows.append(row)
                row, used = [], 0
            used += wide + (self.spacing() if row else 0)
            row.append([index, item, wide, 0])
        if row:
            rows.append(row)
        for row in rows:
            self._share(row, width, len(rows))
        return rows

    def _share(self, row: list, width: int, rows: int) -> None:
        """Hand out what a row leaves over, as the class says."""
        left = width - sum(entry[2] for entry in row) - self.spacing() * (len(row) - 1)
        takers = [entry for entry in row if self.expands(entry[1])]
        if not takers and rows == 1:
            after = [entry for entry in row if entry[0] == self.gap]
            if after:
                after[0][3] = left
            return
        takers = takers or row
        for number, entry in enumerate(takers):
            entry[2] += left // len(takers) + (number < left % len(takers))

    @staticmethod
    def height_of(row: list) -> int:
        """The height that the tallest widget of a row needs at its width."""
        return max(
            item.heightForWidth(wide)
            if item.hasHeightForWidth()
            else item.sizeHint().height()
            for _, item, wide, _ in row
        )

    def heightForWidth(self, width: int) -> int:
        """The height of all rows at a width, margins included."""
        margins = self.contentsMargins()
        rows = self.rows(width - margins.left() - margins.right())
        heights = [self.height_of(row) for row in rows]
        gaps = self.spacing() * max(0, len(rows) - 1)
        return sum(heights) + gaps + margins.top() + margins.bottom()

    def setGeometry(self, rect: QRect) -> None:
        """Lay the widgets out inside a rectangle."""
        super().setGeometry(rect)
        inner = rect.marginsRemoved(self.contentsMargins())
        top = inner.y()
        for row in self.rows(inner.width()):
            height, left = self.height_of(row), inner.x()
            for _, item, wide, before in row:
                left += before
                item.setGeometry(QRect(left, top, wide, height))
                left += wide + self.spacing()
            top += height + self.spacing()
