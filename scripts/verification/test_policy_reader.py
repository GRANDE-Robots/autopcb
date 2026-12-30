"""test_policy_reader.py: tests of the routing policy file reader.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path

from pcb.policy_reader import read_config


class PolicyReaderTests(unittest.TestCase):
    """Tests of the keys and values that a policy file may hold."""

    def setUp(self):
        """Name a policy file in a temporary folder."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "autopcb.json"

    def test_nonfinite_config_is_rejected(self):
        self.path.write_text('{"schema": 1, "max_pins": 3, "route": {"width_mm": NaN}}')
        with self.assertRaisesRegex(ValueError, "Non-finite"):
            read_config(self.path)

    def test_placement_section_is_accepted_and_validated(self):
        self.path.write_text(
            '{"schema": 1, "max_pins": 3, "placement": {"locked": false}}'
        )
        config, _ = read_config(self.path)
        self.assertEqual(config["placement"], {"locked": False})
        self.path.write_text('{"schema": 1, "max_pins": 3, "placement": {"bogus": 1}}')
        with self.assertRaises(ValueError):
            read_config(self.path)

    def test_an_older_policy_with_keys_that_nothing_reads_still_loads(self):
        self.path.write_text(
            '{"schema": 1, "max_pins": 3, "include_nets": ["SIGNAL"], '
            '"max_nets": 5, "max_checkpoints": 7}'
        )
        config, digest = read_config(self.path)
        self.assertEqual(
            config, {"schema": 1, "max_pins": 3, "include_nets": ["SIGNAL"]}
        )
        self.assertEqual(digest, hashlib.sha256(self.path.read_bytes()).hexdigest())

    def test_a_wrong_policy_is_refused_with_its_file_and_the_wrong_word(self):
        for text, reason in (
            ('"max_net": 5', "unexpected fields in AutoPCB configuration: max_net"),
            (
                '"route": {"width_m": 1, "stepp_mm": 1}',
                "unexpected fields in route settings: stepp_mm, width_m",
            ),
            ('"route": 5', "route settings must be an object"),
            ('"search": {"second": 5}', "Unknown search limits: second"),
            ('"search": 5', "search must be an object"),
            ('"recovery": {"early": true}', "Unknown recovery settings: early"),
            ('"recovery": []', "recovery must be an object"),
            ('"rework": {"vias": 1}', "Unknown rework weights: vias"),
            ('"rework": 5', "rework must be an object"),
            ('"max_pins": 0', "max_pins must be an integer from 1 to 20"),
            ('"route": {', "Expecting ',' delimiter"),
        ):
            with self.subTest(text=text):
                self.path.write_text('{"schema": 1, "max_pins": 3, ' + text + "}")
                with self.assertRaises(ValueError) as raised:
                    read_config(self.path)
                self.assertTrue(
                    str(raised.exception).startswith(
                        f"Cannot use the routing policy {self.path}: {reason}"
                    ),
                    raised.exception,
                )


if __name__ == "__main__":
    unittest.main()
