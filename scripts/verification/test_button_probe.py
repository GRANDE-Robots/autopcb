"""test_button_probe.py: says what the program of the KiCad button does on Windows.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import glob
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from time import monotonic, sleep


@unittest.skipUnless(os.name == "nt", "Windows only")
class ButtonProbe(unittest.TestCase):
    """Runs the same small program in the ways that differ from the button's."""

    def test_each_way_to_start_a_program(self):
        folder = os.path.dirname(sys.executable)
        print("\nPROBE", sys.executable, sys.prefix, sys.version, flush=True)
        print("PROBE files", glob.glob(folder + "/*._pth"), glob.glob(folder + "/py*"))
        print("PROBE env", {k: v for k, v in os.environ.items() if "PYTHON" in k})
        sources = str(Path(__file__).resolve().parents[1])
        with tempfile.TemporaryDirectory(prefix="autopcb 100% Zoë ") as name:
            home = Path(name).resolve()
            program = home / "a program.py"
            program.write_text(
                "import json, pathlib, sys, traceback\n"
                f"note = pathlib.Path({str(home / 'noted.json')!r})\n"
                "try:\n"
                "    import autopcb.workspace\n"
                "    text = json.dumps(sys.argv[1:])\n"
                "except BaseException:\n"
                "    text = traceback.format_exc() + repr(sys.path)\n"
                "print(ascii(text), flush=True)\n"
                "note.write_text(text, encoding='utf-8')\n",
                encoding="utf-8",
            )
            words = f'"{sys.executable}" "{program}" "one two"'
            head = f'@echo off\nchcp 65001 >nul\nset "PYTHONHOME="\nset "PYTHONPATH={sources}"\n'
            for label, line in (
                ("call", words),
                ("start wait same window", f'start "" /b /wait {words}'),
                ("start wait", f'start "" /wait {words}'),
                ("start", f'start "" {words}'),
            ):
                note = home / "noted.json"
                note.unlink(missing_ok=True)
                script = home / "button.cmd"
                script.write_bytes(
                    (head + line.replace("%", "%%") + "\necho code %errorlevel%\n")
                    .replace("%%errorlevel%%", "%errorlevel%")
                    .replace("\n", "\r\n")
                    .encode()
                )
                for env in ({"PYTHONHOME": str(home)}, {}):
                    started = monotonic()
                    try:
                        done = subprocess.run(
                            [str(script)],
                            env={**os.environ, **env},
                            stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT,
                            timeout=60,
                        )
                        said = done.returncode, done.stdout.decode("utf-8", "replace")
                    except subprocess.TimeoutExpired as late:
                        said = "timeout", late.stdout
                    while not note.exists() and monotonic() < started + 45:
                        sleep(0.1)
                    text = note.read_text("utf-8") if note.exists() else "NO NOTE"
                    print(
                        "PROBE", label, sorted(env), said, ascii(text),
                        round(monotonic() - started, 1), flush=True,
                    )  # fmt: skip
                    note.unlink(missing_ok=True)
