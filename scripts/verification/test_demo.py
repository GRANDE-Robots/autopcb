"""test_demo.py: check the tools that record routing runs and make films of them.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from demo.bare_project import BareProject
from demo.record_run import RunRecorder
from demo.turntable import Turntable


class BareProjectTests(unittest.TestCase):
    """Tests of the copy that loses its tracks."""

    BOARD = """(kicad_pcb (version 20241229)
	(zone (net "GND") (layer "B.Cu"))
	(zone (net "VCC") (layer "F.Cu") (attr (teardrop (type padvia))))
	(segment (start 0 0) (end 1 0) (width 0.2) (layer "F.Cu") (net "VCC") (uuid "a"))
	(segment (start 0 0) (end 1 0) (width 0.2) (locked yes) (layer "F.Cu") (net "VCC") (uuid "b"))
	(segment (start 2 0) (end 3 0) (width 0.2) (layer "F.Cu") (net "GND") (uuid "c"))
	(via (at 1 0) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "VCC") (uuid "d"))
	(arc (start 4 0) (mid 5 1) (end 6 0) (width 0.2) (layer "F.Cu") (net "GND") (uuid "e"))
)
"""

    def setUp(self):
        """Save a small project with tracks of two nets."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        source = self.folder / "source"
        source.mkdir()
        for suffix in (".kicad_pro", ".kicad_sch"):
            (source / f"board{suffix}").write_text("{}", encoding="utf-8")
        (source / "board.kicad_pcb").write_text(self.BOARD, encoding="utf-8")
        self.source = source / "board.kicad_pro"

    def test_only_the_named_nets_keep_their_tracks_and_get_locked(self):
        bare = BareProject(self.source, self.folder / "copy", frozenset({"VCC"}))
        text = bare.project.board.read_text(encoding="utf-8")
        for gone in ('"c"', '"e"', "teardrop"):
            self.assertNotIn(gone, text)
        self.assertIn('(zone (net "GND")', text)
        self.assertEqual(text.count("(locked yes)"), 3)
        self.assertEqual(len(bare.locked()), 3)
        self.assertEqual(
            self.source.with_suffix(".kicad_pcb").read_text(encoding="utf-8"),
            self.BOARD,
        )

    def test_a_board_of_an_older_kicad_names_its_nets_in_a_table(self):
        board = self.source.with_suffix(".kicad_pcb")
        text = self.BOARD.replace(
            "(kicad_pcb", '(kicad_pcb (net 1 "GND") (net 2 "VCC")'
        )
        for number, name in ((1, "GND"), (2, "VCC")):
            text = text.replace(f'(net "{name}") (uuid', f"(net {number}) (uuid")
        board.write_text(text, encoding="utf-8")
        bare = BareProject(self.source, self.folder / "copy", frozenset({"VCC"}))
        kept = bare.project.board.read_text(encoding="utf-8")
        self.assertEqual(kept.count("(locked yes)"), 3)
        self.assertNotIn('"c"', kept)

    def test_the_lock_of_an_open_editor_is_not_copied(self):
        lock = self.source.with_name("~board.kicad_pcb.lck")
        lock.write_text("{}", encoding="utf-8")
        bare = BareProject(self.source, self.folder / "copy", frozenset())
        self.assertFalse(bare.project.board.with_name(lock.name).exists())

    def test_a_net_without_tracks_is_refused(self):
        with self.assertRaisesRegex(ValueError, "No tracks on the net 5V"):
            BareProject(self.source, self.folder / "copy", frozenset({"5V"}))


class RunRecorderTests(unittest.TestCase):
    """Tests of the boards that a recorded run keeps."""

    def test_each_new_board_is_kept_with_what_the_run_measured_on_it(self):
        recorder = RunRecorder.__new__(RunRecorder)
        recorder.stages, recorder.layout = [], mock.Mock()
        boards = [
            ([], 9, 0),
            (["a"], 4, 11),
            (["b"], 4, 20),
            (["b"], 4, 25),
        ]
        recorder.layout.compare.side_effect = [
            {
                "after": {"tracks": tracks},
                "measured": {"open_connections": opens, "seconds": seconds},
            }
            for tracks, opens, seconds in boards
        ]
        recorder._watch({"event": "stage", "message": "Reading the board"})
        # The counts of the log can be older than the board that the run has by now.
        search = {"event": "search", "run_id": "run", "round": 1, "preview_opens": 9}
        ends = {"event": "round", "run_id": "run", "preview_opens": 9}
        # A round that takes copper back begins with a message only.
        message = {"event": "stage", "message": "Taking new copper back"}
        for record in (search, ends, search, message, ends, message, ends):
            recorder._watch(record)
        self.assertEqual(
            [(stage["seconds"], stage["opens"]) for stage in recorder.stages],
            [(0, 9), (11, 4), (20, 4)],
        )
        self.assertEqual(recorder.seconds, 25)

    def test_a_record_inside_the_project_is_refused(self):
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            with self.assertRaisesRegex(ValueError, "outside the project"):
                RunRecorder(
                    mock.Mock(), folder / "b.kicad_pro", folder / "film", frozenset()
                )
            self.assertEqual(list(folder.iterdir()), [])


class TurntableTests(unittest.TestCase):
    """Tests of the pictures of a turning board."""

    def test_a_turn_renders_each_missing_picture_once(self):
        with tempfile.TemporaryDirectory() as name:
            folder, native = Path(name), mock.Mock()
            (folder / "001.png").touch()
            Turntable(native, folder / "b.kicad_pcb", 640, 400).turn(folder, 4, 0.8)
            calls = [call.args for call in native.call.call_args_list]
        turns = sorted(args[args.index("--rotate") + 1] for args in calls)
        self.assertEqual(turns, ["-40,0,0", "-40,0,180", "-40,0,270"])


@unittest.skipUnless(importlib.util.find_spec("PySide6"), "PySide6 is not installed")
class BoardFilmTests(unittest.TestCase):
    """Tests of the film of a recorded run."""

    @classmethod
    def setUpClass(cls):
        """Start an offscreen Qt application."""
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication(
            ["autopcb-demo", "-platform", "offscreen"]
        )

    @staticmethod
    def track(net, start, end, via=False):
        """A track or via of a net."""
        return {
            "net": net,
            "start": list(start),
            "end": list(end),
            "layer": "F.Cu",
            "width_mm": 0.3,
            "via": via,
        }

    def board(self, tracks, missing=()):
        """The geometry of a 10 mm board with some tracks and open connections."""
        return {
            "bounds": [[0, 0], [10, 10]],
            "tracks": tracks,
            "footprints": [],
            "open": [
                {"start": [1, y], "end": [9, y], "label": f"open {y}"} for y in missing
            ],
        }

    def test_a_net_grows_from_one_end_to_the_other(self):
        from demo.track_growth import TrackGrowth

        middle, last, first = (
            self.track("A", (6, 1), (2, 1)),
            self.track("A", (6, 1), (6, 3)),
            self.track("A", (0, 1), (2, 1)),
        )
        via = self.track("A", (6, 1), (6, 1), via=True)
        plan = TrackGrowth.schedule([middle, last, first, via])
        self.assertEqual(
            [
                (track["start"], track["end"], begins, ends)
                for track, begins, ends in plan
            ],
            [
                ([2, 1], [6, 1], 0.25, 0.75),
                ([6, 1], [6, 3], 0.75, 1.0),
                ([0, 1], [2, 1], 0.0, 0.25),
                ([6, 1], [6, 1], 0.75, 0.75),
            ],
        )

    def test_the_picture_between_two_boards_shows_a_part_of_the_new_track(self):
        from autopcb.board_view import BoardView
        from demo.track_growth import TrackGrowth

        view = BoardView("")
        before = self.board([], missing=(5,))
        after = self.board([self.track("A", (1, 5), (9, 5))])
        growth = TrackGrowth(view, before, after)
        (((line,), begins, ends),) = growth.growing
        (((missing,), _),) = growth.closing
        growth.show((begins + ends) / 2)
        self.assertAlmostEqual(line.line().length(), 4)
        self.assertTrue(missing.isVisible())
        growth.show(1)
        self.assertAlmostEqual(line.line().length(), 8)
        self.assertTrue(line.isVisible())
        self.assertFalse(missing.isVisible())

    def test_the_captions_say_only_what_the_record_holds(self):
        from demo.board_film import BoardFilm

        stages = [
            {"seconds": seconds, "opens": 1, "board": self.board([])}
            for seconds in (4, 8)
        ]
        for last, pace in ((8, ""), (400, ", sped up")):
            stages[-1]["seconds"] = last
            film = BoardFilm({"stages": stages}, "Nobody", "a test computer")
            self.assertEqual(film.pace, pace)

    @unittest.skipUnless(
        shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg is not installed"
    )
    def test_a_record_becomes_a_film_and_an_animation(self):
        from demo import board_film

        first = self.board([], missing=(3, 5))
        second = self.board([self.track("A", (1, 3), (9, 3))], missing=(5,))
        record = {
            "seconds": 90,
            "kept_nets": ["VCC"],
            "verification": "1 open connection",
            "stages": [
                {"seconds": 0, "opens": 2, "board": first},
                {"seconds": 60, "opens": 1, "board": second},
            ],
        }
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            (folder / "run.json").write_text(json.dumps(record), encoding="utf-8")
            times = {"START_S": 0.1, "ROUTING_S": 0.5, "RESULT_S": 0.1, "CARD_S": 0.1}
            with (
                mock.patch.multiple(board_film.BoardFilm, **times),
                mock.patch("builtins.print"),
            ):
                board_film.FilmCommand()(
                    [name, "--credit", "Nobody", "--computer", "a test computer"]
                )
            probe = [
                *("ffprobe", "-v", "error", "-count_frames"),
                *("-show_entries", "stream=width,height,nb_read_frames"),
                *("-of", "csv=p=0", str(folder / "routing.mp4")),
            ]
            found = subprocess.run(probe, capture_output=True, text=True, check=True)
            self.assertEqual(found.stdout.strip(), "1920,1080,24")
            self.assertGreater((folder / "routing.gif").stat().st_size, 0)


if __name__ == "__main__":
    unittest.main()
