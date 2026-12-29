"""test_drc_cleanup.py: check endpoint cleanup of routed copper and pair discovery.

Endpoint cleanup preserves exact routing headings and electrical connectivity.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import unittest

from pcb.drc_cleanup import PairDiscovery


class DrcCleanupTests(unittest.TestCase):
    """Tests for ContactRepair.center_solution, which intersects track support lines."""

    def test_misaligned_via_and_three_track_ends_share_an_exact_axis_intersection(self):
        from pcb.drc_cleanup import ContactRepair

        tracks = [
            ("a", (110110000, 100640000), (110110000, 98960000)),
            ("b", (110110000, 98960000), (110110000, 96425000)),
            ("c", (110120000, 98850000), (76820000, 98850000)),
        ]
        point, endpoints = ContactRepair.center_solution(
            (110120000, 98850000), tracks, 300000
        )
        self.assertEqual(point, (110110000, 98850000))
        self.assertEqual(endpoints, {"a": "end", "b": "start", "c": "start"})

    def test_short_axis_extension_centers_on_an_existing_diagonal_via(self):
        from pcb.drc_cleanup import ContactRepair

        point, endpoints = ContactRepair.center_solution(
            (26870000, 46020000),
            [
                ("a", (28780000, 47930000), (26870000, 46020000)),
                ("b", (30590000, 46020000), (26910000, 46020000)),
            ],
            300000,
        )
        self.assertEqual(point, (26870000, 46020000))
        self.assertEqual(endpoints["b"], "end")

    def test_nonintersecting_parallel_lines_require_rerouting_instead_of_an_off_angle_snap(
        self,
    ):
        from pcb.drc_cleanup import ContactRepair

        self.assertIsNone(
            ContactRepair.center_solution(
                (1000000, 1000000),
                [
                    ("a", (0, 1000000), (1000000, 1000000)),
                    ("b", (1000000, 1100000), (2000000, 1100000)),
                ],
                300000,
            )
        )


class PairDiscoveryTests(unittest.TestCase):
    """Tests that pairs are found only with complete evidence."""

    def setUp(self):
        """Define the pair inputs.

        The critical nets are USB_DP and USB_DM, with their endpoints, the class
        USB_DATA and a gap of 0.24 for that class.
        """
        self.critical = {"USB_DP", "USB_DM"}
        self.endpoints = {
            "USB_DP": {"J1": {"D+"}, "U1": {"1D+"}},
            "USB_DM": {"J1": {"D-"}, "U1": {"1D-"}},
        }
        self.classes = {"USB_DP": "USB_DATA", "USB_DM": "USB_DATA"}
        self.gaps = {"USB_DATA": 0.24}

    def test_pair_has_matching_class_endpoints_polarity_and_gap(self):
        result = PairDiscovery.discover_pairs(
            self.critical, self.endpoints, self.classes, self.gaps
        )
        self.assertEqual(len(result), 1)
        self.assertEqual(
            (result[0].positive, result[0].negative, result[0].gap_mm),
            ("USB_DP", "USB_DM", 0.24),
        )

    def test_similar_names_without_endpoint_or_polarity_evidence_are_rejected(self):
        self.endpoints["USB_DM"] = {"OTHER": {"D-"}, "U1": {"1D-"}}
        with self.assertRaisesRegex(ValueError, "endpoint"):
            PairDiscovery.discover_pairs(
                self.critical, self.endpoints, self.classes, self.gaps
            )
        self.endpoints["USB_DM"] = {"J1": {"IO1"}, "U1": {"IO2"}}
        with self.assertRaisesRegex(ValueError, "polarity"):
            PairDiscovery.discover_pairs(
                self.critical, self.endpoints, self.classes, self.gaps
            )

    def test_missing_mate_class_or_gap_cannot_be_silently_ignored(self):
        with self.assertRaisesRegex(ValueError, "mate"):
            PairDiscovery.discover_pairs(
                {"USB_DP"}, self.endpoints, self.classes, self.gaps
            )
        self.classes["USB_DM"] = "OTHER"
        with self.assertRaisesRegex(ValueError, "class"):
            PairDiscovery.discover_pairs(
                self.critical, self.endpoints, self.classes, self.gaps
            )
        self.classes["USB_DM"] = "USB_DATA"
        with self.assertRaisesRegex(ValueError, "gap"):
            PairDiscovery.discover_pairs(
                self.critical, self.endpoints, self.classes, {"USB_DATA": float("nan")}
            )


if __name__ == "__main__":
    unittest.main()
