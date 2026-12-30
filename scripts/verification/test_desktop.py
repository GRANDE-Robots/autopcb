"""test_desktop.py: drive the desktop and real native jobs.

The tests run against a private reference project.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import importlib.util
import io
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from autopcb.jobs import ElectricalReview
from autopcb.native import Native
from autopcb.qualification import REFERENCE_PROJECTS, ExportArtifacts
from core.project import SourceSnapshot


@unittest.skipIf(os.name == "nt", "Windows has no termination signals")
@unittest.skipUnless(importlib.util.find_spec("PySide6"), "PySide6 is not installed")
class DesktopSignalTests(unittest.TestCase):
    """A signal closes a desktop that is waiting for events and ends its running job."""

    DESKTOP = """
import sys
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
from autopcb.cli import main
from autopcb.desktop import Desktop

app = QApplication(["autopcb-qa", "-platform", "offscreen"])

def start_job():
    window = next(w for w in app.topLevelWidgets() if isinstance(w, Desktop))
    job = window.process
    shown_by = type(sys.excepthook).__name__
    window.keep_timer.setInterval(60_000)
    window.requirements.insertPlainText("Two relays")
    job.started.connect(lambda: print(job.processId(), shown_by, flush=True))
    job.start(sys.executable, ["-c", "import time; time.sleep(60)"])

QTimer.singleShot(0, start_job)
raise SystemExit(main(["--workspace", sys.argv[1], "desktop"]))
"""

    def test_a_signal_ends_the_desktop_and_its_job(self):
        for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            with (
                self.subTest(signal=number.name),
                tempfile.TemporaryDirectory(prefix="autopcb-signal-") as folder,
                subprocess.Popen(
                    [sys.executable, "-B", "-c", self.DESKTOP, folder],
                    cwd=Path(__file__).resolve().parents[1],
                    stdout=subprocess.PIPE,
                    text=True,
                ) as desktop,
            ):
                try:
                    job, shown_by = desktop.stdout.readline().split()
                    self.assertEqual(shown_by, "UnexpectedError")
                    sleep(0.5)
                    desktop.send_signal(number)
                    self.assertEqual(desktop.wait(timeout=15), 0)
                    kept = Path(folder) / "data" / "requirements.draft.txt"
                    self.assertEqual(kept.read_text(encoding="utf-8"), "Two relays\n")
                    with self.assertRaises(ProcessLookupError):
                        os.kill(int(job), 0)
                finally:
                    desktop.kill()


class DesktopWorkflowTests(unittest.TestCase):
    """Tests that run the desktop window and its native jobs offscreen."""

    @classmethod
    def setUpClass(cls):
        """Start an offscreen Qt application and find the matched native toolchain.

        Outputs:
            Raises SkipTest when PySide6 or the matched native toolchain is missing.
        """
        try:
            from PySide6 import QtCore, QtTest, QtWidgets
        except ImportError as error:
            raise unittest.SkipTest(
                "Install AutoPCB's desktop dependencies to run this test"
            ) from error
        try:
            cls.native = Native.discover()
            cls.native.footprints()
        except (OSError, RuntimeError, ValueError) as error:
            raise unittest.SkipTest(
                f"Matched native toolchain unavailable: {error}"
            ) from error
        cls.qt, cls.qtest, cls.widgets = QtCore, QtTest.QTest, QtWidgets
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(
            ["autopcb-qa", "-platform", "offscreen"]
        )

    def _wait_for_job(self, window):
        """Process Qt events until the window's job process stops.

        Inputs:
            window: desktop window whose job is running.
        Outputs:
            Fails the test when the job runs longer than 450 seconds.
        """
        deadline = monotonic() + 450
        while window.process.state() != self.qt.QProcess.ProcessState.NotRunning:
            if monotonic() > deadline:
                self.fail(f"{window.action} did not finish: {window.status.text()}")
            self.qtest.qWait(20)

    def _click(self, window, label):
        """Click a button on the current tab and wait for the job it starts.

        Inputs:
            window: desktop window.
            label: text of the one enabled button with that text on the tab.
        """
        buttons = window.places.page.findChildren(self.widgets.QPushButton)
        matches = [button for button in buttons if button.text() == label]
        self.assertEqual(len(matches), 1, label)
        self.assertTrue(matches[0].isEnabled(), window.status.text())
        self.qtest.mouseClick(matches[0], self.qt.Qt.MouseButton.LeftButton)
        self._wait_for_job(window)

    def test_cutout_arc_and_rotated_plated_slot(self):
        from autopcb.desktop import BoardView

        source = """(kicad_pcb (version 20240108) (generator pcbnew)
        (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (36 "B.SilkS" user)
                (37 "F.SilkS" user) (44 "Edge.Cuts" user))
        (net 0 "") (net 1 "S")
        (footprint "Local:Test" (layer "F.Cu") (at 10 10)
          (property "Reference" "J1" (at 0 -3 0) (layer "F.SilkS"))
          (fp_rect (start -3 -2) (end 3 2) (stroke (width 0.12) (type default)) (fill none) (layer "F.SilkS"))
          (pad "1" thru_hole oval (at 0 0 90) (size 4 2) (drill oval 2.4 1)
               (layers "*.Cu" "*.Mask") (net 1 "S")))
        (gr_rect (start 2 2) (end 24 20) (stroke (width 0.05) (type default)) (fill none) (layer "Edge.Cuts"))
        (gr_rect (start 4 4) (end 6 6) (stroke (width 0.05) (type default)) (fill none) (layer "Edge.Cuts"))
        (arc (start 12 10) (mid 14 8) (end 16 10) (width 0.4) (layer "F.Cu") (net 1))
        (via (at 16 10) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 1)))"""
        with tempfile.TemporaryDirectory(prefix="autopcb-layout-") as folder:
            board, report = (
                Path(folder) / "geometry.kicad_pcb",
                Path(folder) / "geometry.json",
            )
            board.write_text(source, encoding="utf-8")
            self.native.worker("inspect", board, report, output=report)
            geometry = json.loads(report.read_text(encoding="utf-8"))
        (rectangle,) = geometry["footprints"][0]["front_silk"]
        self.assertEqual(len(rectangle), 2, "one line around and the space inside it")
        view = BoardView("No board")
        missing = {"start": [10, 10], "end": [16, 10], "label": "J1.1 to a via"}
        view.show_board({**geometry, "open": [missing]})
        point = self.qt.QPointF
        items = view.scene().items()
        outline = next(item for item in items if item.zValue() == 0).path()
        self.assertTrue(outline.contains(point(3, 3)))
        self.assertFalse(outline.contains(point(5, 5)))
        arc = next(
            item
            for item in items
            if item.toolTip() == "S · F.Cu" and item.zValue() == 3
        ).path()
        self.assertTrue(arc.contains(point(14, 8)))
        self.assertFalse(arc.contains(point(14, 10)))
        slot = next(
            item
            for item in items
            if item.toolTip() == "J1.1 · S" and item.zValue() == 6
        )
        self.assertEqual(slot.line().x1(), slot.line().x2())
        self.assertAlmostEqual(abs(slot.line().y2() - slot.line().y1()), 1.4)
        self.assertAlmostEqual(slot.pen().widthF(), 1.0)
        via_drill = next(
            item
            for item in items
            if item.toolTip() == "S · F.Cu" and item.zValue() == 6
        )
        self.assertAlmostEqual(via_drill.rect().width(), 0.30)
        marked = [item for item in items if item.toolTip() == "Open: J1.1 to a via"]
        solid = self.qt.Qt.PenStyle.SolidLine
        # A dashed line, not a colour alone, tells it from a track; its two ends are rings.
        self.assertEqual(
            [item.pen().style() == solid for item in marked], [True, True, False]
        )

    def test_the_window_has_its_icon_and_fills_a_screen_that_is_too_small(self):
        from autopcb.desktop import Desktop

        with tempfile.TemporaryDirectory(prefix="autopcb-window-") as folder:
            window = Desktop(Path(folder), None, None)
            self.addCleanup(window.close)
            self.assertFalse(window.windowIcon().pixmap(32).isNull())
            help_line = next(
                label
                for label in window.findChildren(self.widgets.QLabel)
                if "Scroll to zoom" in label.text()
            )
            self.assertLess(help_line.minimumSizeHint().width(), 500)
            available = self.qt.QSize(1024, 728)
            with patch.object(self.widgets.QMainWindow, "screen") as screen:
                screen.return_value.availableSize.return_value = available
                window.open()
                self.assertTrue(window.isMaximized())
                available.setHeight(1040)
                available.setWidth(1920)
                window.open()
                self.assertFalse(window.isMaximized())

    def _ended(self, window, code):
        """The window after a routing job that runs some Python code has ended."""

        def launch(process, *_):
            """Run the code in place of the job."""
            process.start(sys.executable, ["-I", "-c", code])

        with patch.object(window, "_launch", launch):
            window.start("route", window.route_ready)
            self._wait_for_job(window)
        return window

    def test_a_running_preview_tells_its_progress_and_draws_its_best_board(self):
        from autopcb.desktop import Desktop

        saved = {"tracks": [], "open": [{"label": "A"}, {"label": "B"}]}
        routed = {"tracks": [{"net": "A"}], "open": [{"label": "B"}]}
        progress = [
            {"event": "stage", "message": "Reading the board"},
            {"run_id": "run", "round": 1, "preview_opens": 2, "saved_opens": 2},
            {
                "run_id": "run",
                "round": 12,
                "last_round": 20,
                "preview_opens": 1,
                "saved_opens": 2,
            },
        ]
        with tempfile.TemporaryDirectory(prefix="autopcb-window-") as folder:
            window = Desktop(Path(folder), None, None)
            self.addCleanup(window.close)
            boards = iter(
                {"run_id": run, "before": saved, "after": after}
                for run, after in (("old", routed), ("run", saved), ("run", routed))
            )

            def launch(process, action, *options):
                """Give the next board for a compare job; no other job is started."""
                if action == "compare":
                    self.assertEqual(options, ("run",))
                    code = f"print({json.dumps(next(boards))!r})"
                    process.start(sys.executable, ["-I", "-c", code])

            def report(*records):
                """Report records as the job does and wait for the board they bring."""
                lines = "".join(json.dumps(record) + "\n" for record in records)
                output = self.qt.QByteArray(lines.encode())
                with patch.object(
                    window.process, "readAllStandardError", return_value=output
                ):
                    window.engine_message()
                window.viewer.waitForFinished(30_000)
                self.qtest.qWait(20)

            with (
                patch.object(window, "_launch", launch),
                patch.object(window.before, "show_board") as before,
                patch.object(window.after, "show_board") as after,
            ):
                window.start("route", window.route_ready)
                report(progress[0])
                self.assertIn("Reading the board", window.status.text())
                report(progress[1])
                report({"event": "step", "message": "Drawing tracks: net 2 of 9"})
                self.assertIn(
                    "Routing round 1 · Drawing tracks: net 2 of 9", window.status.text()
                )
                # This was the board of an earlier run.
                after.assert_not_called()
                self.assertEqual(window.after_title.text(), "Preview")
                window.shown_opens = None
                report(progress[1])
                before.assert_called_once_with(saved)
                report(progress[2], {"event": "step", "message": "Running 2 searches"})
                after.assert_called_with(routed)
                self.assertIn(
                    "Routing round 12 of at most 20 · Running 2 searches",
                    window.status.text(),
                )
                self.assertIn("Cancel keeps the best board", window.status.text())
                report({"run_id": "run", "preview_opens": 1, "saved_opens": 2})
                report({"event": "step", "message": "Drawing tracks: net 1 of 5"})
            self.assertTrue(window.status.text().startswith("Drawing tracks: net 1"))
            self.assertEqual(
                window.after_title.text(), "Preview · 1 open connection of 2 so far"
            )

    def test_a_stopped_preview_leaves_its_best_board_for_review(self):
        from autopcb.desktop import Desktop

        with tempfile.TemporaryDirectory(prefix="autopcb-window-") as folder:
            window = Desktop(Path(folder), None, None)
            self.addCleanup(window.close)
            jobs, changed = [], set()

            def launch(process, action, *options):
                """Note the job; a compare job reports two boards, unless they changed."""
                jobs.append((action, *options))
                report = {
                    "before": {},
                    "after": {},
                    "moved_parts": [],
                    "pairs_side_by_side": [],
                    "pairs_as_tracks": [],
                    "rules_left_to_kicad": [],
                    "blocked_nets": {"GRID": "update the board"},
                    "measured": {},
                }
                code = f"print({json.dumps(report)!r})"
                if action == "route" or options[0] in changed:
                    code = f"raise SystemExit({f'No {action}'!r})"
                process.start(sys.executable, ["-I", "-c", code])

            with (
                patch.object(window, "_launch", launch),
                patch.object(window.before, "show_board"),
                patch.object(window.after, "show_board"),
            ):
                for run, opens, shown in (("a", 5, "a"), ("b", 7, "a"), ("c", 2, "c")):
                    with self.subTest(run=run):
                        window.preview_route()
                        self.assertFalse(window.apply_button.isEnabled())
                        window.latest = {
                            "run_id": run,
                            "saved_opens": 9,
                            "preview_opens": opens,
                        }
                        self._wait_for_job(window)
                        self.assertEqual(jobs[-1], ("compare", shown))
                        self.assertEqual(window.reviewed, (shown, 9, min(opens, 5)))
                        self.assertEqual(window.run_id, run)
                        self.assertTrue(window.apply_button.isEnabled())
                        self.assertTrue(window.resume.isEnabled())
                        self.assertIn("No route", window.status.text())
                        self.assertIn(
                            "Why connections stay open: update the board.",
                            window.status.text(),
                        )

                # The design has changed since the best of them.
                changed.add("c")
                window.preview_route()
                window.latest = {"run_id": "e", "saved_opens": 9, "preview_opens": 8}
                self._wait_for_job(window)
                self.assertEqual(jobs[-2:], [("compare", "c"), ("compare", "e")])
                self.assertEqual(window.reviewed, ("e", 9, 8))
                self.assertTrue(window.apply_button.isEnabled())

                changed.add("e")
                window.preview_route()
                self._wait_for_job(window)
                self.assertEqual(window.status.text(), "No route")
                self.assertIsNone(window.reviewed)
                self.assertFalse(window.apply_button.isEnabled())

                window.preview_route()
                window.latest = {"run_id": "d", "saved_opens": 9, "preview_opens": 9}
                self._wait_for_job(window)
            self.assertEqual(jobs[-1], ("route",))
            self.assertEqual(window.run_id, "d")
            self.assertFalse(window.apply_button.isEnabled())

    def test_every_job_that_the_window_starts_says_what_it_does(self):
        from autopcb import desktop

        source = Path(desktop.__file__).read_text(encoding="utf-8")
        started = re.findall(r'self\.start\w*\(\s*"([\w-]+)"', source)
        self.assertEqual(set(started), desktop.Desktop.ACTIVITIES.keys())

    def test_a_menu_has_a_border_and_marks_the_entry_under_the_mouse(self):
        from autopcb.desktop import Desktop, DesktopLauncher

        self.addCleanup(self.app.setStyleSheet, self.app.styleSheet())
        self.addCleanup(self.app.setFont, self.app.font())
        DesktopLauncher.dress(self.app)
        with tempfile.TemporaryDirectory(prefix="autopcb-window-") as folder:
            window = Desktop(Path(folder), None, None)
            self.addCleanup(window.close)
            menu = window.menuBar().actions()[0].menu()
            entries = menu.actions()
            menu.setActiveAction(entries[1])
            menu.resize(menu.sizeHint())
            image = menu.grab().toImage()
            inside = self.qt.QPoint(-4, 4)
            other, marked = (
                image.pixelColor(menu.actionGeometry(entry).topRight() + inside)
                for entry in entries[:2]
            )
            self.assertNotEqual(marked, other)
            row = menu.actionGeometry(entries[0]).center().y()
            self.assertNotEqual(image.pixelColor(0, row), other)

    @staticmethod
    def contrast(one, other) -> float:
        """The contrast of two colours as WCAG 2 defines it, from 1 to 21."""

        def light(color):
            """The relative luminance of a colour."""
            parts = color.redF(), color.greenF(), color.blueF()
            red, green, blue = (
                part / 12.92 if part <= 0.04045 else ((part + 0.055) / 1.055) ** 2.4
                for part in parts
            )
            return 0.2126 * red + 0.7152 * green + 0.0722 * blue

        dark, bright = sorted((light(one), light(other)))
        return (bright + 0.05) / (dark + 0.05)

    def test_the_style_tells_the_focus_and_keeps_every_text_readable(self):
        from autopcb.desktop import DesktopLauncher
        from PySide6.QtGui import QColor, QPalette

        window = self._window()
        font, style = self.app.font(), self.app.styleSheet()
        self.addCleanup(self.app.setStyleSheet, style)
        self.addCleanup(self.app.setFont, font)
        DesktopLauncher.dress(self.app)
        window.show_preview(self.board(10))
        window.show()
        window.activateWindow()
        self.assertTrue(self.qtest.qWaitForWindowActive(window))
        for tab, view, ground, focus in (
            (2, window.before, "#131c21", "#d9a441"),
            (2, window.after, "#131c21", "#d9a441"),
            (4, window.exports, "#fbfdf9", "#285b50"),
            (0, window.requirements, "#fbfdf9", "#285b50"),
        ):
            with self.subTest(view=view.accessibleName(), tab=tab):
                window.places.show_page(tab)
                window.open_button.setFocus()
                size = view.viewport().size()
                view.setFocus()
                edge = view.grab().toImage().pixelColor(1, view.height() // 2)
                self.assertEqual(edge.name(), focus)
                self.assertEqual(view.viewport().size(), size)
                self.assertGreater(self.contrast(edge, QColor(ground)), 4.5)
        role = QPalette.ColorRole
        for field in (window.requirements, window.exports, window.findings):
            colors = field.palette()
            self.assertEqual(colors.color(role.Highlight).name(), "#285b50")
            self.assertEqual(colors.color(role.HighlightedText).name(), "#f9fffb")
        placeholder = window.requirements.palette().color(role.PlaceholderText)
        self.assertGreater(self.contrast(placeholder, QColor("#fbfdf9")), 4.5)

    def test_both_boards_get_the_same_width_whatever_their_titles_say(self):
        from PySide6.QtWidgets import QSplitter

        window = self._window()
        window.after_title.setMinimumWidth(400)
        window.places.show_page(2)
        window.show_preview(self.board(10))
        window.show()
        self.app.processEvents()
        saved, preview = window.findChild(QSplitter).sizes()
        self.assertAlmostEqual(saved, preview, delta=1)

    def test_the_legend_has_the_colours_of_the_drawing(self):
        from autopcb.board_picture import BoardColors
        from PySide6.QtGui import QColor

        window = self._window()
        colors = re.findall(r"color:(#\w+)", window.legend.text())
        layers = map(BoardColors.copper, ("F.Cu", "B.Cu", "In1.Cu"))
        self.assertEqual(colors, [*layers, BoardColors.PAD, BoardColors.OPEN])
        self.assertIn(BoardColors.HOLE, window.legend.styleSheet())
        for color in (*colors, BoardColors.LABEL):
            self.assertGreater(
                self.contrast(QColor(color), QColor(BoardColors.HOLE)), 4.5
            )

    def test_a_long_check_names_the_step_that_it_is_at(self):
        window = self._window()
        record = {"event": "stage", "message": "Step 2 of 3: board check"}
        lines = f"{json.dumps(record)}\n".encode()
        with (
            patch.object(window, "_launch"),
            patch.object(window.process, "readAllStandardError", return_value=lines),
        ):
            window.start("verify")
            window.engine_message()
        self.assertRegex(window.status.text(), r"^Step 2 of 3: board check +0:0\d$")

    def test_a_message_stays_while_a_job_reports_its_time(self):
        from autopcb.desktop import Desktop

        with tempfile.TemporaryDirectory(prefix="autopcb-window-") as folder:
            window = Desktop(Path(folder), None, None)
            self.addCleanup(window.close)

            def launch(process, *_):
                """Run a job that waits for its end."""
                process.start(
                    sys.executable, ["-I", "-c", "import time; time.sleep(60)"]
                )

            with patch.object(window, "_launch", launch):
                self.assertTrue(window.start("verify"))
                self.assertFalse(window.start("inspect"))
                window.show_activity()
                self.assertEqual(
                    window.status.text(), "The current job is still running."
                )
                window.NOTICE_MS = 0
                self.qtest.qWait(20)
                window.show_activity()
                self.assertIn(
                    "Checking the saved board with KiCad…", window.status.text()
                )
                window.cancel()
                self._wait_for_job(window)

    def test_an_opened_project_starts_without_the_results_of_the_last_one(self):
        from autopcb.desktop import Desktop

        with tempfile.TemporaryDirectory(prefix="autopcb-window-") as folder:
            window = Desktop(Path(folder), None, None)
            self.addCleanup(window.close)
            window.verdict.setText("KiCad's checks pass")
            window.before_title.setText("Saved · 9 open connections")
            window.unrouted = [{"label": "A"}]
            window.exported({"package": folder, "blockers": [], "artifacts": {}})
            with (
                patch.object(window, "start") as start,
                patch.object(window.before, "show_board"),
            ):
                window.select_project(Path(folder) / "other.kicad_pro")
                self.assertIsNone(window.package)
                self.assertEqual(window.exports.toPlainText(), "")
                self.assertFalse(window.package_button.isEnabled())
                self.assertEqual(window.verdict.text(), window.CHECKS)
                self.assertEqual(window.before_title.text(), "Saved")
                window.show_counts(9, 5)
                window.unrouted = [{"label": "A"}]
                start.call_args.args[1](self.inspected())
            self.assertEqual(window.before_title.text(), "Saved · 0 open connections")
            self.assertEqual(window.unrouted, [])

    def test_undo_brings_back_the_requirements_that_the_example_replaced(self):
        from autopcb.desktop import Desktop

        with tempfile.TemporaryDirectory(prefix="autopcb-window-") as folder:
            window = Desktop(Path(folder), None, None)
            self.addCleanup(window.close)
            window.requirements.setPlainText("My own board")
            window.fill_in_example()
            self.assertEqual(window.requirements.toPlainText(), window.EXAMPLE)
            window.requirements.undo()
            self.assertEqual(window.requirements.toPlainText(), "My own board")
            window.requirements.clear()

    def test_a_proposal_with_open_questions_says_how_to_go_on(self):
        from autopcb.desktop import Desktop

        with tempfile.TemporaryDirectory(prefix="autopcb-window-") as folder:
            window = Desktop(Path(folder), None, None)
            self.addCleanup(window.close)
            window.proposal_ready({"status": "needs_input", "unresolved": ["Which?"]})
            self.assertIn("open questions", window.status.text())
            self.assertIn("Which?", window.proposal.toPlainText())
            self.assertFalse(window.create_button.isEnabled())

    def test_the_home_key_shows_the_whole_board_again(self):
        from autopcb.board_view import BoardView

        view = BoardView("Empty")
        self.addCleanup(view.close)
        view.resize(400, 300)
        view.scene().addRect(0, 0, 100, 50)
        view.fit()
        whole = view.transform()
        view.scale(3, 3)
        self.assertNotEqual(view.transform(), whole)
        self.qtest.keyClick(view, self.qt.Qt.Key.Key_Home)
        self.assertEqual(view.transform(), whole)
        self.assertTrue(view.focusPolicy() & self.qt.Qt.FocusPolicy.WheelFocus)

    @staticmethod
    def board(size) -> dict:
        """A square board with an edge of ``size`` mm, as the drawings take it."""
        bounds = [[0, 0], [size, size]]
        return {"outline": [], "bounds": bounds, "tracks": [], "footprints": []}

    @staticmethod
    def place(view) -> list:
        """The scale of a view and the point in its middle, in mm."""
        middle = view.mapToScene(view.viewport().rect().center())
        return [view.transform().m11(), *middle.toTuple()]

    @staticmethod
    def same(one, other) -> bool:
        """Whether two places are the same but for a few pixels."""
        return all(abs(a - b) < 0.3 for a, b in zip(one, other))

    def test_the_saved_board_has_the_whole_area_until_there_is_a_preview(self):
        window = self._window()
        window.show()
        self.app.processEvents()
        split = window.saved_panel.parentWidget()
        self.assertTrue(window.preview_panel.isHidden())
        self.assertEqual(window.saved_panel.width(), split.width())

        window.before.show_board(self.board(50))
        window.before.locate(10, 40)
        window.show_preview(self.board(50))
        self.app.processEvents()
        self.assertFalse(window.preview_panel.isHidden())
        self.assertLess(window.saved_panel.width(), split.width() / 2 + 8)
        self.assertTrue(self.same(self.place(window.after), self.place(window.before)))

        with patch.object(window, "_launch"):
            window.select_project(window.location / "amp.kicad_pro")
        self.app.processEvents()
        self.assertTrue(window.preview_panel.isHidden())
        self.assertEqual(window.saved_panel.width(), split.width())

    def test_both_boards_show_the_same_place(self):
        from autopcb.board_view import BoardView

        board, place, same = self.board, self.place, self.same
        saved, preview = BoardView("Saved"), BoardView("Preview")
        saved.link(preview)
        for view in (saved, preview):
            self.addCleanup(view.close)
            view.resize(400, 300)
            view.show()
        saved.show_board(board(50))
        whole = place(saved)
        saved.locate(10, 40)
        near = place(saved)
        self.assertFalse(same(near, whole))
        preview.show_board(board(50))
        self.assertTrue(same(place(preview), near))

        key = self.qt.Qt.Key
        self.qtest.keyClick(preview, key.Key_Right)
        self.assertFalse(same(place(preview), near))
        self.assertTrue(same(place(saved), place(preview)))
        self.qtest.keyClick(saved, key.Key_Home)
        self.assertTrue(same(place(saved), whole) and same(place(preview), whole))

        preview.show_board({})
        saved.locate(10, 40)
        saved.show_board(board(80))
        preview.show_board(board(80))
        self.assertTrue(same(place(preview), place(saved)))
        self.assertTrue(saved.fitted and preview.fitted)

    def test_the_tools_menu_adds_a_button_to_kicad_that_starts_the_desktop(self):
        from autopcb import kicad_button
        from autopcb.desktop import Desktop

        with tempfile.TemporaryDirectory(prefix="autopcb 100% Zoë ") as folder:
            home = Path(folder).resolve()
            noted, program = home / "noted.json", home / "a program.py"
            program.write_text(
                "import json, os, pathlib, sys\n"
                f"note = pathlib.Path({str(noted)!r})\n"
                "told = [os.environ['PYTHONPATH'], *sys.argv[1:]]\n"
                "note.with_suffix('.new').write_text(json.dumps(told))\n"
                "note.with_suffix('.new').rename(note)\n",
                encoding="utf-8",
            )
            started = [sys.executable, str(program)]
            with (
                patch.dict(os.environ, {"KICAD_DOCUMENTS_HOME": str(home)}),
                patch.object(kicad_button, "own_command", return_value=started),
            ):
                window = Desktop(home, self.native.cli, self.native.python)
                self.addCleanup(window.close)
                tools = ["--kicad-cli", str(window.cli)]
                tools += ["--kicad-python", str(window.python)]
                button = window.kicad_button
                window.in_kicad.trigger()
                self.assertFalse(window.in_kicad.isChecked())
                self.assertIn("Start KiCad 10 once", window.status.text())

                button.folder.parent.mkdir(parents=True)
                window.in_kicad.trigger()
                self.assertTrue(window.in_kicad.isChecked())
                self.assertIn("Enable KiCad API", window.status.text())
                text = (button.folder / "plugin.json").read_text(encoding="utf-8")
                (action,) = json.loads(text)["actions"]
                files = [action["entrypoint"], *action["icons-light"], "plugin.json"]
                self.assertCountEqual(os.listdir(button.folder), files)

                subprocess.run(
                    [str(button.folder / action["entrypoint"])],
                    env={**os.environ, "PYTHONHOME": str(home)},
                    check=True,
                )
                deadline = monotonic() + 30
                while not noted.exists() and monotonic() < deadline:
                    sleep(0.1)
                sources = str(Path(kicad_button.__file__).resolve().parents[1])
                options = ["--workspace", str(home), *tools]
                self.assertEqual(
                    json.loads(noted.read_text()),
                    [sources, *options, "desktop", "--from-kicad"],
                )

                other = button.folder / "of someone else.txt"
                other.touch()
                window.in_kicad.trigger()
                self.assertIn("Removed", window.status.text())
                self.assertEqual(os.listdir(button.folder), [other.name])
                other.unlink()
                window.in_kicad.trigger()
                window.in_kicad.trigger()
                self.assertFalse(window.in_kicad.isChecked())
                self.assertFalse(button.folder.exists())

    def test_a_job_without_a_report_leaves_its_last_words(self):
        from autopcb.desktop import Desktop

        with tempfile.TemporaryDirectory(prefix="autopcb-window-") as folder:
            window = Desktop(Path(folder), None, None)
            self.addCleanup(window.close)
            for code, text in (
                ("import sys; sys.exit('No KiCad found')", "No KiCad found"),
                ("import sys; sys.stderr.write('12')", "12"),
                (
                    "raise SystemExit(3)",
                    "The job ended without a result. Run it again.",
                ),
            ):
                self.assertEqual(self._ended(window, code).status.text(), text)

    def test_a_called_window_loads_the_board_unless_a_preview_or_dialog_waits(self):
        from autopcb import desktop
        from autopcb.desktop import Desktop

        with tempfile.TemporaryDirectory(prefix="autopcb-window-") as folder:
            window = Desktop(Path(folder), None, None)
            self.addCleanup(window.close)
            window.showMinimized()
            with patch.object(window, "start") as start:
                window.called()
                start.assert_called_once_with("inspect", window.show_saved)
                window.reviewed = ("run", 3, 0)
                window.called()
                window.reviewed = None
                with patch.object(
                    desktop.QApplication, "activeModalWidget", return_value=window
                ):
                    window.called()
                start.assert_called_once()
            self.assertFalse(window.isMinimized())

    def test_the_button_in_kicad_opens_no_second_window_for_a_board(self):
        from autopcb import desktop

        board = Path("shown.kicad_pcb")
        with (
            patch.object(desktop.open_boards, "beside_button", return_value=board),
            patch.object(desktop.BoardClaim, "show_other", return_value=True) as other,
            patch.object(desktop, "Desktop") as window,
        ):
            self.assertEqual(desktop.main(Path("."), None, None, from_kicad=True), 0)
        other.assert_called_once_with(board)
        window.assert_not_called()

    def test_the_window_says_what_stays_open_and_that_the_routing_was_saved(self):
        from autopcb.desktop import Desktop

        reason = "the schematic gives one of its pads another net"
        with tempfile.TemporaryDirectory(prefix="autopcb-window-") as folder:
            window = Desktop(Path(folder), None, None)
            self.addCleanup(window.close)
            answer = self.widgets.QMessageBox.StandardButton.Save
            with (
                patch.object(window, "start") as start,
                patch.object(window.before, "show_board"),
                patch.object(
                    self.widgets.QMessageBox, "question", return_value=answer
                ) as question,
            ):
                window.route_ready(
                    {
                        "run_id": "run",
                        "status": "stalled",
                        "saved_board_opens": 13,
                        "best_preview_opens": 1,
                    }
                )
                self.assertEqual(window.after_title.text(), "Preview")
                moved = [{"ref": "C3", "locked": False}, {"ref": "J2", "locked": True}]
                start.call_args.args[1](
                    {
                        "before": {},
                        "after": {},
                        "moved_parts": moved,
                        "pairs_side_by_side": [["TX+", "TX-"]],
                        "pairs_as_tracks": [[f"D{n}+", f"D{n}-"] for n in range(5)],
                        "rules_left_to_kicad": ["old bridge"],
                        "blocked_nets": {"GRID": reason},
                        "measured": {"errors": [1, 0], "warnings": [2, 2]},
                    }
                )
                self.assertTrue(window.apply_button.isEnabled())
                self.assertIn(
                    "1 of 13 open connections remains, drawn in pink",
                    window.status.text(),
                )
                self.assertIn(
                    "1 errors before, 0 after; 2 warnings before, 2 after.",
                    window.status.text(),
                )
                self.assertTrue(window.apply_button.property("primary"))
                self.assertFalse(window.preview_button.property("primary"))
                self.assertIn(
                    f"Why connections stay open: {reason}. KiCad's",
                    window.status.text(),
                )
                self.assertIn(
                    "Pairs drawn side by side: TX+ / TX-.", window.status.text()
                )

                window.apply_preview()
                for text in (window.status.text(), question.call_args.args[2]):
                    self.assertIn("Parts moved: C3, J2 (locked in KiCad).", text)
                    self.assertIn(
                        "tracks: D0+ / D0-, D1+ / D1-, D2+ / D2- and 2 more.", text
                    )
                    self.assertIn("left to KiCad's check: old bridge.", text)
                self.assertIn("keeps a copy of the board", question.call_args.args[2])
                copy = Path(folder) / "preimages" / "before.kicad_pcb"
                report = {
                    "saved_opens": 13,
                    "preview_opens": 1,
                    "preimage": str(copy),
                }
                start.call_args.args[1]({**report, "shown_in_kicad": None})
                self.assertEqual(start.call_args.args[0], "inspect")
                start.call_args.args[1](self.inspected())
                self.assertTrue(
                    window.project_label.text().endswith("   ·   35 × 25.4 mm")
                )
                self.assertIn("Saved to the KiCad board", window.status.text())
                self.assertIn(
                    f"kept as before.kicad_pcb in {copy.parent}.", window.status.text()
                )
                self.assertIn("Undo apply puts it back.", window.status.text())
                self.assertFalse(window.apply_button.isEnabled())
                self.assertTrue(window.preview_button.property("primary"))
                self.assertIn(
                    "Open connections: 13 before, 1 after", window.status.text()
                )
                old = {"shown_in_kicad": False, "record_error": "The record is old."}
                window.preview_saved({**report, **old})
                self.assertIn("Choose File > Revert in KiCad", window.status.text())
                start.call_args.args[1](self.inspected())
                self.assertIn("The record is old.", window.status.text())

    def test_a_window_without_a_project_asks_for_one(self):
        from autopcb.desktop import Desktop

        folder = tempfile.TemporaryDirectory(prefix="autopcb-window-")
        self.addCleanup(folder.cleanup)
        window = Desktop(Path(folder.name), None, None)
        self.addCleanup(window.close)
        self.assertEqual(window.places.word(window.places.current), "Route")
        self.assertIn("Open a KiCad project", window.project_label.text())
        self.assertTrue(window.open_button.property("primary"))
        self.assertIn("Open a KiCad project", window.before.hint)
        with patch.object(window, "_launch"):
            window.select_project(Path(folder.name) / "board.kicad_pro")
        self.assertFalse(window.open_button.property("primary"))
        self.assertIn("appears here once it is loaded", window.before.hint)
        with patch.object(window.before, "show_board"):
            window.show_saved(self.inspected())
        self.assertNotIn("once it is loaded", window.before.hint)

    def test_a_long_file_name_does_not_widen_the_window(self):
        from autopcb.desktop import Desktop

        folder = tempfile.TemporaryDirectory(prefix="autopcb-window-")
        self.addCleanup(folder.cleanup)
        widths = []
        for name in ("Sensor", "Temperature sensor " * 8):
            window = Desktop(Path(folder.name), None, None)
            self.addCleanup(window.close)
            window.location = Path(f"{name}.kicad_pro")
            with patch.object(window.before, "show_board"):
                window.show_saved(self.inspected())
            widths.append(window.minimumSizeHint().width())
        self.assertEqual(widths[0], widths[1])

    def test_the_help_menu_tells_the_licenses_and_where_their_texts_are(self):
        from autopcb.about import About
        from autopcb.desktop import Desktop

        folder = tempfile.TemporaryDirectory(prefix="autopcb-window-")
        self.addCleanup(folder.cleanup)
        window = Desktop(Path(folder.name), None, None)
        self.addCleanup(window.close)
        (entry,) = window.menuBar().actions()[-1].menu().actions()
        self.assertEqual(entry.text(), "About AutoPCB")
        with patch.object(self.widgets.QMessageBox, "about") as shown:
            entry.trigger()
        text = shown.call_args.args[-1]
        for part in (
            About.COPYRIGHT,
            "GNU General Public License, version 3 or later",
            "without any warranty",
            "Qt under the GNU Lesser General Public License, version 3",
            About.SOURCE,
            *map(str, About.license_texts()),
        ):
            self.assertIn(part, text)

    def test_routing_a_board_that_a_silent_kicad_has_open_needs_a_yes(self):
        from autopcb import desktop

        with tempfile.TemporaryDirectory(prefix="autopcb-window-") as folder:
            window = desktop.Desktop(Path(folder), None, None)
            self.addCleanup(window.close)
            window.location = Path(folder) / "board.kicad_pro"
            lock = Path(folder) / "~board.kicad_pcb.lck"
            for locked, windows, answer, asked, started in (
                (False, [], None, False, True),
                (True, ["window"], None, False, True),
                (True, [], "Route anyway", True, True),
                (True, [], "Cancel", True, False),
            ):
                with self.subTest(locked=locked, windows=windows, answer=answer):
                    lock.write_text("") if locked else lock.unlink(missing_ok=True)
                    questions = []

                    def choose(box):
                        """Press the button with the given name."""
                        questions.append(box.text() + box.informativeText())
                        for button in box.buttons():
                            if button.text().replace("&", "") == answer:
                                button.click()

                    with (
                        patch.object(
                            desktop.OpenBoards, "__call__", return_value=windows
                        ),
                        patch.object(self.widgets.QMessageBox, "exec", choose),
                        patch.object(window, "start", return_value=True) as start,
                    ):
                        window.preview_route()
                    self.assertEqual(len(questions), asked)
                    self.assertEqual(start.called, started)
                    if asked:
                        self.assertIn("save your changes in KiCad", questions[0])
                        self.assertIn(str(lock), questions[0])

    def test_resuming_says_that_it_keeps_the_parts_in_place(self):
        from autopcb.desktop import Desktop

        folder = tempfile.TemporaryDirectory(prefix="autopcb-window-")
        self.addCleanup(folder.cleanup)
        window = Desktop(Path(folder.name), None, None)
        self.addCleanup(window.close)
        said = "Resume keeps the parts in place"
        for first, then, expected in (
            (False, False, False),
            (False, True, True),
            (True, True, False),
        ):
            with self.subTest(first=first, then=then):
                with patch.object(window, "start", return_value=True):
                    window.status.clear()
                    window.move_parts.setChecked(first)
                    window.preview_route()
                    window.run_id = "run"
                    window.move_parts.setChecked(then)
                    window.resume_preview()
                self.assertEqual(said in window.status.text(), expected)
                self.assertEqual(window.parts_fixed, not first)

    def test_a_cancelled_search_leaves_what_is_known_of_the_run_before(self):
        from autopcb.desktop import Desktop

        folder = tempfile.TemporaryDirectory(prefix="autopcb-window-")
        self.addCleanup(folder.cleanup)
        window = Desktop(Path(folder.name), None, None)
        self.addCleanup(window.close)
        for moves in (False, True):
            with (
                self.subTest(moves=moves),
                patch.object(window, "start", return_value=True),
            ):
                window.move_parts.setChecked(moves)
                window.preview_route()
                window.run_id = "run"
                window.move_parts.setChecked(not moves)
                window.preview_route()
                window.action, window.latest = "route", None
                window.stopped("Job cancelled.")
                self.assertEqual(window.parts_fixed, not moves)

    @staticmethod
    def inspected(opens=0, *, older=False, schematic=True) -> dict:
        """An inspect report of a board with some open connections."""
        geometry = {
            "open_connections": opens,
            "older_format": older,
            "outline": [[[20, 20], [55, 20], [55, 45.4], [20, 45.4]]],
        }
        inputs = {"amp.kicad_pcb": str(opens)}
        return {"geometry": geometry, "schematic": schematic, "inputs": inputs}

    def test_a_loaded_board_tells_whether_it_can_be_routed(self):
        from autopcb.desktop import Desktop

        folder = tempfile.TemporaryDirectory(prefix="autopcb-window-")
        self.addCleanup(folder.cleanup)
        window = Desktop(Path(folder.name), None, None)
        self.addCleanup(window.close)
        self.assertFalse(window.preview_button.isEnabled())
        window.location = Path(folder.name) / "amp.kicad_pro"
        for report, told, routable in (
            (self.inspected(164), "It has 164 open connections.", True),
            (self.inspected(1), "It has 1 open connection.", True),
            (self.inspected(5, older=True), "An older KiCad saved this board", True),
            (self.inspected(5, schematic=False), "no schematic amp.kicad_sch", False),
        ):
            with self.subTest(told=told), patch.object(window.before, "show_board"):
                window.show_saved(report)
                self.assertIn(told, window.status.text())
                self.assertEqual(window.preview_button.isEnabled(), routable)
                self.assertIn("open connection", window.before_title.text())

    def test_a_board_in_a_write_protected_folder_is_told_before_it_is_routed(self):
        from autopcb.desktop import Desktop

        folder = tempfile.TemporaryDirectory(prefix="autopcb-window-")
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        window = Desktop(root, None, None)
        self.addCleanup(window.close)
        # A missing folder takes no new file either, not even from an administrator, and
        # Windows calls every folder writable.
        for place, protected in ((root, False), (root / "missing", True)):
            with (
                self.subTest(protected=protected),
                patch.object(window.before, "show_board"),
                patch("os.access", return_value=True),
            ):
                window.location = place / "amp.kicad_pro"
                window.show_saved(self.inspected(3))
                told = "write-protected" in window.status.text()
                self.assertEqual(told, protected)
        self.assertEqual(list(root.iterdir()), [])

    def test_a_write_protected_board_with_an_apply_to_undo_is_not_to_be_copied(self):
        window = self._window()
        window.location = window.location / "missing" / "amp.kicad_pro"
        step = {
            "preimage": "before.kicad_pcb",
            "applied_at": "2026-12-30T10:00:00+00:00",
        }
        with patch.object(window.before, "show_board"):
            window.show_saved({**self.inspected(3), "undo": None})
            self.assertIn("open the copy", window.status.text())
            window.show_saved({**self.inspected(3), "undo": step})
        told = window.status.text()
        # A copy is another project to AutoPCB, with nothing to undo.
        self.assertNotIn("open the copy", told)
        self.assertIn("Make the folder writable", told)

    def test_the_open_dialog_starts_at_home_until_a_hidden_workspace_has_a_project(
        self,
    ):
        from autopcb import desktop

        folder = tempfile.TemporaryDirectory(prefix="autopcb-window-")
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        window = desktop.Desktop(root, None, None)
        self.addCleanup(window.close)
        with patch.object(
            desktop.QFileDialog, "getOpenFileName", return_value=("", "")
        ) as dialog:
            window.open_project()
            self.assertEqual(dialog.call_args.args[2], str(root))
            with patch.object(desktop, "UserData", return_value=lambda: root):
                window.open_project()
                self.assertEqual(dialog.call_args.args[2], str(Path.home()))
                (root / "amp.kicad_pro").write_text("{}", encoding="utf-8")
                window.open_project()
                self.assertEqual(dialog.call_args.args[2], str(root))

    def test_the_reasons_of_other_nets_come_before_those_of_pairs(self):
        from autopcb.desktop import Desktop

        folder = tempfile.TemporaryDirectory(prefix="autopcb-window-")
        self.addCleanup(folder.cleanup)
        window = Desktop(Path(folder.name), None, None)
        self.addCleanup(window.close)
        pairs = {f"D{n}": f"differential pair {n}: no way" for n in range(4)}
        window.route_ready(
            {
                "run_id": "run",
                "status": "stalled",
                "saved_board_opens": 5,
                "best_preview_opens": 5,
                "blocked_nets": {**pairs, "SIGNAL": "update the board"},
            }
        )
        self.assertIn(
            "update the board; differential pair 0: no way; "
            "differential pair 1: no way and 2 more",
            window.status.text(),
        )
        note = {"policy_notes": ["include_nets is ignored"]}
        self.assertEqual(Desktop.why_open(note), "include_nets is ignored.")

    def test_an_exported_package_lists_what_is_left_before_production(self):
        from autopcb.desktop import Desktop

        folder = tempfile.TemporaryDirectory(prefix="autopcb-window-")
        self.addCleanup(folder.cleanup)
        window = Desktop(Path(folder.name), None, None)
        self.addCleanup(window.close)
        for blockers in (["Review it."], []):
            with self.subTest(blockers=blockers):
                window.exported(
                    {"package": folder.name, "blockers": blockers, "artifacts": {}}
                )
                left = window.exports.toPlainText().split("\n\n")[1].splitlines()
                self.assertEqual(
                    left,
                    [
                        "Before production:",
                        *(f"  • {blocker}" for blocker in blockers),
                        f"  • {window.UNTESTED}",
                    ],
                )

    def _window(self):
        """A window on a folder without a project, closed when the test ends."""
        from autopcb.desktop import Desktop

        folder = tempfile.TemporaryDirectory(prefix="autopcb-window-")
        self.addCleanup(folder.cleanup)
        window = Desktop(Path(folder.name).resolve(), None, None)
        self.addCleanup(window.close)
        return window

    def test_a_loaded_board_offers_the_preview_of_an_earlier_run(self):
        window = self._window()
        window.location = window.location / "amp.kicad_pro"
        kept = {
            "run_id": "a" * 32,
            "status": "paused",
            "saved_board_opens": 9,
            "best_preview_opens": 3,
            "keep_placement": False,
            "ended_at": "2026-12-30T10:00:00+00:00",
        }
        empty = {"before": {}, "after": {}, "moved_parts": [], "measured": {}}
        compared = {
            **empty,
            "pairs_side_by_side": [],
            "pairs_as_tracks": [],
            "rules_left_to_kicad": [],
        }
        for status, again in (("paused", True), ("preview_zero_opens", False)):
            order = []

            def start(action, callback, *options):
                """Note the job that the window starts."""
                order.append((action, callback, *options))
                return True

            loaded = {**self.inspected(9), "kept_preview": {**kept, "status": status}}
            with (
                self.subTest(status=status),
                patch.object(window, "start", start),
                patch.object(
                    window.before, "show_board", lambda board: order.append(board)
                ),
            ):
                window.reviewed = None
                window.show_saved(loaded)
                board, (action, callback, run_id) = order
                self.assertEqual(board, loaded["geometry"])
                self.assertEqual((action, run_id), ("compare", kept["run_id"]))
                callback(compared)
                self.assertTrue(window.apply_button.isEnabled())
                self.assertEqual(window.resume.isEnabled(), again)
                self.assertFalse(window.parts_fixed)
                self.assertIn("An earlier run left this preview", window.status.text())
                self.assertIn("2026-12-", window.status.text())
                self.assertIn("3 of 9 open connections remain", window.status.text())
                del order[:]
                window.show_saved(loaded)
                self.assertEqual(order, [loaded["geometry"]])

    def test_an_apply_can_be_undone_and_says_what_it_did(self):
        window = self._window()
        window.location = window.location / "amp.kicad_pro"
        self.assertFalse(window.undo_button.isEnabled())
        self.assertIn("no Apply to undo", window.undo_button.toolTip())
        step = {
            "preimage": str(window.location.parent / "first.kicad_pcb"),
            "applied_at": "2026-12-30T10:00:00.500000+00:00",
        }
        kept = {
            "run_id": "a" * 32,
            "status": "preview_zero_opens",
            "saved_board_opens": 9,
            "best_preview_opens": 0,
            "keep_placement": True,
            "ended_at": "2026-12-30T10:00:00+00:00",
        }
        undone = {
            "status": "undone",
            "applied_at": step["applied_at"],
            "preimage": str(window.location.parent / "second.kicad_pcb"),
            "record_error": None,
        }
        with (
            patch.object(window, "start", return_value=True) as start,
            patch.object(window.before, "show_board"),
        ):
            window.show_saved({**self.inspected(0), "undo": step})
            self.assertTrue(window.undo_button.isEnabled())
            self.assertRegex(window.undo_button.toolTip(), r"Apply of 2026-12-\d\d \d")
            window.undo_button.click()
            start.assert_called_once_with("undo", window.undone, "first.kicad_pcb")

            for shown, error, window_text in (
                (None, None, ""),
                (True, None, "KiCad shows it."),
                (False, "The record is old.", "Choose File > Revert in KiCad now"),
            ):
                with self.subTest(shown=shown):
                    window.undone(
                        {**undone, "shown_in_kicad": shown, "record_error": error}
                    )
                    self.assertFalse(window.undo_button.isEnabled())
                    action, loaded = start.call_args.args
                    self.assertEqual(action, "inspect")
                    loaded({**self.inspected(9), "kept_preview": kept, "undo": None})
                    action, compared, run_id = start.call_args.args
                    self.assertEqual((action, run_id), ("compare", kept["run_id"]))
                    compared(
                        {
                            "before": {},
                            "after": {},
                            "moved_parts": [],
                            "pairs_side_by_side": [],
                            "pairs_as_tracks": [],
                            "rules_left_to_kicad": [],
                            "measured": {},
                        }
                    )
                    told = window.status.text()
                    self.assertRegex(told, r"^The board from before the Apply of 2026")
                    self.assertIn("is kept as second.kicad_pcb in", told)
                    self.assertIn("The preview is still there. All 9 open", told)
                    self.assertNotIn("An earlier run left", told)
                    self.assertIn(window_text, told)
                    self.assertIn(error or "", told)
                    self.assertTrue(window.apply_button.isEnabled())

    def _offered_preview(self):
        """A window that offers to apply a preview of a project's board, the board and
        the jobs that the window has started, which do not run.
        """
        window = self._window()
        entry = window.location / "amp.kicad_pro"
        entry.write_text("{}", encoding="utf-8")
        board = entry.with_suffix(".kicad_pcb")
        board.write_text("(kicad_pcb)", encoding="utf-8")
        window.location = entry
        started = []

        def start(*job):
            """Note the job that the window starts."""
            started.append(job)
            return True

        for part, name, stand_in in (
            (window, "start", start),
            (window.before, "show_board", lambda _board: None),
            (window.after, "show_board", lambda _board: None),
        ):
            patcher = patch.object(part, name, stand_in)
            patcher.start()
            self.addCleanup(patcher.stop)
        window.route_ready(
            {
                "run_id": "a" * 32,
                "status": "paused",
                "saved_board_opens": 9,
                "best_preview_opens": 3,
            }
        )
        _action, compared, _run = started[-1]
        compared(
            {
                "before": {},
                "after": {},
                "moved_parts": [],
                "pairs_side_by_side": [],
                "pairs_as_tracks": [],
                "rules_left_to_kicad": [],
                "measured": {},
            }
        )
        self.assertTrue(window.apply_button.isEnabled())
        return window, board, started

    def test_a_board_saved_outside_takes_apply_away_from_an_older_preview(self):
        window, board, started = self._offered_preview()
        os.utime(board, (0, 0))  # Saving the same content again is no change.
        self.qtest.qWait(1500)
        self.assertTrue(window.apply_button.isEnabled())

        board.write_text("(kicad_pcb (moved))", encoding="utf-8")
        deadline = monotonic() + 10
        while window.apply_button.isEnabled() and monotonic() < deadline:
            self.qtest.qWait(50)
        self.assertFalse(window.apply_button.isEnabled())
        self.assertFalse(window.resume.isEnabled())
        self.assertTrue(window.preview_button.property("primary"))
        told = "amp.kicad_pcb changed after this preview was made"
        self.assertIn(told, window.status.text())
        self.assertIn("Press Preview routing", window.status.text())
        action, loaded = started[-1]
        self.assertEqual(action, "inspect")
        loaded(self.inspected(4))
        self.assertIn(told, window.status.text())

    def test_a_file_that_appears_after_a_preview_takes_apply_away(self):
        for name in (
            "amp.kicad_dru",
            "autopcb.project.json",
            "fp-lib-table",
            "data/STACKUP_CURRENT.json",
            "design/POWER_LOAD_BUDGET.csv",
            "config/autopcb.json",
        ):
            with self.subTest(name=name):
                window, board, _started = self._offered_preview()
                new = board.parent / name
                new.parent.mkdir(exist_ok=True)
                new.write_text("{}", encoding="utf-8")
                self.assertFalse(window.check_preview())
                self.assertFalse(window.apply_button.isEnabled())
                self.assertIn(f"{new.name} changed", window.status.text())

    def test_an_earlier_preview_that_fits_again_is_told_apart_from_the_stale_one(self):
        window, board, started = self._offered_preview()
        board.write_text("(kicad_pcb (moved))", encoding="utf-8")
        self.assertFalse(window.check_preview())
        _action, loaded = started[-1]
        kept = {
            "run_id": "b" * 32,
            "status": "paused",
            "saved_board_opens": 9,
            "best_preview_opens": 2,
            "keep_placement": True,
            "ended_at": "2026-12-30T10:00:00+00:00",
        }
        loaded({**self.inspected(9), "kept_preview": kept})
        _action, compared, _run = started[-1]
        compared(
            {
                "before": {},
                "after": {},
                "moved_parts": [],
                "pairs_side_by_side": [],
                "pairs_as_tracks": [],
                "rules_left_to_kicad": [],
                "measured": {},
            }
        )
        told = window.status.text()
        self.assertIn("amp.kicad_pcb changed, so the preview on screen was taken", told)
        self.assertIn("An earlier run left this preview on 2026-12-30", told)
        self.assertNotIn("cannot be applied", told)
        self.assertNotIn("still there", told)
        self.assertTrue(window.apply_button.isEnabled())

    def test_a_cancelled_run_without_a_better_board_leaves_no_preview_half(self):
        window = self._window()
        with patch.object(window.after, "show_board"):
            window.show_preview(self.board(10))  # The board of the running preview.
            window.action = "route"
            window.latest = {"run_id": "a" * 32, "saved_opens": 9, "preview_opens": 9}
            window.stopped(window.CANCELLED)
        self.assertTrue(window.preview_panel.isHidden())
        self.assertEqual(window.after_title.text(), "Preview")

    def test_apply_looks_at_the_board_once_more(self):
        window, board, started = self._offered_preview()
        board.unlink()
        with patch.object(window, "_may_save", return_value=True) as asked:
            window.apply_preview()
        asked.assert_not_called()
        self.assertNotIn("apply", [job[0] for job in started])
        self.assertIn("amp.kicad_pcb changed", window.status.text())

    @staticmethod
    def verified(opens=0, findings=()) -> dict:
        """A verify report of the board that ``inspected`` reports."""
        return {
            "status": "blocked",
            "native": {
                "open_connections": opens,
                "passed": False,
                "findings": findings,
            },
            "inputs": {"amp.kicad_pcb": str(opens)},
        }

    def test_the_verdict_tells_its_age_and_whether_the_files_have_changed(self):
        window = self._window()
        window.location = window.location / "amp.kicad_pro"
        changed = "The files have changed since this check"
        with patch.object(window.before, "show_board"):
            window.show_saved(self.inspected(9))
            window.findings_ready(self.verified(9))
            told = window.verdict.text()
            self.assertRegex(told, r"^9 open connections .*checked \d{4}-\d\d-\d\d \d")
            self.assertNotIn(changed, told)
            with patch.object(window, "_launch"):
                window.start("verify")
                self.assertTrue(window.verdict.text().startswith("Checking…"))
                window.cancelled = True
                window.finished(0, None)
            self.assertEqual(window.verdict.text(), told)
            window.show_saved(self.inspected(4))
            self.assertIn(changed, window.verdict.text())
            window.show_saved(self.inspected(9))
            self.assertEqual(window.verdict.text(), told)

    def test_a_check_of_newer_files_loads_the_board_again(self):
        window = self._window()
        window.location = window.location / "amp.kicad_pro"
        with (
            patch.object(window.before, "show_board"),
            patch.object(window, "start") as start,
        ):
            window.findings_ready(self.verified(4))
            window.show_saved(self.inspected(4))
            window.findings_ready(self.verified(4))
            start.assert_not_called()
            window.reviewed = ("a" * 32, 9, 4)
            window.findings_ready(self.verified(9))
            start.assert_not_called()
            window.reviewed = None
            window.say("The saved board is not ready for production yet.")
            window.findings_ready(self.verified(9))
            action, loaded = start.call_args.args
            self.assertEqual(action, "inspect")
            loaded(self.inspected(9))
            self.assertIn("not ready for production", window.status.text())
            self.assertNotIn("changed", window.verdict.text())

    def test_one_click_on_a_finding_shows_its_place(self):
        window = self._window()
        window.show()
        places = [{"x": 30.0, "y": 25.0}], [{"x": 40.0, "y": 26.0}]
        found = {"severity": "warning", "description": "Silkscreen over copper"}
        board = [
            {**found, "check": "violations", "positions_mm": place} for place in places
        ]
        sheet = {
            "check": "erc",
            "severity": "error",
            "description": "Pin not connected",
            "positions_mm": places[0],
        }
        window.findings_ready(self.verified(9, [*board, sheet]))
        window.before.scene().addRect(20, 20, 35, 25)
        error, group = map(window.findings.topLevelItem, range(2))
        self.assertEqual(error.text(0), "Error · Schematic")
        self.assertEqual(group.text(0), "Warning · Board")
        view, left = window.findings, self.qt.Qt.MouseButton.LeftButton

        def click(item):
            """Click the message of a finding on the Verify tab."""
            window.places.show_page(3)
            place = view.visualItemRect(item).center()
            place.setX(view.columnViewportPosition(1) + 5)
            self.qtest.mouseClick(view.viewport(), left, pos=place)

        click(error)
        self.assertEqual(window.places.current, 3)
        self.assertEqual(
            window.status.text(),
            "This place is on the schematic. Open it in KiCad.",
        )
        click(group)
        self.assertEqual(window.places.current, 2)
        marked = window.before.highlight.rect().center()
        self.assertAlmostEqual(marked.x(), 30.0)
        self.assertAlmostEqual(marked.y(), 25.0)
        # A double-click on the list ends on one of the drawings, which then stay there.
        drawings = window.before.viewport(), window.after.viewport()
        for drawing in drawings:
            self.qtest.mouseDClick(drawing, left)
            self.assertFalse(window.before.fitted)
        self.qtest.qWait(self.app.doubleClickInterval() + 50)
        for drawing in drawings:
            window.before.fitted = False
            self.qtest.mouseDClick(drawing, left)
            self.assertTrue(window.before.fitted)

    def test_a_located_place_stands_out_on_every_colour(self):
        from autopcb.board_view import BoardView

        view = BoardView("Empty")
        self.addCleanup(view.close)
        view.scene().addRect(0, 0, 100, 50)
        view.locate(30, 20)
        ring = view.highlight
        (dark,) = ring.childItems()
        self.assertEqual(dark.rect(), ring.rect())
        self.assertGreater(dark.pen().widthF(), ring.pen().widthF())
        self.assertLess(dark.pen().color().lightness(), 60)
        self.assertGreater(ring.pen().color().lightness(), 200)
        self.assertTrue(
            dark.flags() & dark.GraphicsItemFlag.ItemStacksBehindParent,
        )

    def _dressed_window(self, text=1):
        """A shown window with the look of AutoPCB, which the test takes back.

        Inputs:
            text: How many times the usual size the text has.
        """
        from autopcb.desktop import DesktopLauncher

        font, style = self.app.font(), self.app.styleSheet()
        self.addCleanup(self.app.setStyleSheet, style)
        self.addCleanup(self.app.setFont, font)
        DesktopLauncher.dress(self.app)
        sized = re.sub(
            r"font-size: (\d+)px",
            lambda size: f"font-size: {text * int(size[1])}px",
            self.app.styleSheet(),
        )
        self.app.setStyleSheet(sized)
        larger = self.app.font()
        larger.setPointSizeF(larger.pointSizeF() * text)
        self.app.setFont(larger)
        window = self._window()
        window.show()
        self.app.processEvents()
        return window

    def assertFingerSized(self, size, what):
        """Check that something to press is at least 48 by 48 pixels."""
        self.assertGreaterEqual(min(size.width(), size.height()), 48, what)

    def test_everything_that_is_pressed_is_at_least_48_by_48_pixels(self):
        window = self._dressed_window()
        window.show_preview(self.board(10))
        found = {"check": "violations", "severity": "warning", "positions_mm": []}
        window.findings_ready(
            self.verified(9, [{**found, "description": "Silk"} for _ in range(2)])
        )
        pressed = set()
        for index in range(len(window.places.buttons)):
            window.places.show_page(index)
            self.app.processEvents()
            for button in window.findChildren(self.widgets.QAbstractButton):
                if button.isVisible():
                    self.assertFingerSized(button.size(), button.text())
                    pressed.add(button.text())
        self.assertLess({"Cancel job", "Route", "Apply preview", "Undo apply"}, pressed)
        self.assertIn(window.move_parts.text(), pressed)

        window.places.show_page(window.VERIFY)
        tree = window.findings
        group = tree.topLevelItem(0)
        group.setExpanded(True)
        self.app.processEvents()
        for item in (group, group.child(1)):
            self.assertGreaterEqual(tree.visualItemRect(item).height(), 48)
        self.assertGreaterEqual(tree.indentation(), 48)

        bar = window.menuBar()
        for entry in bar.actions():
            self.assertFingerSized(bar.actionGeometry(entry).size(), entry.text())
            menu = entry.menu()
            menu.resize(menu.sizeHint())
            for action in menu.actions():
                size = menu.actionGeometry(action).size()
                self.assertFingerSized(size, action.text())

        buttons = self.widgets.QMessageBox.StandardButton
        box = self.widgets.QMessageBox(window)
        box.setStandardButtons(buttons.Save | buttons.Cancel)
        dialog = self.widgets.QInputDialog(window)
        for shown in (box, dialog):
            shown.show()
            self.addCleanup(shown.close)
            self.app.processEvents()
            for part in shown.findChildren(self.widgets.QPushButton):
                self.assertFingerSized(part.size(), part.text())
        field = dialog.findChild(self.widgets.QLineEdit)
        self.assertGreaterEqual(field.height(), 48)

    def assertNothingCutOff(self, window):
        """Check that what the window shows lies inside it and has room for its text."""
        widgets = self.widgets
        area = window.area
        self.assertLessEqual(area.widget().width(), area.viewport().width())
        for part in window.findChildren(widgets.QWidget):
            if not part.isVisible() or part.window() is not window:
                continue
            where = part.mapTo(window, self.qt.QPoint(0, 0)).x()
            kind = type(part).__name__
            if isinstance(part, (widgets.QAbstractButton, widgets.QLabel)):
                told = f"{kind} {part.text()!r}"
                self.assertGreaterEqual(where, 0, told)
                self.assertLessEqual(where + part.width(), window.width(), told)
            if isinstance(part, widgets.QLabel) and part.wordWrap():
                needed = part.heightForWidth(part.width())
                self.assertLessEqual(needed, part.height(), told)
                self.assertLessEqual(part.minimumSizeHint().width(), part.width(), told)
            if isinstance(part, widgets.QPushButton):
                lines = part.lines(part.width()).split("\n")
                longest = max(map(part.fontMetrics().horizontalAdvance, lines))
                self.assertLess(longest, part.width(), told)
                needed = part.heightForWidth(part.width())
                self.assertLessEqual(needed, part.height(), told)
            if isinstance(part, widgets.QToolButton):
                words = part.fontMetrics().horizontalAdvance(part.text())
                self.assertLess(words, part.width(), told)

    def boxes(self) -> bool:
        """Whether Qt has no font and draws every letter as a box as wide as it is
        high, which is more than half as wide again as a letter of the window's font.
        """
        metrics = self.widgets.QApplication.fontMetrics()
        return metrics.horizontalAdvance("i") == metrics.horizontalAdvance("m")

    def test_the_window_holds_at_320_pixels_also_with_twice_the_text_size(self):
        finding = {"check": "violations", "severity": "warning", "positions_mm": []}
        for text in (1,) if self.boxes() else (1, 2):
            window = self._dressed_window(text)
            window.location = (
                window.location / "temperature_sensor_board_rev_two.kicad_pro"
            )
            with patch.object(window.before, "show_board"):
                window.show_saved(self.inspected(9))
            window.show_preview(self.board(10))
            window.say(
                "The replaced board is kept as before.kicad_pcb in "
                r"C:\Users\someone\AppData\Local\AutoPCB\Workspace\results\preimages."
            )
            window.findings_ready(
                self.verified(9, [{**finding, "description": "Silkscreen over copper"}])
            )
            window.requirements.setPlainText("Two relays")
            window.resize(320, 640)
            for _ in range(3):
                self.app.processEvents()
            self.assertEqual(window.width(), 320, window.minimumSizeHint())
            for index in range(len(window.places.buttons)):
                with self.subTest(text=text, place=window.places.word(index)):
                    window.places.show_page(index)
                    for _ in range(3):
                        self.app.processEvents()
                    self.assertNothingCutOff(window)
            window.requirements.clear()

    def test_a_long_finding_is_shown_whole_in_three_columns_too(self):
        window = self._dressed_window()
        # Room for three columns in the letters of any font.
        window.resize(max(800, 100 * window.fontMetrics().averageCharWidth() + 10), 700)
        window.places.show_page(window.VERIFY)
        said = "A short circuit between two nets that the copper of a track joins " * 4
        found = {"check": "violations", "severity": "error", "description": said}
        window.findings_ready(self.verified(1, [{**found, "positions_mm": []}]))
        for _ in range(3):
            self.app.processEvents()
        tree = window.findings
        self.assertFalse(tree.header().isHidden())
        self.assertTrue(tree.wordWrap())
        row = tree.visualItemRect(tree.topLevelItem(0))
        room = self.qt.QRect(0, 0, tree.columnWidth(1), 10_000)
        wrap = self.qt.Qt.TextFlag.TextWordWrap
        metrics = tree.fontMetrics()
        taken = metrics.boundingRect(room, wrap, said).height()
        lines = (taken + metrics.leading()) // metrics.lineSpacing()
        self.assertGreater(lines, 3)  # More than a row of 48 pixels holds.
        self.assertGreaterEqual(row.height(), lines * metrics.height())

    def test_large_text_moves_the_places_down_before_anything_is_cut_off(self):
        window = self._dressed_window(1 if self.boxes() else 2)
        # A name without a place to break it, which the header has to hold whole.
        window.location /= "TemperatureSensorControllerBoardRevisionB.kicad_pro"
        with patch.object(window.before, "show_board"):
            window.show_saved(self.inspected(9))
        window.show_preview(self.board(10))
        window.show_counts(9, 0)
        for width in (320, 600, 640, 700, 750, 800):
            window.resize(width, 700)
            for index in range(len(window.places.buttons)):
                with self.subTest(width=width, place=window.places.word(index)):
                    window.places.show_page(index)
                    for _ in range(3):
                        self.app.processEvents()
                    self.assertNothingCutOff(window)

    def test_a_narrow_window_has_its_places_at_the_bottom_and_one_drawing(self):
        window = self._dressed_window()
        window.show_preview(self.board(10))
        places, left = window.places, self.qt.Qt.MouseButton.LeftButton

        def settle(width):
            """Give the window a width and let it lay itself out."""
            window.resize(width, 700)
            for _ in range(3):
                self.app.processEvents()

        def drawn():
            """Which of the two drawings are on screen."""
            panels = window.saved_panel, window.preview_panel
            return [panel.isVisible() for panel in panels]

        settle(560)
        self.assertGreaterEqual(places.bar.y(), window.area.geometry().bottom())
        self.assertEqual(len({button.y() for button in places.buttons}), 1)
        self.assertEqual(drawn(), [False, True])
        saved, preview = window.drawing_buttons
        self.assertEqual((saved.text(), preview.text()), ("Saved", "Preview"))
        self.qtest.mouseClick(saved, left)
        self.assertEqual(drawn(), [True, False])
        self.assertTrue(saved.isChecked())
        self.qtest.mouseClick(preview, left)
        self.assertEqual(drawn(), [False, True])

        # A finding marks its place on the saved board, which then shows.
        place = {"x": 3.0, "y": 4.0}
        said = "A short circuit between two nets that the copper of a track joins " * 2
        found = {"check": "violations", "severity": "error", "description": said}
        window.findings_ready(self.verified(1, [{**found, "positions_mm": [place]}]))
        places.show_page(window.VERIFY)
        self.app.processEvents()
        tree = window.findings
        row = tree.topLevelItem(0)
        self.assertTrue(tree.header().isHidden())
        # Severity, finding and place are written below each other in one cell.
        written = "\n".join(row.text(column) for column in range(3))
        room = tree.visualItemRect(row).adjusted(0, 0, 0, 10_000)
        metrics = tree.fontMetrics()
        wrap = self.qt.Qt.TextFlag.TextWordWrap
        taken = metrics.boundingRect(room, wrap, written).height()
        lines = (taken + metrics.leading()) // metrics.lineSpacing()
        self.assertGreaterEqual(
            tree.visualItemRect(row).height(), lines * metrics.height()
        )
        self.qtest.mouseClick(
            tree.viewport(), left, pos=tree.visualItemRect(row).center()
        )
        self.assertEqual(places.current, window.ROUTE)
        self.assertEqual(drawn(), [True, False])

        # Room for both drawings and three columns, in the letters of any font.
        settle(max(800, 100 * window.fontMetrics().averageCharWidth() + 10))
        self.assertLessEqual(places.bar.geometry().right(), window.area.x())
        self.assertEqual(drawn(), [True, True])
        self.assertFalse(saved.isVisible())
        places.show_page(window.VERIFY)
        self.assertFalse(tree.header().isHidden())

    def test_the_whole_row_of_the_box_can_be_pressed(self):
        window = self._dressed_window()
        box = window.move_parts
        for height in (2, box.height() - 3):
            was = box.isChecked()
            place = self.qt.QPoint(box.width() - 3, height)
            self.qtest.mouseClick(box, self.qt.Qt.MouseButton.LeftButton, pos=place)
            self.assertNotEqual(box.isChecked(), was)

    def test_the_window_links_to_the_guide_for_the_review(self):
        from autopcb import desktop

        window = self._window()
        report = {
            **self.verified(),
            "electrical_review_blocker": ElectricalReview.MISSING,
        }
        output = json.dumps(report).encode()
        window.callbacks["verify"], window.action = window.findings_ready, "verify"
        with patch.object(window.process, "readAllStandardOutput", return_value=output):
            window.finished(0, None)
        text = window.findings.topLevelItem(0).text(1)
        self.assertIn("The guide linked on the Verify tab says how", text)
        self.assertNotIn("autopcb review", text)
        with patch.object(desktop.QDesktopServices, "openUrl") as opened:
            window.guide.click()
        address = opened.call_args.args[0].toString()
        self.assertTrue(address.endswith("#evidence-for-a-checked-export"))

    def test_a_running_job_can_be_cancelled_unless_it_changes_files(self):
        window = self._window()

        def launch(process, *_):
            """Run a job that waits for its end."""
            process.start(sys.executable, ["-I", "-c", "import time; time.sleep(60)"])

        for action, told in (
            ("export", "Wait for the active job or cancel it before closing."),
            ("apply", "Wait until the job has ended, then close."),
            ("undo", "Wait until the job has ended, then close."),
        ):
            with self.subTest(action=action), patch.object(window, "_launch", launch):
                window.start(action)
                self.assertFalse(window.close())
                self.assertEqual(window.status.text(), told)
                self.assertEqual(window.cancel_button.isEnabled(), action == "export")
                window.cancel()
                self._wait_for_job(window)

    def test_closing_keeps_what_is_typed_in_a_draft_of_its_own(self):
        from autopcb.desktop import Desktop

        window = self._window()
        saved, draft = (
            window.workspace.requirements,
            window.workspace.requirements_draft,
        )
        saved.parent.mkdir()
        saved.write_text("Two relays\n", encoding="utf-8")
        window.requirements.setPlainText("Two relays")
        window.requirements.insertPlainText("Three relays\n24 V ")
        with patch.object(self.widgets.QMessageBox, "question") as question:
            self.assertTrue(window.close())
        question.assert_not_called()
        self.assertEqual(saved.read_text(encoding="utf-8"), "Two relays\n")
        typed = draft.read_text(encoding="utf-8").strip()

        again = Desktop(window.location, None, None)
        self.addCleanup(again.close)
        self.assertEqual(again.requirements.toPlainText().strip(), typed)
        self.assertIn("Three relays", typed)
        self.assertFalse(again.unsaved.isHidden())
        again.requirements.undo()
        self.assertEqual(again.requirements.toPlainText(), "Two relays\n")
        self.assertTrue(again.unsaved.isHidden())
        self.assertTrue(again.close())
        self.assertFalse(draft.exists())

    def test_typed_requirements_are_kept_by_themselves(self):
        window = self._window()
        draft = window.workspace.requirements_draft
        window.requirements.insertPlainText("Two relays")
        self.assertFalse(window.unsaved.isHidden())
        deadline = monotonic() + 10
        while not draft.is_file() and monotonic() < deadline:
            self.qtest.qWait(20)
        self.assertEqual(draft.read_text(encoding="utf-8"), "Two relays\n")
        self.assertFalse(window.workspace.requirements.exists())

        # The example is not typed, so it does not take the place of what was typed.
        window.fill_in_example()
        self.assertTrue(window.keep_draft())
        self.assertEqual(draft.read_text(encoding="utf-8"), "Two relays\n")
        with patch.object(window, "_may_save", return_value=True):
            window.save_requirements()
        self.assertFalse(draft.exists())
        self.assertTrue(window.unsaved.isHidden())

    def test_an_unreadable_saved_file_does_not_hide_the_typed_requirements(self):
        from autopcb.desktop import Desktop

        window = self._window()
        saved, draft = (
            window.workspace.requirements,
            window.workspace.requirements_draft,
        )
        saved.parent.mkdir()
        saved.write_bytes("Ein Relais".encode("utf-16"))
        draft.write_text("Two relays\n", encoding="utf-8")
        again = Desktop(window.location, None, None)
        self.addCleanup(again.close)
        self.assertEqual(again.requirements.toPlainText(), "Two relays\n")
        self.assertFalse(again.failed.isHidden())

    def test_closing_asks_when_the_typed_requirements_cannot_be_kept(self):
        answers = self.widgets.QMessageBox.StandardButton
        for answer, closed in ((answers.Cancel, False), (answers.Discard, True)):
            window = self._window()
            window.requirements.insertPlainText("Two relays")
            with (
                self.subTest(closed=closed),
                patch.object(window.draft, "keep", side_effect=OSError("Full disk")),
                patch.object(
                    self.widgets.QMessageBox, "question", return_value=answer
                ) as question,
            ):
                self.assertEqual(window.close(), closed)
                question.assert_called_once()
                self.assertIn("Full disk", window.status.text())
            window.requirements.clear()

    def test_the_main_places_stand_at_the_left_with_an_icon_and_one_word(self):
        window = self._window()
        window.show()
        self.app.processEvents()
        places = window.places
        words = [places.word(index) for index in range(len(places.buttons))]
        self.assertEqual(words, ["Describe", "Proposal", "Route", "Verify", "Export"])
        self.assertLessEqual(places.bar.geometry().right(), window.area.x())
        tops = [button.y() for button in places.buttons]
        self.assertEqual(tops, sorted(set(tops)))
        self.assertEqual(len({button.width() for button in places.buttons}), 1)
        for index, button in enumerate(places.buttons):
            self.assertFalse(button.icon().isNull())
            self.assertIn(f"Ctrl+{index + 1}", button.toolTip())
        first, second = places.buttons[:2]
        window.activateWindow()
        self.assertTrue(self.qtest.qWaitForWindowActive(window))
        places.buttons[window.ROUTE].setFocus()
        places.show_page(window.VERIFY)
        self.assertTrue(places.buttons[window.VERIFY].hasFocus())
        first.click()
        first.setFocus()
        self.qtest.keyClick(first, self.qt.Qt.Key.Key_Down)
        self.assertEqual(places.current, 1)
        self.assertTrue(second.isChecked())

    def test_the_tab_key_goes_from_the_places_down_the_window(self):
        window = self._window()
        window.show()
        window.activateWindow()
        self.assertTrue(self.qtest.qWaitForWindowActive(window))
        window.places.show_page(window.DESCRIBE)
        window.places.buttons[window.DESCRIBE].setFocus()
        seen = []
        while window.status not in seen and len(seen) < 20:
            seen.append(self.app.focusWidget())
            self.qtest.keyClick(seen[-1], self.qt.Qt.Key.Key_Tab)
            seen.append(self.app.focusWidget())
        order = [seen.index(part) for part in (window.requirements, window.status)]
        self.assertEqual(order, sorted(order))
        self.assertLess(seen.index(window.open_button), order[0])

    def test_a_command_key_leaves_the_focus_with_the_place_that_it_shows(self):
        window = self._window()
        window.show()
        window.activateWindow()
        self.assertTrue(self.qtest.qWaitForWindowActive(window))
        window.places.show_page(window.DESCRIBE)
        window.requirements.setFocus()
        control = self.qt.Qt.KeyboardModifier.ControlModifier
        self.qtest.keyClick(window.requirements, self.qt.Qt.Key.Key_3, control)
        self.assertEqual(window.places.current, window.ROUTE)
        self.assertTrue(window.places.buttons[window.ROUTE].hasFocus())

    def _tabbed(self, window):
        """What the Tab key reaches from the button that opens a project."""
        window.open_button.setFocus()
        seen = [window.open_button]
        while len(seen) < 30:
            self.qtest.keyClick(seen[-1], self.qt.Qt.Key.Key_Tab)
            part = self.app.focusWidget()
            if part in seen:
                break
            seen.append(part)
        return seen

    def test_the_tab_key_follows_the_route_tab_as_it_reads_in_either_layout(self):
        window = self._dressed_window()
        window.show_preview(self.board(10))
        window.preview_button.setEnabled(True)
        window.activateWindow()
        self.assertTrue(self.qtest.qWaitForWindowActive(window))
        saved, preview = window.drawing_buttons
        for width in (560, 1280, 560):
            with self.subTest(width=width):
                window.resize(width, 700)
                for _ in range(3):
                    self.app.processEvents()
                seen = self._tabbed(window)
                drawn = [
                    seen.index(part)
                    for part in (window.before, window.after)
                    if part in seen
                ]
                controls = seen.index(window.preview_button)
                if window.narrow:
                    self.assertLess(seen.index(saved), max(drawn))
                    self.assertLess(max(drawn), controls)
                else:
                    self.assertLess(controls, min(drawn))

    def test_the_tab_key_goes_on_from_the_requirements(self):
        window = self._window()
        window.show()
        window.places.show_page(0)
        window.requirements.setFocus()
        self.qtest.keyClick(window.requirements, self.qt.Qt.Key.Key_Tab)
        self.assertEqual(window.requirements.toPlainText(), "")
        self.assertFalse(window.requirements.hasFocus())

    def test_a_screen_reader_gets_a_name_for_every_part(self):
        from PySide6.QtGui import QAccessible

        window = self._window()
        window.show_counts(9, 0)
        for part, name in (
            (window.requirements, "What should the board do?"),
            (window.proposal, "Proposed parts and connections"),
            (window.before, "Saved · 9 open connections"),
            (window.after, "Preview · 0 open connections"),
            (window.findings, window.CHECKS),
            (window.exports, "Fabrication and assembly package"),
            (window.busy, "A job is running"),
            (window.places.bar, "Places"),
            (window.places.buttons[2], "Route"),
            (window.status, "Status"),
            (window.drawing_buttons[1], "Preview"),
        ):
            with self.subTest(name=name):
                read = QAccessible.queryAccessibleInterface(part)
                self.assertEqual(read.text(QAccessible.Text.Name), name)

    def test_common_commands_have_a_key_that_their_tooltip_names(self):
        from PySide6.QtGui import QKeySequence

        window = self._window()
        window.show()
        window.activateWindow()
        self.assertTrue(self.qtest.qWaitForWindowActive(window))
        for number in range(5, 0, -1):
            self.qtest.keyClick(
                window,
                getattr(self.qt.Qt.Key, f"Key_{number}"),
                self.qt.Qt.KeyboardModifier.ControlModifier,
            )
            self.assertEqual(window.places.current, number - 1)
        native = QKeySequence.SequenceFormat.NativeText
        buttons = {
            button.text(): button
            for button in window.findChildren(self.widgets.QPushButton)
        }
        for text, keys in (
            ("Open KiCad project", "Ctrl+O"),
            ("Load saved board", "F5"),
            ("Preview routing", "Ctrl+R"),
        ):
            shortcut = buttons[text].shortcut()
            self.assertEqual(shortcut, QKeySequence(keys))
            self.assertIn(shortcut.toString(native), buttons[text].toolTip())
        self.assertTrue(buttons["Cancel job"].shortcut().isEmpty())

    def test_plus_and_minus_zoom_a_board(self):
        from autopcb.board_view import BoardView

        view = BoardView("Empty")
        self.addCleanup(view.close)
        view.resize(400, 300)
        view.scene().addRect(0, 0, 100, 50)
        view.fit()
        whole = view.transform().m11()
        self.qtest.keyClick(view, self.qt.Qt.Key.Key_Plus)
        self.assertGreater(view.transform().m11(), whole)
        self.assertFalse(view.fitted)
        self.qtest.keyClick(view, self.qt.Qt.Key.Key_Minus)
        self.assertAlmostEqual(view.transform().m11(), whole)

    def test_a_job_that_needs_a_text_or_a_project_says_what_to_do_first(self):
        window = self._window()
        project = "Open a KiCad project first."
        text = "Describe your board first, or press Fill in an example."
        policy = window.menuBar().actions()[0].menu().actions()[0]
        buttons = {
            button.text(): button
            for button in window.findChildren(self.widgets.QPushButton)
        }
        needs = {
            "Propose design": text,
            "Load saved board": project,
            "Run independent verification": project,
            "Export draft package": project,
            "Export checked package": project,
        }
        with patch.object(window, "_launch") as launch:
            for press, told in [
                *((buttons[name].click, told) for name, told in needs.items()),
                (policy.trigger, project),
            ]:
                window.say("")
                press()
                self.assertEqual(window.status.text(), told)
                self.assertFalse(window.failed.isHidden())
            launch.assert_not_called()
            # A window that was started on the folder of one project works with that.
            entry = window.location / "amp.kicad_pro"
            entry.write_text("{}", encoding="utf-8")
            buttons["Run independent verification"].click()
            self.assertEqual(launch.call_args.args[1], "verify")

    def test_a_failure_has_a_sign_and_stands_where_it_happened(self):
        window = self._window()
        self.assertTrue(window.failed.isHidden())

        def ended(action, code):
            """The window after an action ran some Python code."""

            def launch(process, *_):
                """Run the code in place of the job."""
                process.start(sys.executable, ["-I", "-c", code])

            with patch.object(window, "_launch", launch):
                window.start(action, lambda _report: None)
                self._wait_for_job(window)

        ended("inspect", "import sys; sys.exit('No such board')")
        self.assertFalse(window.failed.isHidden())
        self.assertIn("Not done", window.failed.text())
        self.assertEqual(window.before.hint, "No such board")
        ended("doctor", "print('{}')")
        self.assertTrue(window.failed.isHidden())

        window.exported({"package": "old", "blockers": [], "artifacts": {}})
        refused = {"status": "blocked", "error": "Export blocked. Review it."}
        ended("export", f"print({json.dumps(refused)!r}); raise SystemExit(2)")
        self.assertFalse(window.failed.isHidden())
        self.assertIn(refused["error"], window.exports.toPlainText())
        self.assertFalse(window.package_button.isEnabled())

        window.action, window.cancelled = "verify", True
        window.say("")
        window.stopped(window.CANCELLED)
        self.assertTrue(window.failed.isHidden())
        window.say("Not good", failed=True)
        window.notice("Saved.")
        self.assertTrue(window.failed.isHidden())

    def test_the_status_text_can_be_copied(self):
        flags = self._window().status.textInteractionFlags()
        self.assertTrue(flags & self.qt.Qt.TextInteractionFlag.TextSelectableByMouse)

    def test_a_new_project_needs_a_name(self):
        window = self._window()
        window.proposal_file, window.proposal_id = Path("proposal.json"), "id"
        seen = []

        def answer(dialog):
            """Note the button for each name and accept the last one."""
            button = next(
                button
                for button in dialog.findChildren(self.widgets.QPushButton)
                if button.text().replace("&", "") == "Create project"
            )
            for name in ("", " ", "Amp"):
                dialog.setTextValue(name)
                seen.append(button.isEnabled())
            return True

        with (
            patch.object(self.widgets.QInputDialog, "exec", answer),
            patch.object(window, "start") as start,
        ):
            window.create()
        self.assertEqual(seen, [False, False, True])
        self.assertEqual(start.call_args.args[-1], "Amp")
        with (
            patch.object(self.widgets.QInputDialog, "exec", return_value=False),
            patch.object(window, "start") as start,
        ):
            window.create()
        start.assert_not_called()

    def test_one_button_of_a_tab_is_the_next_step(self):
        window = self._window()
        window.show()

        def filled():
            """The buttons that stand out and can be pressed."""
            return [
                button.text()
                for button in window.findChildren(self.widgets.QPushButton)
                if button.isVisible() and button.isEnabled()
                if button.property("primary")
            ]

        steps = {
            0: "Propose design",
            2: "Preview routing",
            3: "Run independent verification",
            4: "Export checked package",
        }
        for tab, step in steps.items():
            window.places.show_page(tab)
            self.assertEqual(filled(), ["Open KiCad project"] if tab else [step])
        board = window.location / "board.kicad_pro"
        board.write_text("{}", encoding="utf-8")
        with patch.object(window, "_launch"):
            window.select_project(board)
        window.preview_button.setEnabled(True)
        for tab, step in steps.items():
            window.places.show_page(tab)
            self.assertEqual(filled(), [step])

    def test_the_first_tabs_say_where_their_content_comes_from(self):
        window = self._window()
        self.assertEqual(window.places.word(1), "Proposal")
        self.assertIn("Describe tab", window.proposal.placeholderText())
        self.assertIn("Run independent verification", window.verdict.text())

    def test_the_window_says_that_it_waits_for_an_answer_of_kicad(self):
        from autopcb import desktop

        window = self._window()
        window.location = window.location / "board.kicad_pro"
        (window.location.parent / "~board.kicad_pcb.lck").touch()
        window.say("The saved board is loaded.")
        seen = []

        def ask(_board):
            """Note what the window shows while KiCad is asked."""
            seen.append(window.status.text())
            return []

        with (
            patch.object(desktop, "OpenBoards", return_value=ask),
            patch.object(self.widgets.QMessageBox, "exec"),
            patch.object(window, "start") as start,
        ):
            window.preview_route()
        self.assertEqual(seen, ["Asking KiCad whether it has the board open…"])
        start.assert_not_called()
        self.assertEqual(window.status.text(), "The saved board is loaded.")

    def test_an_unexpected_error_reaches_the_window(self):
        from autopcb.desktop import UnexpectedError

        window = self._window()
        window.show()
        for stream in (io.StringIO(), None):
            with (
                self.subTest(console=stream is not None),
                patch.object(sys, "stderr", stream),
                patch.object(sys, "excepthook", UnexpectedError(window)),
                patch.object(
                    window, "propose", side_effect=OSError("The disk is full")
                ),
            ):
                window.say("")
                button = self.widgets.QPushButton(window)
                button.clicked.connect(lambda: window.propose())
                button.click()
            self.assertIn("The disk is full", window.status.text())
            self.assertFalse(window.failed.isHidden())
            if stream:
                self.assertIn("Traceback", stream.getvalue())

    def test_requirements_to_verified_draft_package(self):
        from autopcb.desktop import Desktop

        _, requirements, layers = next(
            case for case in REFERENCE_PROJECTS if case[0] == "USB Breakout"
        )
        name = "USB Desktop QA"
        with tempfile.TemporaryDirectory(prefix="autopcb-desktop-qa-") as folder:
            workspace = Path(folder).resolve()
            window = Desktop(workspace, self.native.cli, self.native.python)
            window.show()
            try:
                window.requirements.setPlainText(requirements)
                window.places.show_page(0)
                self._click(window, "Save requirements")
                self.assertEqual(
                    window.workspace.requirements.read_text(encoding="utf-8").strip(),
                    requirements,
                )
                self._click(window, "Propose design")
                self.assertTrue(window.create_button.isEnabled(), window.status.text())
                with patch.object(
                    self.widgets.QInputDialog,
                    "exec",
                    lambda dialog: dialog.setTextValue(name) or True,
                ):
                    self._click(window, "Approve and create KiCad project")
                project = window.workspace.project(window.location)
                storage = window.workspace.storage(project.entry)
                self.assertEqual(
                    project.entry,
                    workspace / "results" / "projects" / name / (name + ".kicad_pro"),
                )
                self.assertIn(f"project is in {project.root}", window.status.text())
                self.assertTrue((storage.config / "autopcb.json").is_file())
                original = SourceSnapshot.capture(project)
                self.assertGreater(
                    len(window.before.scene().items()), 0, window.status.text()
                )

                self._click(window, "Preview routing")
                temporary = window.process.processEnvironment().value("TEMP")
                self.assertEqual(temporary, window.temp.name)
                self.assertTrue(window.apply_button.isEnabled(), window.status.text())
                self.assertFalse(window.resume.isEnabled())
                state_file = storage.results / "autoroute" / (window.run_id + ".json")
                state = json.loads(state_file.read_text(encoding="utf-8"))
                self.assertEqual(state["best_preview_opens"], 0)
                self.assertEqual(state["status"], "preview_zero_opens")
                saved_tracks, preview_tracks = (
                    sum(item.toolTip().endswith(".Cu") for item in view.scene().items())
                    for view in (window.before, window.after)
                )
                self.assertGreater(preview_tracks, saved_tracks)
                original.verify_unchanged()

                answers = self.widgets.QMessageBox.StandardButton
                with patch.object(
                    self.widgets.QMessageBox,
                    "question",
                    side_effect=(answers.Cancel, answers.Save),
                ):
                    self._click(window, "Apply preview")
                    original.verify_unchanged()
                    self._click(window, "Apply preview")
                saved = SourceSnapshot.capture(project)
                self.assertEqual(original.hashes.keys(), saved.hashes.keys())
                self.assertEqual(
                    {
                        name
                        for name in saved.hashes
                        if saved.hashes[name] != original.hashes[name]
                    },
                    {project.board.name},
                )

                window.places.show_page(3)
                self._click(window, "Run independent verification")
                report = json.loads(
                    (storage.results / "verification.json").read_text(encoding="utf-8")
                )
                self.assertTrue(
                    report["native"]["passed"], report["native"]["findings"]
                )
                self.assertEqual(report["native"]["open_connections"], 0)
                self.assertEqual(report["blockers"], [ElectricalReview.MISSING])

                for finding in report["reference_screen"]["findings"]:
                    (span,) = finding["gap_spans"]
                    (pin,) = span["endpoint_pads"]
                    name = f"{pin['reference']}.{pin['pad']}"
                    rows = window.findings.findItems(
                        name, self.qt.Qt.MatchFlag.MatchContains, 1
                    )
                    self.assertEqual(len(rows), 1, name)
                    window.findings.itemActivated.emit(rows[0], 1)
                    self.assertEqual(window.places.current, 2)
                    marker = window.before.highlight.rect().center()
                    self.assertAlmostEqual(marker.x(), span["position_mm"]["x"])
                    self.assertAlmostEqual(marker.y(), span["position_mm"]["y"])

                window.places.show_page(4)
                self._click(window, "Export draft package")
                draft = Path(window.package)
                self.assertEqual(draft.parent, workspace / "results" / "exports")
                self.assertIn(str(draft), window.exports.toPlainText())
                self.assertTrue(window.package_button.isEnabled())
                manifest = json.loads(
                    (draft / "manifest.json").read_text(encoding="utf-8")
                )
                ExportArtifacts.check(draft, manifest)
                self.assertEqual(manifest["inputs"], saved.hashes)
                self.assertEqual(manifest["status"], "draft")
                self.assertFalse(manifest["production_approved"])
                gerbers = [
                    path
                    for path in manifest["artifacts"]
                    if path.startswith("gerbers/") and not path.endswith(".gbrjob")
                ]
                self.assertEqual(len(gerbers), layers + 7)
                saved.verify_unchanged()
            finally:
                if window.process.state() != self.qt.QProcess.ProcessState.NotRunning:
                    window.cancel()
                    window.process.waitForFinished(10_000)
                window.close()
