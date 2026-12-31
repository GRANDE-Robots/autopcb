"""window_widgets.py: the parts of the desktop window that Qt does not give as they are.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QModelIndex, QPoint, QRect, QSize, Qt
from PySide6.QtGui import QFontMetrics, QTextOption
from PySide6.QtWidgets import (
    QCheckBox,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionButton,
    QStyleOptionViewItem,
    QStylePainter,
    QTreeWidget,
)


class Touch:
    """The smallest side of anything that is pressed, in pixels."""

    SIDE = 48

    def __call__(self, size: QSize) -> QSize:
        """A size that is at least that large both ways."""
        return size.expandedTo(QSize(self.SIDE, self.SIDE))


touch = Touch()


class Words:
    """Breaks a text between words into lines that fit a width."""

    def __call__(self, text: str, metrics: QFontMetrics, width: int) -> str:
        """The text with its lines separated by newlines; a single long word stays."""
        lines = [""]
        for word in text.split():
            longer = f"{lines[-1]} {word}".strip()
            if lines[-1] and metrics.horizontalAdvance(longer) > width:
                lines.append(word)
            else:
                lines[-1] = longer
        return "\n".join(lines)


words = Words()


class Wrapping:
    """What a button and a check box share: they break their text when they get narrow.

    The class that takes this on names its ``KIND`` of Qt control.
    """

    def __init__(self, text: str):
        """Create the control with a text; it may get narrower than the text."""
        super().__init__(text)
        policy = QSizePolicy.Policy.Preferred
        self.setSizePolicy(policy, policy)

    def around(self) -> int:
        """The width that the style adds to the text, in pixels."""
        one = self.fontMetrics().size(Qt.TextFlag.TextShowMnemonic, self.text())
        return super().sizeHint().width() - one.width()

    def lines(self, width: int) -> str:
        """The text as it is drawn at a width of the whole control in pixels."""
        return words(self.text(), self.fontMetrics(), width - self.around())

    def minimumSizeHint(self) -> QSize:
        """As narrow as the longest word allows."""
        widths = map(self.fontMetrics().horizontalAdvance, self.text().split())
        return touch(QSize(max(widths, default=0) + self.around(), 0))

    def sizeHint(self) -> QSize:
        """The size with the text in one line, at least 48 pixels both ways."""
        return touch(super().sizeHint())

    def hasHeightForWidth(self) -> bool:
        """A narrow control takes more lines."""
        return True

    def heightForWidth(self, width: int) -> int:
        """The height at a width."""
        more = self.lines(width).count("\n")
        return self.sizeHint().height() + more * self.fontMetrics().lineSpacing()

    def paintEvent(self, _event) -> None:
        """Draw the control as Qt does, with its text in the lines that fit."""
        option = QStyleOptionButton()
        self.initStyleOption(option)
        option.text = self.lines(self.width())
        QStylePainter(self).drawControl(self.KIND, option)


class Button(Wrapping, QPushButton):
    """A push button that wraps its words."""

    KIND = QStyle.ControlElement.CE_PushButton


class CheckBox(Wrapping, QCheckBox):
    """A check box that wraps its words, in a row that can be pressed anywhere."""

    KIND = QStyle.ControlElement.CE_CheckBox

    def hitButton(self, point: QPoint) -> bool:
        """The whole row takes a click, not only the box and the words."""
        return self.rect().contains(point)


class StatusText(QPlainTextEdit):
    """The status line: it wraps anywhere, grows to a few lines and then scrolls.

    A label would force the window as wide as the longest word, such as a path. It
    takes at most an eighth of the height of its window, but no less than two lines.
    """

    LINES = 4

    def __init__(self):
        """Create an empty line that can be selected and copied."""
        super().__init__()
        self.setReadOnly(True)
        self.setObjectName("status")
        self.setAccessibleName("Status")
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.setTabChangesFocus(True)
        flags = Qt.TextInteractionFlag
        self.setTextInteractionFlags(
            flags.TextSelectableByMouse | flags.TextSelectableByKeyboard
        )
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.document().setDocumentMargin(0)
        self.textChanged.connect(self.fit)

    def text(self) -> str:
        """What the line says."""
        return self.toPlainText()

    def setText(self, text: str) -> None:
        """Say something else."""
        self.setPlainText(text)

    def resizeEvent(self, event) -> None:
        """Another width takes another number of lines."""
        super().resizeEvent(event)
        self.fit()

    def changeEvent(self, event) -> None:
        """Another font takes other lines."""
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange:
            self.fit()

    def fit(self) -> None:
        """Take the height of the lines there are, up to what the window allows."""
        spacing = self.fontMetrics().lineSpacing()
        lines = max(int(self.document().size().height()), 1)
        room = max(2, min(self.LINES, self.window().height() // (8 * spacing)))
        # One pixel more, or Qt scrolls a text that just fits.
        self.setFixedHeight(min(lines, room) * spacing + 1 + 2 * self.frameWidth())


class FindingRows(QStyledItemDelegate):
    """Rows of the findings list that are high enough to press and to read.

    A narrow list shows one column, so its first cell writes the whole row.
    """

    # The column that holds the message and takes the width that the others leave.
    MESSAGE = 1

    def __init__(self, tree: QTreeWidget):
        """Start with a cell for each column of a tree."""
        super().__init__(tree)
        self.tree, self.stacked = tree, False

    def initStyleOption(self, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        """Set what a cell draws."""
        super().initStyleOption(option, index)
        if self.stacked:
            columns = range(index.model().columnCount(index.parent()))
            texts = (index.siblingAtColumn(column).data() for column in columns)
            # Qt breaks a line of a cell only at its own line separator.
            option.text = "\u2028".join(text for text in texts if text)

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        """The size of a cell, at least 48 pixels high and as high as its words need."""
        if self.stacked or index.column() == self.MESSAGE:
            if self.stacked:
                # The words wrap inside what the indentation leaves of the column.
                depth, parent = 1, index.parent()
                while parent.isValid():
                    depth, parent = depth + 1, parent.parent()
                width = self.tree.columnWidth(0) - depth * self.tree.indentation()
            else:
                width = self.tree.columnWidth(self.MESSAGE)
            option = QStyleOptionViewItem(option)
            # An empty rectangle would turn the wrapping off.
            option.rect = QRect(0, 0, width, 10_000)
        size = super().sizeHint(option, index)
        size.setHeight(max(size.height(), Touch.SIDE))
        return size
