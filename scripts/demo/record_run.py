#!/usr/bin/env python3
"""record_run.py: route a bare copy of a project and keep every better board.

The run uses the same jobs as the desktop and the command line: preview, apply and
verify. ``run.json`` gets the geometry of each board with the open connections and the
search time that the run measured for it.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import tempfile

from autopcb import jobs
from autopcb.findings import VerificationFindings
from autopcb.layout import Layout
from autopcb.native import Native
from autopcb.version import installed_version
from autopcb.workspace import Workspace
from demo.bare_project import BareProject


class RunRecorder:
    """Routes one project and records the boards on the way."""

    SECONDS = 30

    def __init__(self, native: Native, source: Path, output: Path, keep: frozenset):
        """Copy the project without its tracks, and refill the copy's zones.

        Inputs:
            native: KiCad toolchain.
            source: KiCad file of a project whose parts are placed.
            output: New folder for the copy, the record and the boards, outside the
                folder of the project.
            keep: Names of nets that keep their tracks, which get locked.
        Outputs:
            None. Raises ValueError when the output is inside the project's folder.
        """
        if output.is_relative_to(source.parent):
            raise ValueError(f"Select a folder outside the project: {output}")
        output.mkdir(parents=True)
        self.native, self.output, self.keep = native, output, keep
        self.bare = BareProject(source, output / "project", keep)
        self.project = self.bare.project
        self.storage = Workspace(output).storage(self.project.entry)
        self.layout = Layout(native, self.project, self.storage)
        self._refill()
        self.start_board = output / f"bare{self.project.board.suffix}"
        shutil.copy2(self.project.board, self.start_board)
        self.stages = []

    def _refill(self) -> None:
        """Fill the zones around the tracks that are left."""
        with tempfile.TemporaryDirectory(prefix="autopcb-demo-") as folder:
            self.native.call(
                "pcb",
                "drc",
                "--refill-zones",
                "--save-board",
                "--output",
                Path(folder) / "drc.rpt",
                self.project.board,
            )

    def _watch(self, record: dict) -> None:
        """Look at the best board when the run begins and after each round.

        Inputs:
            record: Progress record of the router.
        """
        begins = "run_id" in record and not self.stages
        if begins or record.get("event") == "round":
            self._keep(record["run_id"])

    def _keep(self, run_id: str) -> None:
        """Keep the best board of the run when it differs from the last one kept."""
        found = self.layout.compare(run_id)
        board, measured = found["after"], found["measured"]
        self.seconds = measured["seconds"]
        if not self.stages or board["tracks"] != self.stages[-1]["board"]["tracks"]:
            self.stages.append(
                {
                    "seconds": self.seconds,
                    "opens": measured["open_connections"],
                    "board": board,
                }
            )

    def __call__(self, rounds: int) -> dict:
        """Route the copy, apply the best board and verify it.

        Inputs:
            rounds: Search rounds after which the run pauses.
        Outputs:
            The record, which is also in ``run.json``.
        """
        locked = self.bare.locked()
        result = self.layout.preview(
            rounds=rounds, seconds=self.SECONDS, watch=self._watch
        )
        self._keep(result["run_id"])
        self.layout.apply(result["run_id"])
        report = jobs.verify(self.native, self.project, storage=self.storage)
        record = {
            "schema_version": 1,
            "board": self.project.entry.stem,
            "autopcb": installed_version(),
            "kicad": self.native.version,
            "rounds": result["attempted_rounds"],
            "seconds": self.seconds,
            "status": result["status"],
            "kept_nets": sorted(self.keep),
            "locked_tracks": len(locked),
            "locked_tracks_unchanged": locked == self.bare.locked(),
            "verification": VerificationFindings(report).summary(),
            "open_connections": report["native"]["open_connections"],
            "stages": self.stages,
        }
        (self.output / "run.json").write_text(json.dumps(record), encoding="utf-8")
        return record


class RecordCommand:
    """The command line of the recorder."""

    def __call__(self, argv: list[str] | None = None) -> int:
        """Record a run and print its result without the boards."""
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("source", type=Path, help="KiCad project to copy and route")
        parser.add_argument("output", type=Path, help="new folder for the record")
        parser.add_argument(
            "--keep",
            action="append",
            default=[],
            metavar="NET",
            help="keep and lock the tracks of this net; repeat for more nets",
        )
        parser.add_argument("--rounds", type=int, default=10)
        args = parser.parse_args(argv)
        recorder = RunRecorder(
            Native.discover(),
            args.source.resolve(),
            args.output.resolve(),
            frozenset(args.keep),
        )
        record = recorder(args.rounds)
        stages = [[stage["seconds"], stage["opens"]] for stage in record["stages"]]
        print(json.dumps({**record, "stages": stages}, indent=2))
        return 0


if __name__ == "__main__":
    raise SystemExit(RecordCommand()())
