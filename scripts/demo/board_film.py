#!/usr/bin/env python3
"""board_film.py: turn a recorded routing run into a film with captions.

Every board in the film was reached and checked in the recorded run, with its number of
open connections and its search time. From one board to the next the film draws the new
tracks one after another, and counts and tells the time evenly.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import argparse
import json
from math import sqrt
import os
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication

from autopcb.board_view import BoardView
from autopcb.desktop import Desktop
from demo.track_growth import TrackGrowth
from demo.video_file import VideoFile


class BoardFilm:
    """Paints the pictures of the film and writes them to a video."""

    SIZE = QSize(1920, 1080)
    BOARD = QRectF(640, 40, 1240, 1000)
    GROUND, TEXT, QUIET, GOLD = map(
        QColor, ("#0f1a17", "#f4f1e8", "#8fa79b", "#d9a441")
    )
    # Seconds for the start, for all the routing, for the result and for the last card.
    START_S, ROUTING_S, RESULT_S, CARD_S = 4.0, 16.0, 5.0, 4.0

    def __init__(self, record: dict, credit: str, computer: str):
        """Prepare a film.

        Inputs:
            record: Record of ``record_run.py``.
            credit: Who made the board and its licence.
            computer: Computer that ran the search, for the caption of the clock.
        """
        self.record, self.credit, self.computer = record, credit, computer
        searched = record["stages"][-1]["seconds"] - record["stages"][0]["seconds"]
        self.pace = ", sped up" if searched > self.ROUTING_S else ""
        self.view = BoardView("")
        self.icon = QSvgRenderer(str(Desktop.ICON))

    def _text(
        self, painter, box: QRectF, size: int, color, text, *, bold=False
    ) -> None:
        """Write text at the top left of a box, over several lines when needed."""
        font = QFont("Inter")
        font.setPixelSize(size)
        font.setBold(bold)
        painter.setFont(font)
        painter.setPen(color)
        painter.drawText(box, Qt.TextFlag.TextWordWrap, text)

    def _brand(self, painter: QPainter, x: float, y: float, size: float) -> None:
        """Draw the icon and the name beside it."""
        self.icon.render(painter, QRectF(x, y, size, size))
        box = QRectF(x + size * 1.3, y + size * 0.12, 900, size)
        self._text(painter, box, round(size * 0.62), self.TEXT, "AutoPCB", bold=True)

    def picture(self, caption: str, opens: int, seconds: float) -> QImage:
        """One picture with the board as the view shows it.

        Inputs:
            caption: What happens.
            opens: Open connections for the counter.
            seconds: Time of the run for the clock.
        """
        picture = QImage(self.SIZE, QImage.Format.Format_RGB32)
        picture.fill(self.GROUND)
        painter = QPainter(picture)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        board = self.view.scene().itemsBoundingRect()
        size = board.size().scaled(
            self.BOARD.size(), Qt.AspectRatioMode.KeepAspectRatio
        )
        place = QRectF(QPointF(), size)
        place.moveCenter(self.BOARD.center())
        self.view.scene().render(painter, place, board)
        self._brand(painter, 64, 64, 76)
        self._text(painter, QRectF(64, 210, 530, 330), 38, self.TEXT, caption)
        self._text(
            painter, QRectF(58, 540, 540, 230), 190, self.GOLD, str(opens), bold=True
        )
        words = "open connection" if opens == 1 else "open connections"
        self._text(painter, QRectF(64, 770, 530, 50), 34, self.TEXT, words)
        first = self.record["stages"][0]["opens"] or 1
        painter.fillRect(QRectF(64, 834, 500, 8), QColor("#2b3f38"))
        done = 500 * (1 - opens / first)
        painter.fillRect(QRectF(64, 834, done, 8), self.GOLD)
        clock = (
            f"{self._clock(seconds)} of {self._clock(self.record['seconds'])} minutes "
            f"on {self.computer}{self.pace}"
        )
        self._text(painter, QRectF(64, 862, 530, 70), 24, self.QUIET, clock)
        how = "Measured after each round, drawn evenly in between."
        self._text(painter, QRectF(64, 932, 530, 30), 18, self.QUIET, how)
        self._text(painter, QRectF(64, 976, 540, 80), 18, self.QUIET, self.credit)
        painter.end()
        return picture

    @staticmethod
    def _clock(seconds: float) -> str:
        """Minutes and seconds."""
        minutes, rest = divmod(int(seconds), 60)
        return f"{minutes}:{rest:02d}"

    def card(self) -> QImage:
        """The last picture: what AutoPCB costs, what is not known and where it is."""
        picture = QImage(self.SIZE, QImage.Format.Format_RGB32)
        picture.fill(self.GROUND)
        painter = QPainter(picture)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        self._brand(painter, 240, 300, 130)
        lines = "Free and open source, GPL-3.0. No account, no upload."
        self._text(painter, QRectF(240, 500, 1440, 70), 48, self.TEXT, lines)
        limit = "Software checks only: no board routed by it has been built and measured yet."
        self._text(painter, QRectF(240, 590, 1440, 60), 32, self.QUIET, limit)
        address = "github.com/GRANDE-Robots/autopcb"
        self._text(painter, QRectF(240, 690, 1440, 80), 48, self.GOLD, address)
        mark = "KiCad® is a registered trademark of LF Projects, LLC. AutoPCB is not affiliated with it."
        self._text(painter, QRectF(240, 980, 1440, 40), 20, self.QUIET, mark)
        painter.end()
        return picture

    def _hold(self, video: VideoFile, picture: QImage, seconds: float) -> None:
        """Show one picture for some time."""
        for _ in range(round(seconds * video.RATE)):
            video.add(picture)

    def write(self, path: Path) -> dict:
        """Write the film.

        Inputs:
            path: MP4 file to write.
        Outputs:
            The start and the length of the routing part, in seconds.
        """
        stages, video = self.record["stages"], VideoFile(path, self.SIZE)
        first, last = stages[0], stages[-1]
        self.view.show_board({**first["board"], "open": []})
        for connection in first["board"]["open"]:
            self.view.add_open(connection, width=2, ends=False)
        parts = len(first["board"]["footprints"])
        start = f"{parts} parts are placed. "
        if nets := self.record["kept_nets"]:
            start += f"The tracks of {' and '.join(nets)} are kept and locked."
        self._hold(video, self.picture(start, first["opens"], 0), self.START_S)
        steps = list(zip(stages, stages[1:]))
        weights = [
            sqrt(1 + abs(after["opens"] - before["opens"])) for before, after in steps
        ]
        caption = (
            "AutoPCB routes a copy. Your file is not touched.\n\nEvery step must pass "
            "KiCad's own rule check without a new violation."
        )
        for (before, after), weight in zip(steps, weights):
            growth = TrackGrowth(self.view, before["board"], after["board"])
            count = max(2, round(self.ROUTING_S * weight / sum(weights) * video.RATE))
            for index in range(count):
                part = (index + 1) / count
                growth.show(part)
                opens = before["opens"] + (after["opens"] - before["opens"]) * part
                at = before["seconds"] + (after["seconds"] - before["seconds"]) * part
                video.add(self.picture(caption, round(opens), at))
        result = (
            "Apply saves the result.\n\nChecks on the saved board: "
            f"{self.record['verification'].replace(' · ', ', ')}."
        )
        self._hold(
            video,
            self.picture(result, last["opens"], self.record["seconds"]),
            self.RESULT_S,
        )
        self._hold(video, self.card(), self.CARD_S)
        video.close()
        return {"start": self.START_S, "seconds": self.ROUTING_S}


class FilmCommand:
    """The command line of the film maker."""

    def __call__(self, argv: list[str] | None = None) -> int:
        """Write ``routing.mp4`` and ``routing.gif`` into the folder of a record."""
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("folder", type=Path, help="folder that record_run.py wrote")
        parser.add_argument(
            "--credit", required=True, help="author and licence of the board"
        )
        parser.add_argument(
            "--computer", required=True, help="computer that ran the search"
        )
        args = parser.parse_args(argv)
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        application = QApplication.instance() or QApplication(["autopcb-demo"])
        record = json.loads((args.folder / "run.json").read_text(encoding="utf-8"))
        video = args.folder / "routing.mp4"
        part = BoardFilm(record, args.credit, args.computer).write(video)
        VideoFile.animation(video, args.folder / "routing.gif", **part)
        application.processEvents()
        print(json.dumps({"video": str(video), "routing": part}))
        return 0


if __name__ == "__main__":
    raise SystemExit(FilmCommand()())
