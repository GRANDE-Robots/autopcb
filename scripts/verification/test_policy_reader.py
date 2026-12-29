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

    def test_a_key_that_was_never_a_setting_is_refused(self):
        self.path.write_text('{"schema": 1, "max_pins": 3, "max_net": 5}')
        with self.assertRaisesRegex(ValueError, "unexpected fields"):
            read_config(self.path)


if __name__ == "__main__":
    unittest.main()
