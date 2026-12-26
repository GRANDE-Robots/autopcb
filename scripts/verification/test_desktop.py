"""test_desktop.py: drive the desktop and real native jobs.

The tests run against a private reference project.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
from time import monotonic, sleep
import unittest
from unittest.mock import patch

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
    job.started.connect(lambda: print(job.processId(), flush=True))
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
                    job = int(desktop.stdout.readline())
                    sleep(0.5)
                    desktop.send_signal(number)
                    self.assertEqual(desktop.wait(timeout=15), 0)
                    with self.assertRaises(ProcessLookupError):
                        os.kill(job, 0)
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
        buttons = window.tabs.currentWidget().findChildren(self.widgets.QPushButton)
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
        view = BoardView()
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
        self.assertEqual(len(marked), 3)

    def test_the_window_has_its_icon_and_fills_a_screen_that_is_too_small(self):
        from autopcb.desktop import Desktop

        with tempfile.TemporaryDirectory(prefix="autopcb-window-") as folder:
            window = Desktop(Path(folder), None, None)
            self.addCleanup(window.close)
            self.assertFalse(window.windowIcon().pixmap(32).isNull())
            available = self.qt.QSize(1024, 728)
            with patch.object(self.widgets.QMainWindow, "screen") as screen:
                screen.return_value.availableSize.return_value = available
                window.open()
                self.assertTrue(window.isMaximized())
                available.setHeight(1040)
                available.setWidth(1920)
                window.open()
                self.assertFalse(window.isMaximized())

    def test_the_window_says_what_stays_open_and_that_the_routing_was_saved(self):
        from autopcb.desktop import Desktop

        reason = "the schematic gives one of its pads another net"
        with tempfile.TemporaryDirectory(prefix="autopcb-window-") as folder:
            window = Desktop(Path(folder), None, None)
            self.addCleanup(window.close)
            answer = self.widgets.QMessageBox.StandardButton.Yes
            with (
                patch.object(window, "start") as start,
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
                        "blocked_nets": {"GRID": reason},
                    }
                )
                moved = [{"ref": "C3", "locked": False}, {"ref": "J2", "locked": True}]
                start.call_args.args[1](
                    {"before": {}, "after": {}, "moved_parts": moved}
                )
                self.assertTrue(window.apply_button.isEnabled())
                self.assertIn(
                    "Open connections: 13 before, 1 after", window.status.text()
                )
                self.assertIn(reason, window.status.text())

                window.apply_preview()
                for text in (window.status.text(), question.call_args.args[2]):
                    self.assertIn("Parts moved: C3, J2 (locked in KiCad).", text)
                start.call_args.args[1]({"saved_opens": 13, "preview_opens": 1})
                self.assertEqual(start.call_args.args[0], "inspect")
                start.call_args.args[1]({"geometry": {}})
                self.assertIn("Saved to the KiCad board", window.status.text())
                self.assertIn(
                    "Open connections: 13 before, 1 after", window.status.text()
                )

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
                self._click(window, "Save requirements")
                self.assertEqual(
                    window.workspace.requirements.read_text(encoding="utf-8").strip(),
                    requirements,
                )
                self._click(window, "Propose design")
                self.assertTrue(window.create_button.isEnabled(), window.status.text())
                with patch.object(
                    self.widgets.QInputDialog, "getText", return_value=(name, True)
                ):
                    self._click(window, "Approve and create KiCad project")
                project = window.workspace.project(window.location)
                storage = window.workspace.storage(project.entry)
                self.assertEqual(
                    project.entry,
                    workspace / "results" / "projects" / name / (name + ".kicad_pro"),
                )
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
                self.assertFalse(state["publication_enabled"])
                self.assertGreater(
                    len(window.after.scene().items()),
                    len(window.before.scene().items()),
                )
                original.verify_unchanged()

                answers = self.widgets.QMessageBox.StandardButton
                with patch.object(
                    self.widgets.QMessageBox,
                    "question",
                    side_effect=(answers.No, answers.Yes),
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

                window.tabs.setCurrentIndex(3)
                self._click(window, "Run independent verification")
                report = json.loads(
                    (storage.results / "verification.json").read_text(encoding="utf-8")
                )
                self.assertTrue(
                    report["native"]["passed"], report["native"]["findings"]
                )
                self.assertEqual(report["native"]["open_connections"], 0)
                self.assertEqual(
                    report["blockers"],
                    ["A source-bound electrical review report is required."],
                )

                for finding in report["reference_screen"]["findings"]:
                    (span,) = finding["gap_spans"]
                    (pin,) = span["endpoint_pads"]
                    name = f"{pin['reference']}.{pin['pad']}"
                    rows = window.findings.findItems(
                        name, self.qt.Qt.MatchFlag.MatchContains, 1
                    )
                    self.assertEqual(len(rows), 1, name)
                    window.findings.itemActivated.emit(rows[0], 1)
                    self.assertEqual(window.tabs.currentIndex(), 2)
                    marker = window.before.highlight.rect().center()
                    self.assertAlmostEqual(marker.x(), span["position_mm"]["x"])
                    self.assertAlmostEqual(marker.y(), span["position_mm"]["y"])

                window.tabs.setCurrentIndex(4)
                self._click(window, "Export draft package")
                manifest = json.loads(window.exports.toPlainText())
                draft = window.workspace.export_output(project, draft=True)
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
