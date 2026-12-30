"""window_widgets.py: the parts of the desktop window that Qt does not give as they are.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from PySide6.QtCore import QModelIndex, QPoint, QSize
from PySide6.QtWidgets import QCheckBox, QStyledItemDelegate, QStyleOptionViewItem


class Touch:
    """The smallest side of anything that is pressed, in pixels."""

    SIDE = 48

    def __call__(self, size: QSize) -> QSize:
        """A size that is at least that large both ways."""
        return size.expandedTo(QSize(self.SIDE, self.SIDE))


touch = Touch()


class CheckBox(QCheckBox):
    """A check box with a row of 48 pixels that can be pressed anywhere."""

    def sizeHint(self) -> QSize:
        """The size of the box and its text, at least 48 pixels high."""
        return touch(super().sizeHint())

    def minimumSizeHint(self) -> QSize:
        """As ``sizeHint``; the row does not get smaller."""
        return self.sizeHint()

    def hitButton(self, point: QPoint) -> bool:
        """The whole row takes a click, not only the box and the words."""
        return self.rect().contains(point)


class FindingRows(QStyledItemDelegate):
    """Rows of the findings list that are high enough to press."""

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        """The size of a cell, at least 48 pixels high."""
        size = super().sizeHint(option, index)
        size.setHeight(max(size.height(), Touch.SIDE))
        return size
