"""test_route_validation.py: check which native findings count as new.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import unittest
from collections import Counter


class NativeFindingTests(unittest.TestCase):
    """Checks how the findings of two native reports are compared."""

    def test_an_error_may_stay_or_shrink_but_not_change_or_multiply(self):
        from pcb.route_validation import changed_errors

        def finding(kind, gap, x=0.0, severity="error"):
            """A finding of J1 with its measured gap in mm and the place of J1."""
            return {
                "type": kind,
                "severity": severity,
                "description": f"(rule 0.3000 mm; actual {gap:.4f} mm)",
                "items": [{"uuid": "J1", "pos": {"x": x, "y": 0}}],
            }

        edge = "copper_edge_clearance"
        drill = finding("drill_out_of_range", 0.2)
        old = [finding(edge, 0.1), finding(edge, 0.2), drill]
        for new, changed in (
            (old[::-1], []),
            ([finding(edge, 0.1, x=5)], []),
            ([finding(edge, 0.05)], [0]),
            ([finding(edge, 0.15), finding(edge, 0.15)], [1]),
            ([finding(edge, 0.1)] * 3, [1, 2]),
            ([finding("clearance", 0.2)], [0]),
            ([finding("drill_out_of_range", 0.2, x=5)], []),
            ([finding("drill_out_of_range", 0.25)], [0]),
            ([finding("clearance", 0.2, severity="warning")], []),
        ):
            with self.subTest(new=new):
                self.assertEqual(changed_errors(old, new), [new[i] for i in changed])

    def test_relocated_width_warning_needs_complete_same_net_proof_and_matching_count(
        self,
    ):
        from pcb.route_validation import added_violation_keys

        old_key = ("connection_width", "warning", ("a", "b"))
        new_key = ("connection_width", "warning", ("c", "d"))
        old, new = Counter({old_key: 1}), Counter({new_key: 1})
        proof = dict.fromkeys(("a", "b", "c", "d"), "SAVED")
        self.assertEqual(added_violation_keys(old, new, proof), {})
        self.assertEqual(added_violation_keys(old, new), new)
        self.assertEqual(added_violation_keys(old, new, {**proof, "d": "CHANGED"}), new)
        self.assertEqual(added_violation_keys(old, Counter({new_key: 2}), proof), new)
        error = ("connection_width", "error", ("c", "d"))
        self.assertEqual(
            added_violation_keys(old, Counter({error: 1}), proof), Counter({error: 1})
        )
        self.assertEqual(old, Counter({old_key: 1}))
        self.assertEqual(new, Counter({new_key: 1}))


if __name__ == "__main__":
    unittest.main()
