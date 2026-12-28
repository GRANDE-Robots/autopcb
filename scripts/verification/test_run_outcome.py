"""test_run_outcome.py: checks what the desktop says at the end of a routing run.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import unittest

from autopcb.run_outcome import RunOutcome


class RunOutcomeTests(unittest.TestCase):
    """Every end of a run has its own sentences."""

    def test_a_finished_board_can_be_saved(self):
        for opens, start in ((164, "All 164 open connections are"), (1, "The open")):
            with self.subTest(opens=opens):
                text = RunOutcome(opens, 0, False, True)()
                self.assertTrue(text.startswith(start), text)
                self.assertTrue(
                    text.endswith("Apply preview saves the board to KiCad.")
                )
        self.assertIn("Verify", RunOutcome(0, 0, False, True)())

    def test_a_better_preview_can_be_saved_and_drawn_on(self):
        for more, fixed, last in (
            (True, True, "Resume preview searches on."),
            (
                False,
                True,
                'Or tick "Let routing move parts" and press Preview routing.',
            ),
            (False, False, "The search found nothing more to try."),
            (None, True, "you can draw the rest in KiCad."),
        ):
            with self.subTest(more=more, fixed=fixed):
                text = RunOutcome(164, 13, more, fixed)()
                self.assertIn("13 of 164 open connections remain", text)
                self.assertIn("Apply preview saves what is done", text)
                self.assertTrue(text.endswith(last), text)
        self.assertIn("1 of 2 open connections remains", RunOutcome(2, 1, True, True)())

    def test_a_run_without_gain_offers_nothing_to_save(self):
        for more, fixed, last in (
            (True, True, "Resume preview searches on."),
            (
                False,
                True,
                'Or tick "Let routing move parts" and press Preview routing.',
            ),
            (False, False, "Give the parts more room in KiCad."),
        ):
            with self.subTest(more=more, fixed=fixed):
                text = RunOutcome(9, 9, more, fixed)()
                self.assertIn("closed no connection", text)
                self.assertNotIn("Apply", text)
                self.assertTrue(text.endswith(last), text)


if __name__ == "__main__":
    unittest.main()
