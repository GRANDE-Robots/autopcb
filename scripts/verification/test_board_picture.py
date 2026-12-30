"""test_board_picture.py: tests of the board pictures of the phone page.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import unittest
import xml.etree.ElementTree as ElementTree

from autopcb.board_picture import BoardColors, BoardFrame, BoardPicture


class BoardPictureTests(unittest.TestCase):
    """What a drawn board shows, and in which order."""

    BOARD = {
        "bounds": [[10, 20], [30, 40]],
        "tracks": [
            {"layer": "F.Cu", "start": [12, 22], "end": [14, 22], "via": False},
            {"layer": "In1.Cu", "start": [12, 23], "end": [14, 23], "via": False},
            {"layer": "B.Cu", "start": [12, 24], "end": [14, 24], "via": False},
            {
                "layer": "F.Cu",
                "start": [14, 22],
                "end": [14, 22],
                "via": True,
                "width_mm": 0.6,
                "drill_mm": 0.3,
            },
        ],
        "footprints": [
            {
                "ref": "R<1>",
                "at": [20, 30],
                "front_silk": [[[[19, 29], [21, 29], [21, 31]]]],
                "pads": [
                    {
                        "at": [18, 30],
                        "size": [2, 1],
                        "hole": {"start": [18, 30], "end": [18, 30], "width_mm": 0.8},
                    }
                ],
            }
        ],
    }

    def shapes(self, board: dict) -> list[tuple]:
        """The tag and the color of each shape of a drawn board, from the back."""
        image = ElementTree.fromstring(BoardPicture()(board))
        return [
            (
                shape.tag.rpartition("}")[2],
                shape.get("fill") or shape.get("stroke"),
            )
            for shape in image
        ]

    def test_the_size_is_that_of_a_closed_edge(self):
        plate = [[0, 0], [50.8, 0], [50.8, 25.401], [0, 25.401]]
        hole = [[5, 5], [8, 5], [8, 8]]
        for outline, size in (([plate, hole], "50.8 × 25.4 mm"), ([], "")):
            self.assertEqual(BoardFrame.size({"outline": outline}), size)

    def test_the_front_covers_the_back_and_drill_holes_stay_visible(self):
        front, inner, back = map(BoardColors.copper, ("F.Cu", "In1.Cu", "B.Cu"))
        self.assertEqual(
            self.shapes(self.BOARD),
            [
                ("path", BoardColors.SURFACE),
                ("path", back),
                ("path", inner),
                ("path", front),
                ("path", BoardColors.PAD),
                ("path", BoardColors.SILK),
                ("path", BoardColors.PAD),
                ("path", BoardColors.HOLE),
                ("path", BoardColors.HOLE),
                ("text", BoardColors.LABEL),
            ],
        )

    def test_an_open_connection_is_drawn_above_everything(self):
        missing = {"start": [12, 22], "end": [20, 30], "label": "GND: R1.1 to R2.1"}
        shapes = self.shapes({**self.BOARD, "open": [missing]})
        self.assertEqual(shapes[-1], ("path", BoardColors.OPEN))

    def test_an_open_connection_differs_from_a_track_without_its_color(self):
        missing = {"start": [12, 22], "end": [20, 30], "label": "GND: R1.1 to R2.1"}
        image = ElementTree.fromstring(
            BoardPicture()({**self.BOARD, "open": [missing]})
        )
        dashed = [
            shape.get("stroke")
            for shape in image.iter()
            if "stroke-dasharray" in shape.attrib
        ]
        self.assertEqual(dashed, [BoardColors.OPEN])

    def test_an_open_connection_to_a_copper_area_is_a_dot_that_can_be_seen(self):
        widths = [
            ElementTree.fromstring(
                BoardPicture().missing({"start": [12, 22], "end": end})
            ).get("stroke-width")
            for end in ([20, 30], [12, 22])
        ]
        self.assertEqual(widths, ["2.000", "8.000"])

    def test_a_board_whose_edge_is_not_closed_shows_the_box_around_it(self):
        image = ElementTree.fromstring(BoardPicture()({**self.BOARD, "outline": []}))
        self.assertEqual(image.get("viewBox"), "7.000 17.000 26.000 26.000")
        self.assertIn("30.000,40.000", image[0].get("d"))

    def test_a_board_without_an_edge_shows_its_parts_and_tracks(self):
        board = {**self.BOARD, "bounds": [[0, 0], [0, 0]], "outline": []}
        image = ElementTree.fromstring(BoardPicture()(board))
        self.assertEqual(image.get("viewBox"), "9.000 19.000 12.000 14.000")
        self.assertEqual(image[0].get("d"), "")

    def test_an_empty_board_has_no_frame(self):
        board = {"bounds": [[0, 0], [0, 0]], "tracks": [], "footprints": []}
        self.assertIsNone(BoardFrame()(board))
        ElementTree.fromstring(BoardPicture()(board))

    def test_the_picture_holds_the_whole_board_and_the_name_of_each_part(self):
        image = ElementTree.fromstring(BoardPicture()(self.BOARD))
        self.assertEqual(image.get("viewBox"), "7.000 17.000 26.000 26.000")
        self.assertEqual(image[-1].text, "R<1>")


if __name__ == "__main__":
    unittest.main()
