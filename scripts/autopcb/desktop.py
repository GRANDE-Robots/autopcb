"""desktop.py: local desktop surface for the jobs that the AutoPCB command runs.

Every job runs as a child process of ``python -m autopcb`` (or the frozen
executable) and the window shows its JSON report. The window never edits a design
itself. Board geometry is drawn in mm.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from datetime import datetime
from html import escape
import json
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import tempfile
import traceback
from uuid import uuid4

from PySide6.QtCore import (
    QElapsedTimer,
    QProcess,
    QProcessEnvironment,
    QSize,
    QSocketNotifier,
    Qt,
    QTemporaryFile,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import QDesktopServices, QFont, QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QBoxLayout,
    QDialogButtonBox,
    QFileDialog,
    QFrame,
    QHeaderView,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from autopcb.about import About
from autopcb.board_claim import BoardClaim
from autopcb.board_picture import BoardColors, BoardFrame
from autopcb.board_view import BoardView
from autopcb.findings import LastCheck, VerificationFindings
from autopcb.jobs import ElectricalReview
from autopcb.kicad_button import KiCadButton
from autopcb.native import Native, own_command
from autopcb.places import PlaceIcons, Places
from autopcb.private_copy import EVIDENCE
from autopcb.reflow import Reflow
from autopcb.requirements_file import RequirementsDraft, RequirementsFile
from autopcb.run_outcome import RunOutcome
from autopcb.saved_files import SavedFiles
from autopcb.version import VERSION
from autopcb.window_widgets import (
    Button,
    CheckBox,
    FindingRows,
    StatusText,
    Touch,
)
from autopcb.workspace import UserData, Workspace
from core.kicad_editor import EditorError, OpenBoards, open_boards
from core.paths import CACHE_ENV
from core.project import LIBRARY_TABLES, PROFILE_NAME, ProjectPaths


class Desktop(QMainWindow):
    """The main window: places that run AutoPCB jobs and show their reports."""

    # Emitted with the file of a project that the window now shows.
    selected = Signal(Path)
    SIZE = QSize(1280, 820)
    # Below this width the places go to the bottom and one drawing shows at a time.
    # The window gets as narrow as ``NARROWEST_PX``.
    NARROW_PX, NARROWEST_PX = 600, 320
    # Large text raises ``NARROW_PX``: each drawing is at least as wide as the longest
    # word of its title, beside the places, margins and a scroll bar.
    TITLE_WORD, BESIDE_PX = "connections", 208
    # The places in the order of their buttons.
    DESCRIBE, PROPOSAL, ROUTE, VERIFY, EXPORT = range(5)
    ICON = Path(__file__).with_name("autopcb.svg")
    EXAMPLE = "Two-layer I2C temperature sensor at 3.3 V"
    CHECKS = "Not checked yet. Run independent verification to see what KiCad finds."
    # The command line names its own next step for a missing review.
    REVIEW = "A person has to review the circuit. The guide linked on the Verify tab says how."
    GUIDE = About.SOURCE + "#evidence-for-a-checked-export"
    # How often the window looks whether the files of the preview on screen changed.
    WATCH_MS = 1000
    # A pause in typing this long writes the typed requirements to their draft.
    KEEP_MS = 500
    # A message stays this long before a running job shows its progress again.
    NOTICE_MS = 5000
    # A KiCad that can answer does so at once, unless a dialog is open there.
    EDITOR_ANSWERS_S = 2
    CANCELLED = "Job cancelled. Saved design left intact."
    # These jobs change no project file, so they can end at any time.
    CANCELLABLE = (
        "doctor",
        "propose",
        "inspect",
        "route",
        "compare",
        "verify",
        "export",
    )
    # What each job does, for the status line while it runs.
    ACTIVITIES = {
        "doctor": "Checking the KiCad installation",
        "propose": "Working out a proposal from the requirements",
        "create": "Creating the KiCad project",
        "inspect": "Reading the saved board",
        "configure-layout": "Writing the routing policy",
        "route": "Preparing the routing preview",
        "compare": "Drawing the preview",
        "apply": "Saving the routing to the KiCad board",
        "undo": "Putting back the board from before the Apply",
        "verify": "Checking the saved board with KiCad",
        "export": "Making the fabrication package",
    }
    # Every package has its hardware validation pending.
    UNTESTED = (
        "Build one board and test it. AutoPCB checks files, not hardware, so "
        "manifest.json has hardware_validation as pending."
    )
    STATUS = {
        "proposed": "The proposal is ready. Check the parts, then approve it.",
        "blocked": "The saved board is not ready for production yet.",
        "draft": "The draft package is ready.",
        "native_passed": "KiCad's checks pass on the saved board.",
    }

    def __init__(
        self,
        project: Path,
        cli: Path | None,
        python: Path | None,
        *,
        workspace: Path | None = None,
    ):
        """Build the window and select the project when a file was given.

        Inputs:
            project: KiCad file or folder to open.
            cli: KiCad CLI to pass to jobs, or None.
            python: KiCad Python to pass to jobs, or None.
            workspace: Workspace folder; the project's folder when None.
        """
        super().__init__()
        self.setWindowTitle("AutoPCB")
        self.setWindowIcon(QIcon(str(self.ICON)))
        self.resize(self.SIZE)
        # Without this, the wide layout would keep the window from turning narrow.
        self.setMinimumWidth(self.NARROWEST_PX)
        self.temp = tempfile.TemporaryDirectory(
            prefix="autopcb-desktop-", ignore_cleanup_errors=True
        )
        self.location = project.resolve()
        self.workspace = Workspace(
            workspace
            or (self.location if self.location.is_dir() else self.location.parent)
        )
        self.cli, self.python = cli, python
        self.run_id = self.reviewed = None
        self.parts_fixed = self.were_fixed = True
        self.cautions = self.ended = ""
        self.unrouted, self.offers = [], []
        self.package = None
        self.proposal_file = None
        self.proposal_id = None
        self.schematic_draft = None
        self.action = ""
        self.callbacks = {}
        self.partial, self.problem = b"", ""
        self.process = QProcess(self)
        self.process.finished.connect(self.finished)
        self.process.errorOccurred.connect(self.process_failed)
        self.process.readyReadStandardError.connect(self.engine_message)
        self.viewer = QProcess(self)
        self.viewer.finished.connect(self.preview_loaded)
        self.shown_opens = self.latest = None
        self.activity = self.round = ""
        self.running_time, self.noticed = QElapsedTimer(), QElapsedTimer()
        self.clock = QTimer(self, interval=1000)
        self.clock.timeout.connect(self.show_activity)
        self.sources = SavedFiles()
        self.watch = QTimer(self, interval=self.WATCH_MS)
        self.watch.timeout.connect(self.check_preview)
        self.cancelled = False
        # The window starts wide, with room for both drawings and no preview yet.
        self.narrow = self.previewed = self.preview_chosen = False
        root = QWidget()
        self.setCentralWidget(root)
        self.structure = structure = QVBoxLayout(root)
        structure.setContentsMargins(24, 14, 24, 14)
        structure.setSpacing(12)
        header = Reflow()
        logo = QWidget()
        named = QHBoxLayout(logo)
        named.setContentsMargins(0, 0, 0, 0)
        icon = QLabel()
        icon.setPixmap(self.windowIcon().pixmap(QSize(34, 34), self.devicePixelRatio()))
        named.addWidget(icon)
        self.title_label = QLabel("AutoPCB")
        self.title_label.setObjectName("title")
        named.addWidget(self.title_label)
        logo.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        header.addWidget(logo)
        # Also in a row that it has to itself, the name stays at the left.
        header.setAlignment(logo, Qt.AlignmentFlag.AlignLeft)
        self.project_label = QLabel(
            "Open a KiCad project, or describe a board on the Describe tab"
        )
        self.project_label.setObjectName("projectLabel")
        self.project_label.setWordWrap(True)
        # It takes what the row leaves over, and a row of its own when that is little.
        self.project_label.setMinimumWidth(140)
        self.project_label.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        header.addWidget(self.project_label)
        self.open_button = self.button(
            "Open KiCad project",
            self.open_project,
            header,
            keys="Ctrl+O",
        )
        self.places = Places(root)
        self.busy = QProgressBar(textVisible=False, maximum=0)
        kept = self.busy.sizePolicy()
        kept.setRetainSizeWhenHidden(True)
        self.busy.setSizePolicy(kept)
        self.busy.setAccessibleName("A job is running")
        self.busy.hide()
        # What a job does, and the button that ends it, stay in sight below the page.
        told = Reflow()
        self.failed = QLabel("!  Not done")
        self.failed.setObjectName("failed")
        self.failed.hide()
        told.addWidget(self.failed)
        self.status = StatusText()
        self.status.setText("Ready")
        self.status.setMinimumWidth(150)
        told.addWidget(self.status)
        self.cancel_button = self.button("Cancel job", self.cancel, told)
        self.cancel_button.setEnabled(False)
        # A window too low for them scrolls the header and the page together.
        sheet = QWidget()
        content = QVBoxLayout(sheet)
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(12)
        content.addLayout(header)
        content.addWidget(self.places.pages, 1)
        self.area = QScrollArea(widgetResizable=True)
        self.area.setFrameShape(QFrame.Shape.NoFrame)
        self.area.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.area.setWidget(sheet)
        self.body = body = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        column = QVBoxLayout()
        column.addWidget(self.area, 1)
        column.addWidget(self.busy)
        body.addWidget(self.places.bar)
        body.addLayout(column, 1)
        structure.addLayout(body, 1)
        self._place("Describe", PlaceIcons.pencil(), self._requirements())
        self._place("Proposal", PlaceIcons.parts(), self._design())
        self._place("Route", PlaceIcons.track(), self._route_tab())
        self._place("Verify", PlaceIcons.tick(), self._verify())
        self._place("Export", PlaceIcons.package(), self._export())
        column.addLayout(told)
        # Tab goes from the places over the header and the page to what stands below.
        before = self.cancel_button
        for button in self.places.buttons:
            self.setTabOrder(before, button)
            before = button
        tools = self.menuBar().addMenu("Tools")
        tools.addAction(
            "Write the routing policy without routing",
            lambda: self.start_on_project("configure-layout", self.policy_ready),
        )
        tools.addAction("Export toolchain diagnostics", self.diagnostics)
        self.kicad_button = KiCadButton(
            self.windowIcon(), self.workspace.root, self.cli, self.python
        )
        self.in_kicad = tools.addAction("Show an AutoPCB button in KiCad")
        self.in_kicad.setCheckable(True)
        self.in_kicad.setChecked(self.kicad_button.shown)
        self.in_kicad.triggered.connect(self.show_in_kicad)
        self.menuBar().addMenu("Help").addAction("About AutoPCB", self.about)
        self.places.changed.connect(lambda: self.area.verticalScrollBar().setValue(0))
        self.places.changed.connect(self.show_next_step)
        self.places.show_page(self.ROUTE)
        self.places.buttons[self.ROUTE].setFocus()
        if self.location.is_file():
            self.select_project(self.location)

    def _place(self, word: str, drawing, page: QWidget) -> None:
        """Add a main place with its icon, shown by its button or by Ctrl and its number.

        Inputs:
            word: Name of the place.
            drawing: Its icon, on a 24 by 24 grid.
            page: What the place shows.
        """
        button = self.places.add(page, word, drawing)
        index = len(self.places.buttons) - 1
        keys = QKeySequence(f"Ctrl+{index + 1}")
        button.setToolTip(self.named(word, keys))
        QShortcut(keys, self, lambda: self.places.show_page(index))

    def open(self) -> None:
        """Show the window, maximized on a screen that is too small for its normal size."""
        if self.SIZE.boundedTo(self.screen().availableSize()) == self.SIZE:
            self.showNormal()
        else:
            self.showMaximized()

    def resizeEvent(self, event) -> None:
        """Lay the window out for its new size."""
        super().resizeEvent(event)
        width = event.size().width()
        word = self.before_title.fontMetrics().horizontalAdvance(self.TITLE_WORD)
        beside = self.places.bar.widest() + 2 * word + self.BESIDE_PX
        self.arrange(width < max(self.NARROW_PX, beside))
        # The findings in three columns need a window about a hundred letters wide.
        self.stack_findings(width < 100 * self.fontMetrics().averageCharWidth())
        self.status.fit()

    def arrange(self, narrow: bool) -> None:
        """Lay the window out for a narrow or a wide screen.

        Inputs:
            narrow: Whether the places go to the bottom and one drawing shows at a
                time.
        """
        if narrow == self.narrow:
            return
        self.narrow = narrow
        across, down = (8, 8) if narrow else (24, 14)
        self.structure.setContentsMargins(across, down, across, down)
        # With large text a single word nearly fills a narrow window, so there the
        # pages and drawings get the whole width inside the window's own margin.
        stack = self.places.stack
        pages = [stack.itemAt(index).widget() for index in range(stack.count())]
        for part in (*pages, self.saved_panel, self.preview_panel):
            layout = part.layout()
            if narrow:
                margins = layout.contentsMargins()
                layout.setContentsMargins(0, margins.top(), 0, margins.bottom())
            else:
                layout.unsetContentsMargins()
        # The window's title says the name too, and the project needs the room.
        self.title_label.setVisible(not narrow)
        direction = QBoxLayout.Direction
        self.body.setDirection(
            direction.BottomToTop if narrow else direction.LeftToRight
        )
        self.places.lay(narrow)
        self.offer_cancel(self.cancel_button.isEnabled())
        # In a narrow window the drawing comes before the controls, to be in sight.
        self.route_box.removeWidget(self.route_controls)
        below = self.route_box.indexOf(self.split) + 1 if narrow else 0
        self.route_box.insertWidget(below, self.route_controls)
        self.order_route_keys()
        self.choose_drawing(self.preview_chosen)

    def order_route_keys(self) -> None:
        """Let the Tab key go over the Route tab as it reads: in a narrow window the
        drawing comes before the controls.
        """
        drawing = (*self.drawing_buttons, self.before, self.after)
        controls = (
            self.load_button,
            self.preview_button,
            self.resume,
            self.apply_button,
            self.move_parts,
            self.undo_button,
        )
        parts = drawing + controls if self.narrow else controls + drawing
        before = self.open_button
        for part in parts:
            self.setTabOrder(before, part)
            before = part

    def stack_findings(self, stacked: bool) -> None:
        """Write each finding in one column, or in a column for each part of it."""
        if stacked == self.rows.stacked:
            return
        self.rows.stacked = stacked
        header = self.findings.header()
        header.setHidden(stacked)
        for column in (1, 2):
            self.findings.setColumnHidden(column, stacked)
        mode = QHeaderView.ResizeMode
        header.setSectionResizeMode(
            0, mode.Stretch if stacked else mode.ResizeToContents
        )
        self.findings.doItemsLayout()

    def fit_findings(self) -> None:
        """Give rows of several lines their height again, after a column changed."""
        self.findings.doItemsLayout()

    def choose_drawing(self, preview: bool) -> None:
        """Choose the drawing that a narrow window shows, at the place of the other one.

        Inputs:
            preview: Whether it is the preview rather than the saved board.
        """
        changed = preview != self.preview_chosen
        self.preview_chosen = preview
        self.drawing_buttons[preview].setChecked(True)
        self.arrange_drawings()
        if changed and self.narrow:
            (self.before if preview else self.after).share()

    def arrange_drawings(self) -> None:
        """Show the saved board, beside it the preview when there is one, or in a
        narrow window the one of the two that was chosen.
        """
        self.switch.setVisible(self.narrow and self.previewed)
        second = self.previewed and (self.preview_chosen or not self.narrow)
        self.saved_panel.setVisible(not (self.narrow and second))
        self.preview_panel.setVisible(second)
        # Both drawings take their new widths first, so that they show the same place.
        self.split.refresh()

    def called(self) -> None:
        """Come to the front and, unless a job runs or a preview waits, load the board.

        The button in KiCad calls the window that already shows the board, which may
        have been saved anew since. An open dialog keeps the window as it is.
        """
        dialog = QApplication.activeModalWidget()
        if sys.platform == "linux" and not dialog:
            # GNOME brings a window to the front only when it appears.
            self.hide()
            self.show()
        self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.raise_()
        self.activateWindow()
        idle = self.process.state() == QProcess.ProcessState.NotRunning
        if idle and not self.reviewed and not dialog:
            self.start("inspect", self.show_saved)

    def show_in_kicad(self, wanted: bool) -> None:
        """Add the button to KiCad's PCB editor, or take it out."""
        failed = False
        try:
            if wanted:
                self.kicad_button.add()
                message = (
                    "Added. In KiCad, turn on Preferences > Plugins > Enable KiCad API, "
                    "then open the PCB editor again to see the button."
                )
            else:
                self.kicad_button.remove()
                message = "Removed. KiCad drops the button when it starts again."
        except OSError as error:
            message, failed = str(error), True
        self.in_kicad.setChecked(self.kicad_button.shown)
        self.say(message, failed=failed)

    @staticmethod
    def _panel(title: str, parent: QWidget | None) -> tuple[QWidget, QVBoxLayout]:
        """A titled panel and its vertical layout.

        Inputs:
            title: Section title.
            parent: Parent widget.
        """
        widget = QWidget(parent)
        layout = QVBoxLayout(widget)
        label = QLabel(title, wordWrap=True)
        label.setProperty("section", True)
        layout.addWidget(label)
        return widget, layout

    @staticmethod
    def named(text: str, keys: QKeySequence) -> str:
        """A tooltip that names the keys of a command as this system writes them."""
        return f"{text} ({keys.toString(QKeySequence.SequenceFormat.NativeText)})"

    def button(self, text, handler, layout, *, primary=False, keys=""):
        """Add a push button to a layout.

        Inputs:
            text: Button label.
            handler: Called when the button is clicked.
            layout: Layout that receives the button.
            primary: Whether the button is the tab's next step, which stands out.
            keys: Keys that press the button while it is on screen, such as ``Ctrl+O``.
        Outputs:
            The button.
        """
        button = Button(text)
        button.setProperty("primary", primary)
        if keys:
            button.setShortcut(QKeySequence(keys))
            button.setToolTip(self.named(text, button.shortcut()))
        button.clicked.connect(handler)
        layout.addWidget(button)
        return button

    @staticmethod
    def stand_out(button: QPushButton, primary: bool) -> None:
        """Mark a button as the next step, or no longer."""
        button.setProperty("primary", primary)
        button.style().unpolish(button)
        button.style().polish(button)

    def show_next_step(self) -> None:
        """Let one button stand out: that of the tab, or the one that opens a project."""
        opened = not self.location.is_dir()
        first = self.places.current > self.PROPOSAL
        self.stand_out(self.open_button, not opened and first)
        for button in (self.verify_button, self.checked_button):
            self.stand_out(button, opened)

    def offer_apply(self, ready: bool) -> None:
        """Allow applying a preview, and make that or a new preview the next step.

        Inputs:
            ready: Whether a preview is on screen that can be applied.
        """
        self.apply_button.setEnabled(ready)
        if ready:
            self.watch.start()
        else:
            self.watch.stop()
        self.stand_out(self.apply_button, ready)
        self.stand_out(self.preview_button, not ready)

    @staticmethod
    def moment(time: str) -> str:
        """An ISO 8601 time as date and time of day on this computer."""
        return f"{datetime.fromisoformat(time).astimezone():%Y-%m-%d %H:%M}"

    def offer_undo(self, step: dict | None) -> None:
        """Allow undoing the Apply that wrote the saved board, if one did.

        Inputs:
            step: ``undo`` of an inspect report.
        """
        self.undoable = step
        self.undo_button.setEnabled(bool(step))
        self.undo_button.setToolTip(
            "Puts back the board from before the Apply of "
            f"{self.moment(step['applied_at'])} and keeps a copy of the present one."
            if step
            else "There is no Apply to undo on this board."
        )

    def _requirements(self) -> QWidget:
        """Build the Describe tab: the requirements text and its three buttons."""
        page, box = self._panel("What should the board do?", self)
        self.requirements = QPlainTextEdit(tabChangesFocus=True)
        page.findChild(QLabel).setBuddy(self.requirements)
        self.requirements.setPlaceholderText(
            "Describe the circuit, supply voltage and layer count. Give exact board "
            "dimensions if required.\n\nThe offline catalog covers an I2C temperature "
            "sensor and a full-speed USB Type-B breakout. For any other circuit, draw "
            "the schematic in KiCad, place the parts, and open the project here."
        )
        box.addWidget(self.requirements, 1)
        self.unsaved = QLabel("Not yet saved to data/requirements.txt.", wordWrap=True)
        box.addWidget(self.unsaved)
        self.restore_requirements()
        buttons = Reflow()
        self.button("Fill in an example", self.fill_in_example, buttons)
        buttons.addStretch()
        self.button("Save requirements", self.save_requirements, buttons)
        self.button("Propose design", self.propose, buttons, primary=True)
        box.addLayout(buttons)
        return page

    def restore_requirements(self) -> None:
        """Show the saved requirements, or what was typed after them and not saved.

        Undo gives the saved text again.
        """
        self.requirements_file = RequirementsFile(self.workspace.requirements)
        self.draft = RequirementsDraft(
            self.requirements_file, self.workspace.requirements_draft
        )
        self.unkept = False
        self.keep_timer = QTimer(self, singleShot=True, interval=self.KEEP_MS)
        self.keep_timer.timeout.connect(self.keep_draft)
        saved = self._read_text(self.requirements_file)
        self.requirements.setPlainText(saved)
        kept = self._read_text(self.draft)
        if kept.strip() not in ("", saved.strip()):
            self.requirements.selectAll()
            self.requirements.insertPlainText(kept)
        self.requirements.textChanged.connect(self.requirements_changed)
        self.show_unsaved()

    def _read_text(self, source: RequirementsFile | RequirementsDraft) -> str:
        """What a requirements file or the draft holds, or nothing and why in the
        status, so that one that cannot be read does not hide the other.
        """
        try:
            return source.read()
        except (OSError, UnicodeError) as error:
            self.say(str(error), failed=True)
            return ""

    def requirements_changed(self) -> None:
        """Note that the text is to be kept, and whether the saved file has it."""
        self.unkept = True
        self.keep_timer.start()
        self.show_unsaved()

    def show_unsaved(self) -> None:
        """Say below the requirements when the saved file lacks what they say."""
        text = self.requirements.toPlainText()
        lacks = text != self.EXAMPLE and self.requirements_file.unsaved(text)
        self.unsaved.setVisible(lacks)

    def keep_draft(self) -> bool:
        """Keep what was typed in the draft, so that closing loses nothing.

        The example is not typed, so it leaves the draft as it is until it is saved.

        Outputs:
            Whether nothing would be lost now.
        """
        self.keep_timer.stop()
        text = self.requirements.toPlainText()
        example = text == self.EXAMPLE and self.requirements_file.unsaved(text)
        if not self.unkept or example:
            return True
        try:
            self.draft.keep(text)
        except OSError as error:
            self.notice(f"Could not keep your text: {error}", failed=True)
            return False
        self.unkept = False
        return True

    def _design(self) -> QWidget:
        """Build the Proposal tab: its text and the draft and create buttons."""
        page, box = self._panel("Proposed parts and connections", self)
        self.proposal = QPlainTextEdit(readOnly=True)
        page.findChild(QLabel).setBuddy(self.proposal)
        self.proposal.setPlaceholderText(
            "Describe a board on the Describe tab. The proposed parts appear here."
        )
        box.addWidget(self.proposal, 1)
        buttons = Reflow()
        buttons.addStretch()
        self.draft_button = self.button(
            "Open schematic draft in KiCad", self.open_draft, buttons
        )
        self.draft_button.setEnabled(False)
        self.create_button = self.button(
            "Approve and create KiCad project", self.create, buttons, primary=True
        )
        self.create_button.setEnabled(False)
        box.addLayout(buttons)
        return page

    def _route_tab(self) -> QWidget:
        """Build the Route tab: preview controls above the saved and preview boards."""
        page = QWidget(self)
        self.route_box = box = QVBoxLayout(page)
        self.route_controls = QWidget()
        controls = QVBoxLayout(self.route_controls)
        controls.setContentsMargins(0, 0, 0, 0)
        bar = Reflow()
        self.load_button = self.button(
            "Load saved board",
            lambda: self.start_on_project("inspect", self.show_saved),
            bar,
            keys="F5",
        )
        self.move_parts = CheckBox("Let routing move parts, also locked ones")
        self.move_parts.setToolTip(
            "The placement setting of the routing policy can keep locked parts, "
            "through-hole parts or a board side in place."
        )
        bar.addStretch()
        self.preview_button = self.button(
            "Preview routing", self.preview_route, bar, keys="Ctrl+R"
        )
        self.resume = self.button("Resume preview", self.resume_preview, bar)
        self.apply_button = self.button("Apply preview", self.apply_preview, bar)
        self.preview_button.setToolTip(
            f"{self.preview_button.toolTip()}: routes a private copy of the board. "
            "The saved board stays as it is until you apply the preview."
        )
        self.resume.setEnabled(False)
        self.offer_apply(False)
        self.preview_button.setEnabled(False)
        controls.addLayout(bar)
        below = Reflow()
        below.addWidget(self.move_parts)
        below.addStretch()
        self.undo_button = self.button("Undo apply", self.undo_apply, below)
        self.offer_undo(None)
        controls.addLayout(below)
        box.addWidget(self.route_controls)
        box.addWidget(self._drawing_switch())
        self.split = split = QSplitter()
        self.saved_panel, a = self._panel("Saved", self)
        self.preview_panel, b = self._panel("Preview", self)
        self.before_title = self.saved_panel.findChild(QLabel)
        self.after_title = self.preview_panel.findChild(QLabel)
        self.before = BoardView("Open a KiCad project to see its saved board here.")
        # Its half of the area appears with a board to draw.
        self.after = BoardView("")
        self.preview_panel.hide()
        self.before_title.setBuddy(self.before)
        self.after_title.setBuddy(self.after)
        self.before.link(self.after)
        a.addWidget(self.before, 1)
        b.addWidget(self.after, 1)
        split.addWidget(self.saved_panel)
        split.addWidget(self.preview_panel)
        # Equal shares; without them the longer title gets the wider board.
        split.setSizes([1000, 1000])
        split.setMinimumHeight(260)
        box.addWidget(split, 1)
        copper = BoardColors.copper
        dots = " &nbsp; ".join(
            f'<span style="color:{color}">●</span>&nbsp;{name.replace(" ", "&nbsp;")}'
            for color, name in (
                (copper("F.Cu"), "Front tracks"),
                (copper("B.Cu"), "Back tracks"),
                (copper("In1.Cu"), "Inner tracks"),
                (BoardColors.PAD, "Pads and vias"),
                (BoardColors.OPEN, "Still open"),
            )
        )
        self.legend = QLabel(
            f"{dots} &nbsp; · &nbsp; Copper fills hidden &nbsp; · &nbsp; Scroll to zoom "
            "or press + and −, double-click or press Home to see the whole board"
        )
        self.legend.setStyleSheet(
            f"background: {BoardColors.HOLE}; color: {BoardColors.LABEL}; "
            "padding: 4px 8px;"
        )
        self.legend.setWordWrap(True)
        box.addWidget(self.legend)
        return page

    def _drawing_switch(self) -> QWidget:
        """Build the buttons of a narrow window that choose the drawing on screen."""
        self.switch = QWidget()
        row = Reflow(self.switch)
        self.drawing_buttons = tuple(
            self.button(name, lambda _=False, p=preview: self.choose_drawing(p), row)
            for preview, name in enumerate(("Saved", "Preview"))
        )
        for button in self.drawing_buttons:
            button.setCheckable(True)
            button.setAutoExclusive(True)
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.switch.hide()
        return self.switch

    def _verify(self) -> QWidget:
        """Build the Verify tab: the verification button and a tree of findings."""
        page = QWidget(self)
        box = QVBoxLayout(page)
        bar = Reflow()
        self.last_check = LastCheck(self.CHECKS)
        self.verdict = QLabel(self.last_check())
        self.verdict.setWordWrap(True)
        self.verdict.setProperty("section", True)
        self.verdict.setMinimumWidth(200)
        self.verdict.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        bar.addWidget(self.verdict)
        self.verify_button = self.button(
            "Run independent verification",
            lambda: self.start_on_project("verify", self.findings_ready),
            bar,
        )
        box.addLayout(bar)
        self.findings = QTreeWidget()
        self.findings.setMinimumHeight(200)
        self.rows = FindingRows(self.findings)
        self.findings.setItemDelegate(self.rows)
        # A long finding takes more lines, which the colours of the rows tell apart.
        self.findings.setWordWrap(True)
        self.findings.setAlternatingRowColors(True)
        # The arrow that opens a row is as wide as the indentation.
        self.findings.setIndentation(Touch.SIDE)
        self.verdict.setBuddy(self.findings)
        self.findings.setHeaderLabels(("Check", "Finding", "Location"))
        header = self.findings.header()
        header.sectionResized.connect(self.fit_findings)
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.findings.itemActivated.connect(self.finding_selected)
        self.findings.itemClicked.connect(self.finding_selected)
        box.addWidget(self.findings, 1)
        box.addWidget(
            QLabel(
                "A checked package also needs a person's review of the circuit.",
                wordWrap=True,
            )
        )
        guide = Reflow()
        self.guide = self.button(
            "Open the guide for that review",
            lambda: QDesktopServices.openUrl(QUrl(self.GUIDE)),
            guide,
        )
        self.guide.setProperty("link", True)
        box.addLayout(guide)
        return page

    def _export(self) -> QWidget:
        """Build the Export tab: the package buttons and what the last package has."""
        page, box = self._panel("Fabrication and assembly package", self)
        bar = Reflow()
        self.package_button = self.button(
            "Open package folder",
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(self.package)),
            bar,
        )
        self.package_button.setEnabled(False)
        bar.addStretch()
        self.button("Export draft package", lambda: self.export(True), bar)
        self.checked_button = self.button(
            "Export checked package", lambda: self.export(False), bar
        )
        box.addLayout(bar)
        self.exports = QPlainTextEdit(readOnly=True)
        page.findChild(QLabel).setBuddy(self.exports)
        self.exports.setPlaceholderText(
            "A draft package can be made at any time and lists what still blocks "
            "production. A checked package needs passing checks and an electrical review."
        )
        box.addWidget(self.exports, 1)
        return page

    def start_on_project(self, action, callback, *options) -> None:
        """Run an action on the open project, or ask for a project without one.

        A window that was started on the folder of a project works with that.

        Inputs:
            action, callback, options: as for ``start``.
        """
        if self.location.is_dir() and not ProjectPaths.entries(self.location):
            self.say("Open a KiCad project first.", failed=True)
        else:
            self.start(action, callback, *options)

    def start(self, action, callback=None, *options):
        """Run one CLI action as a child process.

        Inputs:
            action: ``autopcb`` subcommand to run.
            callback: Called with the JSON report when the job ends with a result.
            options: Arguments placed after the subcommand.
        Outputs:
            True when the job started. False when another job is still running.
        """
        if self.process.state() != QProcess.ProcessState.NotRunning:
            self.notice("The current job is still running.")
            return False
        self.action = action
        self.noticed.invalidate()
        self.cancelled, self.latest = False, None
        self.callbacks[action] = callback
        self.partial, self.problem = b"", ""
        self.activity, self.round = self.ACTIVITIES[action] + "…", ""
        self.running_time.start()
        self.clock.start()
        self.show_activity()
        self.busy.show()
        if action == "inspect":
            self.before.tell("The saved board appears here once it is loaded.")
        elif action == "verify":
            self.verdict.setText(self.last_check(running=True))
        self.offer_cancel(action in self.CANCELLABLE)
        self.open_button.setEnabled(False)
        self._launch(self.process, action, *options)
        return True

    def _launch(self, process: QProcess, action: str, *options) -> None:
        """Start a CLI action in a process.

        Inputs:
            process: Idle process to start.
            action: ``autopcb`` subcommand to run.
            options: Arguments placed after the subcommand.
        """
        arguments = [
            "--workspace",
            str(self.workspace.root),
            "--project",
            str(self.location),
        ]
        if self.cli:
            arguments.extend(("--kicad-cli", str(self.cli)))
        if self.python:
            arguments.extend(("--kicad-python", str(self.python)))
        runtime = QProcessEnvironment.systemEnvironment()
        runtime.insert("PYTHONPATH", str(Path(__file__).resolve().parents[1]))
        runtime.insert("PYTHONDONTWRITEBYTECODE", "1")
        # A job that Windows ends by force cannot delete its own temporary files.
        runtime.insert(CACHE_ENV, tempfile.gettempdir())
        for name in ("TMPDIR", "TEMP", "TMP"):
            runtime.insert(name, self.temp.name)
        process.setProcessEnvironment(runtime)
        program, *invocation = own_command()
        if Path(program).stem == "AutoPCBw":
            # Without a console to share, every KiCad command would open its own.
            program = str(Path(program).with_stem("AutoPCB"))
        process.start(program, [*invocation, *arguments, action, *map(str, options)])

    def say(self, text: str, *, failed: bool = False) -> None:
        """Show a message in the status line, with a sign when something was not done."""
        self.status.setText(text)
        self.failed.setVisible(failed)

    def notice(self, text: str, *, failed: bool = False) -> None:
        """Show a message while a job runs, for long enough to read it."""
        self.say(text, failed=failed)
        self.noticed.start()

    def show_activity(self) -> None:
        """Show what the running job does and for how long it has run."""
        if self.noticed.isValid() and not self.noticed.hasExpired(self.NOTICE_MS):
            return
        minutes, seconds = divmod(self.running_time.elapsed() // 1000, 60)
        text = f"{self.activity}   {minutes}:{seconds:02d}"
        if self.action == "route":
            text += "   Cancel keeps the best board so far."
        self.say(text)

    def offer_cancel(self, offered: bool) -> None:
        """Allow cancelling the job. A narrow window gives the button room only then."""
        self.cancel_button.setEnabled(offered)
        self.cancel_button.setVisible(offered or not self.narrow)

    def _idle(self) -> None:
        """Show that no job runs."""
        self.clock.stop()
        self.busy.hide()
        self.verdict.setText(self.last_check())
        self.offer_cancel(False)
        self.open_button.setEnabled(True)
        if sys.platform != "win32":
            self.viewer.terminate()

    def process_failed(self, error):
        """Report a job that could not start and allow opening a project again."""
        if error == QProcess.ProcessError.FailedToStart:
            self._idle()
            self.stopped(self.process.errorString())

    def engine_message(self):
        """Show what the job reports while it runs, up to 280 characters.

        The router reports records. Any other line is shown as it is.
        """
        self.partial += bytes(self.process.readAllStandardError())
        *lines, self.partial = self.partial.split(b"\n")
        for line in lines:
            try:
                record = json.loads(line)
            except ValueError:
                record = None
            if not isinstance(record, dict):
                text = line.decode("utf-8", "replace").strip()
                self.problem = text or self.problem
                record = {"message": text}
            if "preview_opens" in record:
                # A record without a number ends its round; what follows may be another.
                number, last = record.get("round"), record.get("last_round")
                self.round = f"Routing round {number}" if number else ""
                if last:
                    self.round += f" of at most {last}"
                self.activity = self.round or self.activity
                self.routed(record)
            elif message := record.get("message"):
                if record.get("event") == "step" and self.round:
                    message = f"{self.round} · {message}"
                self.activity = message[:280]
        self.show_activity()

    def routed(self, record: dict) -> None:
        """Draw the board of a running routing preview when it got better.

        Inputs:
            record: ``search`` or ``round`` record of the router.
        """
        opens = record["preview_opens"]
        idle = self.viewer.state() == QProcess.ProcessState.NotRunning
        if opens != self.shown_opens and idle:
            self.shown_opens = opens
            self._launch(self.viewer, "compare", record["run_id"])
        self.latest = record

    def preview_loaded(self, code, _exit_status) -> None:
        """Draw the board that a running preview has reached.

        Inputs:
            code: Exit code of the compare job.
            _exit_status: Qt exit status; unused.
        """
        output = bytes(self.viewer.readAllStandardOutput())
        if code or not self.latest or not self.clock.isActive():
            return
        result = json.loads(output)
        if result["run_id"] != self.latest["run_id"]:
            return
        before, after = result["before"], result["after"]
        if before["tracks"] == after["tracks"]:
            # Nothing is routed yet, so the saved board has the same open connections.
            self.unrouted = after["open"]
            self.before.show_board({**before, "open": self.unrouted})
        self.show_preview(after)
        self.after_title.setText(
            f"Preview · {self.count(self.shown_opens)} of {self.latest['saved_opens']} "
            "so far"
        )
        self.routed(self.latest)

    @staticmethod
    def count(opens: int) -> str:
        """A number of open connections in words."""
        return f"{opens} open connection" + ("" if opens == 1 else "s")

    def cancel(self):
        """Stop the running job, with its child processes on Windows; the saved design stays intact."""
        pid = self.process.processId()
        self.cancelled = True
        if pid and sys.platform == "win32":
            subprocess.Popen(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        else:
            self.process.terminate()

    def finished(self, code, _exit_status):
        """Read a finished job's report, show its summary and pass it to the callback.

        Inputs:
            code: Exit code of the job.
            _exit_status: Qt exit status; unused.
        """
        raw = bytes(self.process.readAllStandardOutput()).decode("utf-8", "replace")
        raw = raw.replace(ElectricalReview.MISSING, self.REVIEW)
        self.engine_message()
        error = self.partial.decode("utf-8", "replace").strip() or self.problem
        self._idle()
        if self.cancelled:
            self.stopped(self.CANCELLED)
            return
        try:
            result = json.loads(raw)
        except ValueError:
            self.stopped(error or "The job ended without a result. Run it again.")
            return
        status = result.get("status", "Result available")
        summary = result.get("error") or self.STATUS.get(
            status, status.replace("_", " ").capitalize()
        )
        self.say(summary)
        callback = self.callbacks.get(self.action)
        if callback and (
            not code
            or "native" in result
            or "unresolved" in result
            or "run_id" in result
        ):
            callback(result)
        else:
            self.stopped(summary)

    def stopped(self, why: str) -> None:
        """Say why a job ended early, and offer the best routing preview there is.

        The best board of a stopped routing job is kept like that of a finished one. One
        that cannot be shown, since the design has changed, gives way to the next.

        Inputs:
            why: What ended the job, for the status line.
        """
        if self.action == "route":
            self.ended, self.offers = why, [self.reviewed] if self.reviewed else []
            if run := self.latest:
                self.run_id = run["run_id"]
                self.resume.setEnabled(True)
                saved, preview = run["saved_opens"], run["preview_opens"]
                if preview < saved:
                    self.offers.insert(0, (self.run_id, saved, preview))
            else:  # Resume still offers the run before.
                self.parts_fixed = self.were_fixed
            self.offers.sort(key=lambda offer: offer[2])
            self.reviewed = None
        elif self.cancelled:
            self.offers = []
        elif self.action == "compare" and self.ended:
            why = self.ended
        elif self.action == "export":
            self.show_package(None, why)
        if self.action == "inspect":
            self.before.tell(why)
        self.say(why, failed=why != self.CANCELLED)
        if self.offers and self.action in ("route", "compare"):
            offer = self.offers.pop(0)
            more_to_try = True if offer[0] == self.run_id else None
            outcome = RunOutcome(*offer[1:], more_to_try, self.parts_fixed)()
            self.review(offer, f"{self.ended} {outcome}")
        elif self.action in ("route", "compare"):
            # A board that a run drew and that cannot be applied is no preview.
            self.show_preview({})
            self.after_title.setText("Preview")

    def open_project(self):
        """Ask for a KiCad project, board or schematic and select it.

        The dialog starts in the home folder instead of a per-user workspace, which is
        hidden, while that holds no project.
        """
        start = self.location
        hidden = start.is_relative_to(UserData()().resolve())
        if hidden and not self.workspace.entries():
            start = Path.home()
        target, _ = QFileDialog.getOpenFileName(
            self,
            "Open a KiCad project, board, or schematic",
            str(start),
            "KiCad files (*.kicad_pro *.kicad_pcb *.kicad_sch)",
        )
        if target:
            self.select_project(Path(target))

    def select_project(self, target: Path, loaded=None):
        """Select a project, clear the views and load its saved board.

        Inputs:
            target: KiCad file of the project.
            loaded: Called with the inspect report instead of ``show_saved``.
        """
        self.location = target.resolve()
        self.show_next_step()
        self.preview_button.setEnabled(False)
        self.project_label.setText(self.breakable(self.location.name))
        self.run_id = self.reviewed = None
        self.offer_apply(False)
        self.offer_undo(None)
        self.resume.setEnabled(False)
        self.findings.clear()
        self.last_check = LastCheck(self.CHECKS)
        self.verdict.setText(self.last_check())
        self.show_package(None, "")
        self.unrouted = []
        self.before_title.setText("Saved")
        self.after_title.setText("Preview")
        self.before.show_board({})
        self.show_preview({})
        self.places.show_page(self.ROUTE)
        self.start("inspect", loaded or self.show_saved)
        self.selected.emit(self.location)

    def show_saved(self, result, said="", gone=""):
        """Show the saved board and its size, and say whether it can be routed.

        Inputs:
            result: Inspect report.
            said: What to say instead, after a job that replaced the board or a change
                that took the preview away.
            gone: With such a change, what to say before naming an earlier preview that
                fits the files now.
        """
        geometry = result["geometry"]
        self.unrouted = []
        self.last_check.loaded = result["inputs"]
        self.verdict.setText(self.last_check())
        opens = self.count(geometry["open_connections"])
        self.before_title.setText(f"Saved · {opens}")
        named = filter(
            None, (self.breakable(self.location.name), BoardFrame.size(geometry))
        )
        self.project_label.setText("   ·   ".join(named))
        self.before.tell("The saved board has nothing to show yet.")
        self.before.show_board(geometry)
        self.preview_button.setEnabled(result["schematic"])
        self.offer_undo(result.get("undo"))
        if not result["schematic"]:
            name = self.location.with_suffix(".kicad_sch").name
            text = (
                f"This project has no schematic {name}, which routing needs. Save it in "
                "KiCad under the name of the board, then load the board again."
            )
        elif geometry["older_format"]:
            text = (
                "An older KiCad saved this board. Open it in KiCad's PCB editor, save it "
                "once, then load it again."
            )
        else:
            text = f"The saved board is loaded. It has {opens}."
        # Windows tells only by trying whether a folder takes a new file.
        protected = ""
        if not QTemporaryFile(str(self.location.with_name(".autopcb-XXXXXX"))).open():
            # To AutoPCB a copy is another project, without the Apply to undo here.
            advice = (
                "Make the folder writable: a copy of the project has no Apply to undo."
                if self.undoable
                else "Copy the project to a folder of your own and open the copy."
            )
            protected = (
                f"Its folder is write-protected, so AutoPCB cannot save there. {advice}"
            )
        self.say(said or f"{text} {protected}".strip())
        if (kept := result.get("kept_preview")) and not self.reviewed:
            self.parts_fixed = kept["keep_placement"]
            ended = self.moment(kept["ended_at"])
            earlier = f"An earlier run left this preview on {ended}."
            if gone:
                note = f"{gone} {earlier}"
            else:
                note = f"{said} The preview is still there." if said else earlier
            self.route_ready(kept, f"{note} {protected}".strip())

    @staticmethod
    def breakable(name: str) -> str:
        """A file name that a label can break also after an underscore, a dot or eight
        other characters, so that a long one is not cut off.
        """
        return re.sub(r"[_.]|[^_.\s]{8}(?=[^_.\s])", "\\g<0>\u200b", name)

    @staticmethod
    def open_connections(before: int, after: int) -> str:
        """Describe how many connections a preview or a save leaves open."""
        return f"Open connections: {before} before, {after} after."

    def fill_in_example(self):
        """Replace the requirements with an example, which Undo takes back."""
        self.requirements.selectAll()
        self.requirements.insertPlainText(self.EXAMPLE)

    def _may_save(self, title: str, text: str) -> bool:
        """Ask before a file is replaced, with buttons that name what they do."""
        button = QMessageBox.StandardButton
        choice = QMessageBox.question(self, title, text, button.Save | button.Cancel)
        return choice == button.Save

    def _may_route(self) -> bool:
        """Ask before routing a board that is open in a KiCad which does not answer.

        AutoPCB cannot see what is not saved there, and Apply will refuse the preview.
        """
        board = self.location.with_suffix(".kicad_pcb")
        lock = board.with_name(f"~{board.name}.lck")
        if not lock.exists():
            return True
        said = self.status.text()
        self.say("Asking KiCad whether it has the board open…")
        self.status.repaint()
        answers = OpenBoards(self.EDITOR_ANSWERS_S)(board)
        self.say(said)
        if answers:
            return True
        box = QMessageBox(self)
        box.setWindowTitle("The board is open in KiCad")
        box.setText(
            "KiCad has this board open and does not answer AutoPCB. AutoPCB routes the "
            "saved file, so save your changes in KiCad first."
        )
        box.setInformativeText(
            "Saving the board again after that makes the preview unusable. To apply the "
            "preview, close the PCB editor, or turn on Preferences > Plugins > Enable "
            f"KiCad API there. If KiCad is not running, delete {lock}."
        )
        go_on = box.addButton("Route anyway", QMessageBox.ButtonRole.AcceptRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        return box.clickedButton() is go_on

    def save_requirements(self):
        """Save the requirements text to the workspace, asking before it replaces a file."""
        target = self.workspace.requirements
        question = "Replace saved requirements?"
        if not target.exists() or self._may_save(question, str(target)):
            self._write_requirements()

    def _write_requirements(self) -> bool:
        """Write the requirements to their file, and tell whether that worked."""
        try:
            self.requirements_file.save(self.requirements.toPlainText())
        except OSError as error:
            self.notice(str(error), failed=True)
            return False
        self.requirements_changed()
        self.keep_draft()
        self.notice("Saved to data/requirements.txt.")
        return True

    def _may_discard(self) -> bool:
        """Offer to save requirements that could not be kept; False to stay open."""
        text = self.requirements.toPlainText()
        if text == self.EXAMPLE or not self.requirements_file.unsaved(text):
            return True
        button = QMessageBox.StandardButton
        choice = QMessageBox.question(
            self,
            "Requirements not saved",
            "Save the requirements?",
            button.Save | button.Discard | button.Cancel,
        )
        if choice == button.Save:
            return self._write_requirements()
        return choice == button.Discard

    def propose(self):
        """Run the propose job on the requirements text.

        The proposal and a schematic draft are written to temporary files.
        """
        if not self.requirements.toPlainText().strip():
            self.say(
                "Describe your board first, or press Fill in an example.", failed=True
            )
            return
        base = Path(self.temp.name)
        identifier = uuid4().hex
        text = base / f"{identifier}.txt"
        proposal = base / f"{identifier}.json"
        text.write_text(self.requirements.toPlainText(), encoding="utf-8")
        draft = base / f"{identifier}.kicad_sch"
        if self.start(
            "propose",
            self.proposal_ready,
            text,
            "--output",
            proposal,
            "--schematic-draft",
            draft,
        ):
            self.proposal_file = proposal
            self.schematic_draft = draft
            self.create_button.setEnabled(False)
            self.draft_button.setEnabled(False)

    def open_draft(self):
        """Open the schematic draft in the system's handler for KiCad files."""
        if self.schematic_draft and self.schematic_draft.is_file():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.schematic_draft)))

    def proposal_ready(self, result):
        """Show a proposal in the Proposal tab.

        Inputs:
            result: Proposal report. Creating a project is enabled for a proposed design
                and opening the draft when the draft file exists.
        """
        parts = [
            f"{ref}  {item['manufacturer']} {item['mpn']}  ({item['value']})\n"
            f"    {', '.join(str(key) + ' → ' + (value or 'NC') for key, value in item['nets'].items())}\n"
            f"    {item['source']}"
            for ref, item in result.get("components", {}).items()
        ]
        size = result.get("size_mm")
        outline = []
        if size:
            width, height = size
            if compact := result.get("compact_outline"):
                min_width, min_height = compact["minimum_mm"]
                outline.append(
                    f"Flexible outline. Placement minimizes area between {min_width:g} × {min_height:g} mm "
                    f"and {width:g} × {height:g} mm."
                )
            else:
                outline.append(f"Fixed outline. {width:g} × {height:g} mm.")
        self.proposal.setPlainText(
            "\n\n".join(
                [
                    result.get("description", "Requirements review"),
                    *outline,
                    *parts,
                    *result.get("assumptions", []),
                    *result.get("unresolved", []),
                ]
            )
        )
        self.proposal_id = result.get("proposal_id")
        self.create_button.setEnabled(result["status"] == "proposed")
        self.draft_button.setEnabled(
            result["status"] == "proposed" and self.schematic_draft.is_file()
        )
        if result["status"] != "proposed":
            self.say(
                "The requirements leave open questions, listed at the end. Answer them "
                "on the Describe tab and propose again."
            )
        self.places.show_page(self.PROPOSAL)

    def create(self):
        """Ask for a project name and create the approved proposal as a KiCad project."""
        dialog = QInputDialog(self)
        dialog.setWindowTitle("Name the new KiCad project")
        dialog.setLabelText("Project name")
        dialog.setOkButtonText("Create project")
        ok = dialog.findChild(QDialogButtonBox).button(
            QDialogButtonBox.StandardButton.Ok
        )
        ok.setEnabled(False)
        dialog.textValueChanged.connect(lambda text: ok.setEnabled(bool(text.strip())))
        accepted, name = dialog.exec(), dialog.textValue().strip()
        if accepted and self.proposal_file is not None and self.proposal_id:
            self.start(
                "create",
                self.created,
                self.proposal_file,
                "--approve",
                self.proposal_id,
                "--name",
                name,
            )

    def created(self, result):
        """Open the new project and tell its folder.

        Inputs:
            result: design_build report.
        """
        project = Path(result["project"])

        def loaded(inspected):
            """Show the new board and say where its files are."""
            self.show_saved(inspected)
            self.say(f"{self.status.text()} Its KiCad project is in {project.parent}.")

        self.select_project(project, loaded)

    def preview_route(self):
        """Run a new routing preview."""
        self.route()

    def resume_preview(self):
        """Resume the last routing preview, which keeps its parts where they are if it did."""
        if not self.run_id:
            return
        fixed = self.parts_fixed
        started = self.route("--resume", self.run_id)
        if started and fixed and self.move_parts.isChecked():
            self.parts_fixed = True
            self.notice(
                "Resume keeps the parts in place. To let them move, press Preview routing."
            )

    def route(self, *options) -> bool:
        """Run a routing job, letting it move parts when that box is ticked.

        Its boards replace the preview on screen, so that one can no longer be applied.

        Inputs:
            options: Further arguments of the job.
        Outputs:
            Whether the job started.
        """
        if not self._may_route():
            return False
        if self.move_parts.isChecked():
            options = (*options, "--allow-placement")
        started = self.start("route", self.route_ready, *options)
        if started:
            self.offer_apply(False)
            self.shown_opens = None
            self.were_fixed = self.parts_fixed
            self.parts_fixed = not self.move_parts.isChecked()
        return started

    def route_ready(self, result, note=""):
        """Handle a routing preview report.

        Inputs:
            result: Report of the preview, or the ``kept_preview`` of an inspect report. A
                preview with fewer opens than the saved board is compared with it. The
                status says how the run ended.
            note: What to say before the outcome.
        """
        self.run_id = result["run_id"]
        self.cautions = self.ended = ""
        self.offers = []
        before, after = (
            result.get("saved_board_opens"),
            result.get("best_preview_opens"),
        )
        self.resume.setEnabled(result["status"] != "preview_zero_opens")
        failure = result.get("failure", "")
        if not isinstance(before, int) or not isinstance(after, int):
            self.say(
                failure or self.why_open(result) or "The board could not be read.",
                failed=True,
            )
            return
        more_to_try = {"paused": True, "stalled": False}.get(result["status"])
        outcome = RunOutcome(before, after, more_to_try, self.parts_fixed)()
        if after < before:
            told = " ".join(filter(None, (note, outcome, failure)))
            self.review((self.run_id, before, after), told)
            return
        self.reviewed = None
        self.show_preview({})
        self.show_counts(before, after)
        self.say(f"{outcome} {failure or self.why_open(result)}".strip())

    def show_preview(self, board: dict) -> None:
        """Draw the preview, or without one give its area to the saved board. A new
        preview is the drawing that a narrow window shows.

        Inputs:
            board: Geometry of the preview, or an empty record.
        """
        new = bool(board) and not self.previewed
        self.previewed = bool(board)
        if new:
            self.choose_drawing(True)
        else:
            self.arrange_drawings()
        self.after.show_board(board)

    def show_counts(self, before: int, after: int) -> None:
        """Name the open connections of the saved board and the preview above them."""
        self.before_title.setText(f"Saved · {self.count(before)}")
        self.after_title.setText(f"Preview · {self.count(after)}")

    def review(self, preview: tuple[str, int, int], note: str) -> None:
        """Draw a preview beside the saved board, so that it can be applied.

        Inputs:
            preview: ID of its routing run and the open connections of the saved board
                and the preview.
            note: How the run ended.
        """
        sources = SavedFiles(self.preview_files())
        if self.start(
            "compare",
            lambda comparison: self.comparison_ready(comparison, preview, note),
            preview[0],
        ):
            self.sources = sources

    def preview_files(self) -> list[Path]:
        """The saved files that a preview is made from, and the places where a run
        would read one that is not there yet: custom rules, the routing policy, the
        project profile, library tables and the engineering inputs.
        """
        paths = ProjectPaths(self.location)
        storage = self.workspace.storage(paths.entry)
        legacy = storage.legacy
        files = [
            *paths.sources,
            *(paths.root / name for name in (PROFILE_NAME, *LIBRARY_TABLES)),
            *(f / "autopcb.json" for f in (storage.config, legacy / "config")),
            *(
                folder / name
                for folder in (storage.data, legacy / "data", legacy / "design")
                for name in EVIDENCE
            ),
        ]
        try:
            files.extend(paths.audit_inputs())
        except (OSError, ValueError):
            # The compare job says what is wrong with such a project.
            pass
        return files

    def check_preview(self) -> bool:
        """Take back the offer to apply a preview whose saved files have changed.

        Nothing is looked at while a job runs, which may write them, or a dialog is
        open.

        Outputs:
            Whether no change was found.
        """
        busy = self.process.state() != QProcess.ProcessState.NotRunning
        if not self.apply_button.isEnabled() or busy:
            return True
        if QApplication.activeModalWidget() or not (changed := self.sources.changed()):
            return True
        told = (
            f"{changed.name} changed after this preview was made, so it cannot be "
            "applied. Press Preview routing for a new one."
        )
        gone = f"{changed.name} changed, so the preview on screen was taken away."
        self.reviewed, self.offers = None, []
        self.offer_apply(False)
        self.resume.setEnabled(False)
        self.show_preview({})
        self.after_title.setText("Preview")
        self.start("inspect", lambda inspected: self.show_saved(inspected, told, gone))
        self.notice(told)
        return False

    def comparison_ready(self, result, preview: tuple[str, int, int], note: str):
        """Show the saved and previewed boards and allow applying the preview.

        Inputs:
            result: Comparison report with the geometry before and after.
            preview, note: as for ``review``.
        """
        self.reviewed = preview
        self.show_counts(*preview[1:])
        drawn = self.pairs("Pairs drawn side by side", result["pairs_side_by_side"])
        self.before.show_board({**result["before"], "open": self.unrouted})
        self.show_preview(result["after"])
        self.offer_apply(True)
        self.cautions = " ".join(
            filter(
                None,
                (
                    self.moved_parts(result["moved_parts"]),
                    self.pairs(
                        "Pairs drawn as ordinary tracks", result["pairs_as_tracks"]
                    ),
                    self.left_to_kicad(result["rules_left_to_kicad"]),
                ),
            )
        )
        checked = self.board_check(result["measured"])
        self.say(
            " ".join(
                filter(
                    None, (note, self.why_open(result), checked, drawn, self.cautions)
                )
            )
        )

    @classmethod
    def why_open(cls, report: dict) -> str:
        """The reasons why nets stay open and the notes on the policy, or nothing.

        Inputs:
            report: Routing or comparison report. Each open pair has a reason of its own,
                which would hide those of other nets, so the pairs come last.
        """
        reasons = sorted(
            set(report.get("blocked_nets", {}).values()),
            key=lambda reason: (reason.startswith("differential pair "), reason),
        )
        texts = [*report.get("policy_notes", ())]
        if reasons:
            texts.insert(0, "Why connections stay open: " + cls.listed(reasons, "; "))
        return " ".join(f"{text}." for text in texts)

    @staticmethod
    def board_check(measured: dict) -> str:
        """What KiCad's board check found before and after routing, or an empty text.

        Inputs:
            measured: ``measured`` of a comparison report. It has no findings while the
                first round of the run goes on.
        """
        if "errors" not in measured:
            return ""
        counts = "; ".join(
            f"{before} {name} before, {after} after"
            for name in ("errors", "warnings")
            for before, after in [measured[name]]
        )
        return f"KiCad's board check, apart from open connections: {counts}."

    @staticmethod
    def moved_parts(parts: list) -> str:
        """A sentence that names the parts a preview moves, or nothing without any.

        Inputs:
            parts: ``moved_parts`` of a comparison report.
        """
        names = ", ".join(
            part["ref"] + (" (locked in KiCad)" if part["locked"] else "")
            for part in parts
        )
        return f"Parts moved: {names}." if parts else ""

    @staticmethod
    def listed(items: list[str], between: str) -> str:
        """The first three items and the number of the others.

        Inputs:
            items: What to name.
            between: Text between two items.
        """
        more = f" and {len(items) - 3} more" if len(items) > 3 else ""
        return between.join(items[:3]) + more

    @classmethod
    def pairs(cls, title: str, pairs: list) -> str:
        """A sentence that names pairs of nets, or nothing without any.

        Inputs:
            title: What a preview does with them.
            pairs: The two nets of each, from a comparison report.
        """
        names = cls.listed([" / ".join(pair) for pair in pairs], ", ")
        return f"{title}: {names}." if pairs else ""

    @classmethod
    def left_to_kicad(cls, rules: list[str]) -> str:
        """A sentence that names custom rules, or nothing without any.

        Inputs:
            rules: Names of the rules that the search left to KiCad's check.
        """
        names = cls.listed(rules, ", ")
        return f"Custom rules left to KiCad's check: {names}." if rules else ""

    def apply_preview(self):
        """After confirmation, save the previewed routing and reload the saved board."""
        if not self.reviewed or not self.check_preview():
            return
        question = (
            "Save the checked routing to the KiCad board? AutoPCB keeps a copy of the "
            f"board as it is now. {self.cautions}"
        ).strip()
        if self._may_save("Apply routing preview", question) and self.check_preview():
            self.start("apply", self.preview_saved, self.reviewed[0])

    def preview_saved(self, result):
        """Reload the saved board and say what the save changed.

        Inputs:
            result: Apply report with the open connections before and after, the copy of
                the board before, and whether a KiCad window that has the board open
                shows it.
        """
        outcome = self.open_connections(result["saved_opens"], result["preview_opens"])
        self.board_replaced(
            result, "Saved to the KiCad board.", outcome, "Undo apply puts it back."
        )

    def undo_apply(self):
        """Put back the board from before the Apply that wrote the saved one.

        That can be taken back too, so there is no question. The copy names the Apply, so
        that a board which another window has changed since stays as it is.
        """
        if self.undoable:
            copy = Path(self.undoable["preimage"]).name
            self.start("undo", self.undone, copy)

    def undone(self, result):
        """Reload the board that came back.

        Inputs:
            result: Undo report with the time of the Apply, and as after an Apply the copy
                of the board before and what KiCad shows.
        """
        when = self.moment(result["applied_at"])
        said = f"The board from before the Apply of {when} is saved again."
        self.board_replaced(result, said)

    def board_replaced(self, result, said: str, outcome="", way_back="") -> None:
        """Load the saved board again and say what a job did to it.

        Inputs:
            result: Apply or undo report.
            said: What the job did.
            outcome: How the open connections changed.
            way_back: How to get the board before again.
        """
        copy = Path(result["preimage"])
        window = {
            None: "",
            True: "KiCad shows it.",
            False: "Choose File > Revert in KiCad now: its window still shows the old "
            "board, and saving there would put it back.",
        }[result["shown_in_kicad"]]
        kept = f"The replaced board is kept as {copy.name} in {copy.parent}."
        texts = (said, window, outcome, kept, way_back, result.get("record_error"))
        told = " ".join(filter(None, texts))
        self.select_project(
            self.location, lambda inspected: self.show_saved(inspected, told)
        )
        if window:
            self.notice(window)

    def findings_ready(self, result):
        """List what a verification found in the Verify tab, one row for each message.

        Inputs:
            result: Verify report. A message found at several places has a row for each
                place below it. A location is in mm.
        """
        found = VerificationFindings(result)
        self.last_check.found(result, datetime.now())
        self.verdict.setText(self.last_check())
        self.findings.clear()
        for row in found.rows():
            several = len(row.places) > 1
            message = row.message + (f"   ×{len(row.places)}" if several else "")
            item = self._finding(row.label, message, *row.places[0], row.on_board)
            if several:
                item.setText(2, "")
                for place in row.places:
                    item.addChild(self._finding("", place[0], *place, row.on_board))
            self.findings.addTopLevelItem(item)
        if self.last_check.newer and not self.reviewed:
            said = self.status.text()

            def loaded(inspected):
                """Draw the board that was checked, and say again what was found."""
                self.show_saved(inspected)
                self.say(said)

            self.start("inspect", loaded)

    @staticmethod
    def _finding(check, message, names, point, on_board) -> QTreeWidgetItem:
        """A row of the findings list.

        Inputs:
            check: How serious it is and which check found it.
            message: What was found.
            names: Names of the items at the place, or an empty text.
            point: The place as (x, y) in mm, or None.
            on_board: Whether the place is on the board, which the Route tab can show.
        """
        place = f"{point[0]:.3f}, {point[1]:.3f} mm" if point else ""
        item = QTreeWidgetItem((check, message, place))
        item.setToolTip(1, "\n".join(filter(None, (message, names))))
        if point:
            item.setData(0, Qt.ItemDataRole.UserRole, point if on_board else ())
        return item

    def finding_selected(self, item, _column):
        """Mark the place of a finding, or the first of several, on the Route tab."""
        point = item.data(0, Qt.ItemDataRole.UserRole)
        if point:
            self.places.show_page(self.ROUTE)
            self.choose_drawing(False)
            self.before.locate(*point)
            self.area.ensureWidgetVisible(self.before)
        elif point is not None:
            self.say("This place is on the schematic. Open it in KiCad.")

    def export(self, draft):
        """Run the export job.

        Inputs:
            draft: True for the draft package, False for the checked package.
        """
        options = ("--draft",) if draft else ()
        self.start_on_project("export", self.exported, *options)

    def show_package(self, folder: str | None, text: str) -> None:
        """Show a package, or why there is none, in the Export tab.

        Inputs:
            folder: Folder of the package, which its button opens, or None.
            text: What to say about it.
        """
        self.package = folder
        self.package_button.setEnabled(folder is not None)
        self.exports.setPlainText(text)

    def exported(self, result) -> None:
        """Say where the package is, what is left to do and which files it has.

        Inputs:
            result: Export report with the manifest of the package.
        """
        folder = result["package"]
        left = [f"  • {text}" for text in (*result["blockers"], self.UNTESTED)]
        files = sorted(result["artifacts"])
        self.show_package(
            folder,
            "\n".join(
                [
                    f"Package folder: {folder}",
                    "",
                    "Before production:",
                    *left,
                    "",
                    f"{len(files)} files, listed with their SHA-256 in manifest.json:",
                    *(f"  {name}" for name in files),
                ]
            ),
        )

    def policy_ready(self, result) -> None:
        """Say where the new routing policy is."""
        self.say(f"The routing policy is ready to review: {result['policy']}")

    def diagnostics(self):
        """Ask for a file and save the toolchain diagnostics to it."""
        target, _ = QFileDialog.getSaveFileName(
            self,
            "Export toolchain diagnostics",
            "autopcb-toolchain.json",
            "JSON (*.json)",
        )
        if target:
            self.start(
                "doctor",
                lambda _: self.say("Toolchain diagnostics saved."),
                "--output",
                target,
            )

    def about(self) -> None:
        """Show the version, the copyright, the licenses and where the source code is."""
        texts = " and ".join(
            f'<a href="{QUrl.fromLocalFile(path).toString()}">{escape(str(path))}</a>'
            for path in About.license_texts()
        )
        QMessageBox.about(
            self,
            "About AutoPCB",
            f"<h3>AutoPCB {VERSION}</h3><p>{About.COPYRIGHT}</p>"
            "<p>AutoPCB is free software under the GNU General Public License, version 3 "
            "or later. It comes without any warranty.</p>"
            "<p>This window uses Qt under the GNU Lesser General Public License, version "
            "3. Copyright (C) The Qt Company Ltd. and other contributors.</p>"
            f"<p>License texts: {texts}</p>"
            f'<p>Source code: <a href="{About.SOURCE}">{About.SOURCE}</a></p>',
        )

    def closeEvent(self, event):
        """Stay open while a job runs or text would be lost, else keep the typed text
        and remove the temporary files.
        """
        if self.process.state() != QProcess.ProcessState.NotRunning:
            self.notice(
                "Wait for the active job or cancel it before closing."
                if self.cancel_button.isEnabled()
                else "Wait until the job has ended, then close."
            )
            event.ignore()
            return
        if not self.keep_draft() and not self._may_discard():
            event.ignore()
            return
        self.watch.stop()
        self.viewer.kill()
        self.viewer.waitForFinished(10_000)
        self.temp.cleanup()
        super().closeEvent(event)


class SignalQuit:
    """Ends the desktop and its running job on Ctrl+C, a termination signal or a hangup.

    Python runs signal handlers only between its own instructions, and there are none
    while Qt waits for events. So Python writes a byte for each signal to a socket, and
    Qt watches that socket.
    """

    def __init__(self, window: Desktop):
        """Take over the signals, unless the caller ignores them, until the program ends."""
        self.window = window
        self.received, self.sender = socket.socketpair()
        self.sender.setblocking(False)
        signal.set_wakeup_fd(self.sender.fileno())
        for name in ("SIGINT", "SIGTERM", "SIGHUP"):
            number = getattr(signal, name, None)
            if number and signal.getsignal(number) != signal.SIG_IGN:
                signal.signal(number, lambda _signal, _frame: None)
        self.notifier = QSocketNotifier(
            self.received.fileno(), QSocketNotifier.Type.Read
        )
        self.notifier.activated.connect(self)

    def __call__(self, *_event) -> None:
        """Keep the typed text, cancel the running job, wait up to 10 s for it to end,
        and leave Qt's loop.
        """
        self.received.recv(1)
        self.window.keep_draft()
        if self.window.process.state() != QProcess.ProcessState.NotRunning:
            self.window.cancel()
            self.window.process.waitForFinished(10_000)
        QApplication.exit()


class UnexpectedError:
    """Shows an error in the window that no part of the program expected.

    The traceback still goes to the console, which the installed Windows program lacks.
    """

    def __init__(self, window: Desktop):
        """Show errors in this window."""
        self.window = window

    def __call__(self, kind, error, trace) -> None:
        """Print an error and say its reason; the arguments are those of ``sys.excepthook``."""
        if sys.stderr:
            traceback.print_exception(kind, error, trace)
        self.window.say(
            f"Something went wrong: {error or kind.__name__}. Try it again.",
            failed=True,
        )


class DesktopLauncher:
    """Starts the Qt application and shows the desktop window."""

    STYLE = """
        QMainWindow, QWidget { background: #eef1eb; color: #152621; font-size: 13px; }
        QMenuBar { background: #e4eae3; }
        QMenuBar::item { padding: 18px 16px; }
        QMenu::item { padding: 18px 24px 18px 32px; }
        QMenu { border: 1px solid #aac0b4; }
        QMenuBar::item:selected, QMenu::item:enabled:selected,
        QComboBox::item:selected { background: #285b50; color: #f9fffb; }
        QMenu::item:disabled { color: #74867d; }
        QLabel#title { font-size: 16px; font-weight: 750; padding-right: 16px; }
        QLabel#projectLabel { color: #46635a; font-size: 14px; }
        QPlainTextEdit#status { background: transparent; color: #204639; padding: 0;
            border: 2px solid transparent; font-size: 14px; }
        QPlainTextEdit#status:focus { border-color: #285b50; }
        QLabel#failed { background: #d9a441; color: #152621; font-size: 14px;
            font-weight: 600; padding: 0 8px; border-radius: 6px; }
        QLabel[section="true"] { font-size: 18px; font-weight: 660; padding: 6px 0; }
        QPushButton { background: #f8faf6; border: 1px solid #aac0b4;
            padding: 8px 16px; border-radius: 6px; min-height: 30px; min-width: 30px; }
        QPushButton[link="true"] { background: transparent; border-color: transparent;
            color: #285b50; text-decoration: underline; }
        QPushButton:hover { background: #dcece2; }
        QPushButton:checked { background: #cfe0d6; border: 2px solid #285b50;
            padding: 7px 15px; font-weight: 600; }
        QPushButton:focus { border: 2px solid #285b50; padding: 7px 15px; }
        QPushButton[primary="true"] { background: #285b50; color: #f9fffb;
            border-color: #1d463d; font-weight: 600; }
        QPushButton[primary="true"]:hover { background: #33705f; }
        QPushButton[primary="true"]:focus { border-color: #d9a441; }
        QPushButton:disabled, QPushButton[primary="true"]:disabled { color: #74867d;
            background: #e4eae5; border-color: #c6d3cb; }
        QWidget#places { background: #e1eae4; border-radius: 8px; }
        QToolButton#place { background: transparent; color: #204639;
            border: 2px solid transparent; border-radius: 6px; padding: 4px 2px; }
        QToolButton#place:hover { background: #dcece2; }
        QToolButton#place:focus { border-color: #285b50; }
        QToolButton#place:checked { background: #285b50; color: #f9fffb; }
        QToolButton#place:checked:focus { border-color: #d9a441; }
        QPlainTextEdit, QTreeWidget { background: #fbfdf9; padding: 7px;
            border: 2px solid #c3d2c6; selection-background-color: #285b50;
            selection-color: #f9fffb; }
        QPlainTextEdit { placeholder-text-color: #5f6f68; }
        QLineEdit { background: #fbfdf9; border: 1px solid #aac0b4; padding: 8px;
            min-height: 30px; }
        QPlainTextEdit:focus, QTreeWidget:focus { border-color: #285b50; }
        QTreeWidget { alternate-background-color: #e4eae3; }
        QHeaderView::section { background: #eef1eb; border: none; padding: 5px;
            font-weight: 600; }
        QGraphicsView { border: 2px solid #32483d; }
        QGraphicsView:focus { border-color: #d9a441; }
        QProgressBar { background: #dde6df; border: none; max-height: 4px; }
        QProgressBar::chunk { background: #d9a441; }
    """

    @classmethod
    def dress(cls, app: QApplication) -> None:
        """Give an application the font and the colours of AutoPCB."""
        app.setFont(QFont("Inter", 10))
        app.setStyleSheet(cls.STYLE)

    def __call__(
        self,
        project: Path,
        cli: Path | None,
        python: Path | None,
        *,
        workspace: Path | None = None,
        from_kicad: bool = False,
    ) -> int:
        """Show the desktop window and run the Qt event loop.

        Inputs:
            project: KiCad file or folder to open.
            cli: KiCad CLI to pass to jobs, or None.
            python: KiCad Python to pass to jobs, or None.
            workspace: Workspace folder; the project's folder when None.
            from_kicad: Whether to open the board of the KiCad whose button was used. A
                window that shows it already comes to the front instead.
        Outputs:
            The application's exit status.
        """
        # Linux docks look up the name and icon of the window by this name.
        app = QApplication.instance() or QApplication(["autopcb"])
        app.setDesktopFileName("autopcb")
        self.dress(app)
        problem = ""
        if from_kicad:
            try:
                project = open_boards.beside_button()
            except (OSError, EditorError) as error:
                problem = f"KiCad did not name its board: {error}"
            else:
                if BoardClaim.show_other(project):
                    return 0
        window = Desktop(project, cli, python, workspace=workspace)
        claim = BoardClaim(window.called)
        claim(window.location)
        window.selected.connect(claim)
        window.open()
        sys.excepthook = UnexpectedError(window)
        if problem:
            window.say(problem, failed=True)
        if sys.platform != "win32":
            # On Windows Qt needs the paths again for each plugin that it loads.
            Native.prepare_tools()
        _signals = SignalQuit(window)
        return app.exec()


main = DesktopLauncher()
