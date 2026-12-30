#!/usr/bin/env python3
"""check_installed.py: check an installed AutoPCB on Linux, macOS or Windows with KiCad 10.

Usage: check_installed.py --program PATH --evidence DIR [--kicad-cli PATH]
[--kicad-python PATH] CHECK, where CHECK is ``start`` for the help, the licenses, the
toolchain report and the desktop window, or ``qualify`` for both reference projects.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time


class DesktopSurface:
    """What the desktop shows, through the tools that each system has for it."""

    WINDOWS_SCREENSHOT = """
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
$area = [System.Windows.Forms.SystemInformation]::VirtualScreen
$image = New-Object System.Drawing.Bitmap $area.Width, $area.Height
$drawing = [System.Drawing.Graphics]::FromImage($image)
$drawing.CopyFromScreen($area.Location, [System.Drawing.Point]::Empty, $area.Size)
$image.Save('{path}')
"""

    @classmethod
    def screenshot(cls, path: Path) -> None:
        """Save a picture of the screen as evidence for a person to look at."""
        command = {
            "win32": [
                "powershell",
                "-Command",
                cls.WINDOWS_SCREENSHOT.format(path=path),
            ],
            "darwin": ["screencapture", "-x", str(path)],
        }.get(sys.platform, ["import", "-window", "root", str(path)])
        subprocess.run(command, check=True)

    @staticmethod
    def title(process: int) -> str:
        """Return the title of a process's main window on Windows."""
        query = f"(Get-Process -Id {process}).MainWindowTitle"
        return subprocess.check_output(
            ["powershell", "-Command", query], text=True
        ).strip()


class InstalledProgramCheck:
    """Runs an installed program as a user would and checks what it does."""

    TOOL_SETTINGS = (
        "PYTHONHOME",
        "PYTHONPATH",
        "QT_PLUGIN_PATH",
        "QT_QPA_PLATFORM",
        "KICAD_CLI",
        "KICAD_PYTHON",
    )
    PACKAGE_FILES = {
        "bom.csv",
        "placements.csv",
        "schematic.pdf",
        "assembly.pdf",
        "evidence/erc.json",
        "evidence/drc.json",
        "evidence/reference.json",
    }
    REVIEW_BLOCKER = "A person has to review the circuit. Run autopcb review draft to start the report; the README says how to finish it."

    def __init__(self, program: Path, evidence: Path, toolchain: list[str]):
        """Prepare a workspace for the checks.

        Inputs:
            program: The installed command-line program.
            evidence: Folder that receives the output of every command.
            toolchain: ``--kicad-cli`` and ``--kicad-python`` options, when needed.
        """
        self.program, self.evidence, self.toolchain = program, evidence, toolchain
        self.workspace = evidence / "CLI Workspace"
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.environment = {
            name: value
            for name, value in os.environ.items()
            if name not in self.TOOL_SETTINGS
        }
        # Only the system's own programs, so that a developer tool hides no missing file.
        system = os.environ.get("SystemRoot")
        self.environment["PATH"] = (
            f"{system}\\System32;{system}" if system else "/usr/bin:/bin"
        )

    def run(self, name: str, *arguments: str | Path) -> tuple[int, str]:
        """Run one command; return its exit code and output, both also saved as evidence."""
        done = subprocess.run(
            [
                str(self.program),
                "--workspace",
                str(self.workspace),
                *self.toolchain,
                *map(str, arguments),
            ],
            capture_output=True,
            env=self.environment,
        )
        (self.evidence / f"{name}.stdout.txt").write_bytes(done.stdout)
        (self.evidence / f"{name}.stderr.txt").write_bytes(done.stderr)
        return done.returncode, done.stdout.decode("utf-8")

    def start(self) -> None:
        """Check the help, the license texts, the toolchain report and the desktop window."""
        code, text = self.run("help", "--help")
        self.expect(code == 0 and "qualify" in text, "The help does not list qualify.")
        licenses = self.program.resolve().parent / "licenses" / "README.txt"
        self.expect(licenses.is_file(), f"Missing {licenses}.")
        code, text = self.run("doctor", "doctor")
        self.expect(code == 0, f"doctor failed: {text}")
        report = json.loads(text)
        self.expect(
            report["status"] == "ok"
            and report["kicad_version"].startswith("10.")
            and report["pairing_qr"],
            f"doctor did not find KiCad 10 and the pairing QR code: {report}",
        )
        self.desktop()

    def desktop(self, seconds: float = 15) -> None:
        """Open the desktop window and check that it is still open after some seconds."""
        windowed = self.program.with_name("AutoPCBw.exe")
        log = self.evidence / "desktop.txt"
        with log.open("wb") as output:
            window = subprocess.Popen(
                [
                    str(windowed if windowed.is_file() else self.program),
                    "--workspace",
                    str(self.workspace),
                    "desktop",
                ],
                stdout=output,
                stderr=subprocess.STDOUT,
                env=self.environment,
            )
            time.sleep(seconds)
            closed = window.poll()
            if closed is None:
                DesktopSurface.screenshot(self.evidence / "desktop.png")
                # A windowed program that fails on Windows stays open with an error.
                title = DesktopSurface.title(window.pid) if windowed.is_file() else ""
                window.terminate()
                window.wait(timeout=30)
        self.expect(
            closed is None,
            f"The desktop closed with exit code {closed}: {log.read_text(errors='replace')}",
        )
        self.expect(title in ("", "AutoPCB"), f"The desktop shows {title!r}.")

    def qualify(self) -> None:
        """Run both reference projects, check their boards and packages, start a campaign."""
        folder = self.evidence / "reference-projects"
        code, _ = self.run(
            "qualify",
            "qualify",
            "--output",
            folder,
            *("--rounds", "45", "--seconds", "8", "--memory-gib", "2"),
        )
        result = json.loads((folder / "qualification.json").read_text(encoding="utf-8"))
        self.expect(
            code == 0 and result["status"] == "reference_checks_passed",
            f"Unexpected outcome: exit code {code}, {result['status']}",
        )
        names = sorted(case["name"] for case in result["cases"])
        self.expect(names == ["Temperature Sensor", "USB Breakout"], f"Cases: {names}")
        for case in result["cases"]:
            applied = case.get("applied") or {}
            self.expect(
                case["stage"] == "done"
                and case["native_passed"]
                and case["saved_opens"] == 0
                and applied.get("only_pcb_changed")
                and applied.get("locked_editor_rejected")
                and applied.get("stale_rules_rejected")
                and case["checked_export"] == "blocked"
                and case["blockers"] == [self.REVIEW_BLOCKER],
                f"Unexpected result: {json.dumps(case, indent=2)}",
            )
        manifests = sorted((folder / "results" / "exports").rglob("manifest.json"))
        self.expect(len(manifests) == 2, f"Expected 2 draft packages: {manifests}")
        for manifest in manifests:
            self.package(manifest)
        entry = next((folder / "results" / "projects").rglob("*.kicad_pro"))
        code, text = self.run(
            "campaign", "--project", entry, "campaign", "new", "--name", "Check"
        )
        self.expect(code == 0, f"campaign new failed: {text}")

    def package(self, path: Path) -> None:
        """Check that one draft package is complete and matches its manifest's checksums."""
        manifest = json.loads(path.read_text(encoding="utf-8"))
        files = manifest["artifacts"]
        self.expect(
            manifest["status"] == "draft" and manifest["production_approved"] is False,
            f"{path} is not a draft.",
        )
        self.expect(
            self.PACKAGE_FILES <= set(files)
            and any(name.endswith(".gbrjob") for name in files)
            and any(name.endswith(".drl") for name in files),
            f"{path} lists too few files: {sorted(files)}",
        )
        for name, digest in files.items():
            found = hashlib.sha256((path.parent / name).read_bytes()).hexdigest()
            self.expect(found == digest.lower(), f"{path.parent / name} has changed.")

    @staticmethod
    def expect(condition: object, message: str) -> None:
        """Stop the check with a message unless the condition holds."""
        if not condition:
            raise SystemExit(f"FAIL: {message}")


class CheckCommand:
    """Command-line entry: run one check of an installed program."""

    def __call__(self) -> int:
        """Run the named check, print its result and return 0; exits with 1 when it fails."""
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--program", type=Path, required=True)
        parser.add_argument("--evidence", type=Path, required=True)
        parser.add_argument("--kicad-cli")
        parser.add_argument("--kicad-python")
        parser.add_argument("check", choices=("start", "qualify"))
        args = parser.parse_args()
        toolchain = []
        for option, value in (
            ("--kicad-cli", args.kicad_cli),
            ("--kicad-python", args.kicad_python),
        ):
            if value:
                toolchain += [option, value]
        check = InstalledProgramCheck(args.program, args.evidence.resolve(), toolchain)
        getattr(check, args.check)()
        print(f"The {args.check} check passed.")
        return 0


main = CheckCommand()

if __name__ == "__main__":
    raise SystemExit(main())
