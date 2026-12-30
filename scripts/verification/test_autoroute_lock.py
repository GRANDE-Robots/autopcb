"""test_autoroute_lock.py: check that preview bookkeeping waits for a busy lock without
weakening it.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pcb.net_routing.run_store import RunLock, _exclusive


class LockWaitTests(unittest.TestCase):
    """Checks the bounded wait on the autoroute run lock."""

    def test_retries_a_busy_lock_then_succeeds(self):
        now = [0.0]
        attempts = []
        messages = []

        def acquire():
            """Stand in for a lock attempt that is busy twice, then succeeds."""
            attempts.append(1)
            if len(attempts) < 3:
                raise OSError("busy")

        def advance(seconds):
            """Stand in for sleeping by moving the fake clock forward."""
            now[0] += seconds

        with (
            patch(
                "pcb.net_routing.run_store.time.monotonic", side_effect=lambda: now[0]
            ),
            patch("pcb.net_routing.run_store.time.sleep", side_effect=advance),
        ):
            RunLock.acquire(acquire, wait_seconds=1.0, progress=messages.append)
        self.assertEqual(len(attempts), 3)
        self.assertEqual(len(messages), 1)

    def test_bounded_wait_fails_if_the_lock_stays_busy(self):
        now = [0.0]

        def busy():
            """Stand in for a lock attempt that is always busy."""
            raise OSError("busy")

        with (
            patch(
                "pcb.net_routing.run_store.time.monotonic", side_effect=lambda: now[0]
            ),
            patch(
                "pcb.net_routing.run_store.time.sleep",
                side_effect=lambda seconds: now.__setitem__(0, now[0] + seconds),
            ),
        ):
            with self.assertRaisesRegex(RuntimeError, "Another AutoPCB run is active"):
                RunLock.acquire(busy, wait_seconds=0.2)

    def test_invalid_wait_is_rejected(self):
        for value in (-1, float("inf"), True):
            with self.subTest(value=value), self.assertRaises(ValueError):
                RunLock.acquire(lambda: None, wait_seconds=value)

    def test_the_first_tool_in_a_project_makes_the_results_folder(self):
        with tempfile.TemporaryDirectory() as temporary:
            lock = Path(temporary) / "results" / "autoroute" / "active.lock"
            with _exclusive(lock):
                self.assertTrue(lock.is_file())

    def test_a_folder_that_cannot_be_written_is_named_without_a_code(self):
        with tempfile.TemporaryDirectory() as temporary:
            results = Path(temporary) / "results"
            results.touch()
            with self.assertRaises(OSError) as raised, _exclusive(results / "a.lock"):
                self.fail("There is no folder for the lock.")
            self.assertIn(f"AutoPCB cannot write in {results}: ", str(raised.exception))
            self.assertNotIn("Errno", str(raised.exception))

    def test_independent_processes_take_turns_on_the_real_lock(self):
        code = (
            "import sys; from pathlib import Path; "
            "from pcb.net_routing.run_store import _exclusive\n"
            "with _exclusive(Path(sys.argv[1])):\n"
            "    print('ready', flush=True); sys.stdin.readline()"
        )
        waits = []
        with tempfile.TemporaryDirectory() as temporary:
            lock = Path(temporary) / "active.lock"
            with subprocess.Popen(
                [sys.executable, "-B", "-c", code, str(lock)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                text=True,
            ) as holder:

                def release(message):
                    """Let the other process give up the lock that this one waits for."""
                    waits.append(message)
                    holder.stdin.write("\n")
                    holder.stdin.flush()

                self.assertIn("ready\n", iter(holder.stdout.readline, ""))
                with _exclusive(lock, wait_seconds=60, progress=release):
                    self.assertEqual(len(waits), 1)
            self.assertEqual(holder.returncode, 0)


if __name__ == "__main__":
    unittest.main()
