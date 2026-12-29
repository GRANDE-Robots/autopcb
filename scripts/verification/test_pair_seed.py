"""test_pair_seed.py: check how the open connections of a seeded pair are counted.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import unittest

from autopcb.pair_seed import unconnected_by_net


class SeededPairTests(unittest.TestCase):
    """Checks which net an open connection of a native report belongs to."""

    def test_missing_connections_are_counted_only_with_unambiguous_net_identity(self):
        report = {
            "unconnected_items": [
                {"items": [{"uuid": "a"}, {"uuid": "b"}]},
                {"items": [{"uuid": "a"}, {"uuid": "missing"}]},
                {"items": [{"uuid": "a"}, {"uuid": "c"}]},
            ]
        }
        self.assertEqual(
            unconnected_by_net(report, {"a": "A", "b": "A", "c": "B"}),
            {"A": 2, "<unknown>": 1},
        )


if __name__ == "__main__":
    unittest.main()
