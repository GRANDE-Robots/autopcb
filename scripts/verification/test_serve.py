"""test_serve.py: tests of the phone page server.

The phone page: token on every API call, workspace-only projects, one job per project.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import importlib.util
import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import socket
import ssl
import sys
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from unittest import mock

from autopcb import cli
from autopcb.jobs import ElectricalReview, publish_report
from autopcb.board_picture import BoardColors
from autopcb.kept_preview import KeptPreview
from autopcb.serve import (
    PAGE,
    SENTENCES,
    Job,
    JobRunner,
    PairingCode,
    PrivateFile,
    ServeApp,
    ServeCertificate,
    ServeToken,
    Server,
    TokenLockout,
)
from autopcb.version import VERSION
from autopcb.workspace import UserData, Workspace
from core.project import ProjectPaths, SourceSnapshot
from pcb.net_routing.apply_history import ApplyHistory
from pcb.net_routing.controller import CheckpointDecoder
from pcb.net_routing.coupled_pairs import CoupledPairs
from pcb.net_routing.resources import GIB, AvailableMemory, MemoryBudget
from pcb.policy_reader import read_config
from pcb.open_editor import OpenEditor


class HeldRunner(JobRunner):
    """Record jobs without starting KiCad; finishing is left to the test."""

    def _run(self, job, run_id):
        """Remember the job and the run id instead of running them."""
        self.last = (job, run_id)


class ServeTests(unittest.TestCase):
    """Tests of the phone page: the token, the workspace projects and the job limits."""

    TIME = r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d"  # the local time before a line of the log

    def setUp(self):
        """Create a temporary workspace with one project.

        A held runner and an app with the token ``secret`` serve it.
        """
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        root = Path(self.folder.name)
        board = root / "results" / "projects" / "Board"
        board.mkdir(parents=True)
        for suffix in (".kicad_pro", ".kicad_pcb", ".kicad_sch"):
            (board / f"Board{suffix}").write_text("", encoding="utf-8")
        self.entry = str((board / "Board.kicad_pro").resolve())
        workspace = Workspace(root)
        self.runner = HeldRunner(workspace)
        self.app = ServeApp(workspace, "secret", self.runner)
        self.auth = {"Authorization": "Bearer secret"}

    def run_command(self, code: str, kind=Job) -> Job:
        """The job that a command of some Python code leaves when it has ended."""
        job = kind("route", self.entry)
        command = [sys.executable, "-I", "-c", code]
        with mock.patch.object(self.runner, "command", return_value=command):
            JobRunner._run(self.runner, job, None)
        return job

    def call(self, method, url, body=None, headers=None):
        """Send one request to the app.

        Inputs:
            method: HTTP method.
            url: Request path.
            body: Object sent as JSON, or None for an empty body.
            headers: Request headers; the bearer-token headers when None.
        Outputs:
            The response status and payload.
        """
        status, _, payload = self.app.handle(
            method,
            url,
            headers if headers is not None else self.auth,
            json.dumps(body).encode() if body is not None else b"",
        )
        return status, payload

    def test_a_started_server_lists_the_preview_of_an_earlier_run(self):
        kept = {
            "run_id": "a" * 32,
            "status": "paused",
            "saved_board_opens": 9,
            "best_preview_opens": 3,
            "keep_placement": True,
            "ended_at": "2026-12-30T10:00:00+00:00",
        }
        entry = Path(self.entry)
        folder = self.app.workspace.storage(entry).results / "autoroute"
        folder.mkdir(parents=True)
        read = mock.patch.object(
            self.runner, "read", return_value={"kept_preview": kept}
        )
        with read as inspect:
            self.runner.recall([entry])
            inspect.assert_not_called()
            board = hashlib.sha256(entry.with_suffix(".kicad_pcb").read_bytes())
            inputs = {"Board.kicad_pcb": board.hexdigest()}
            (folder / f"{'a' * 32}.json").write_text(
                json.dumps({**kept, "checkpoint": {"inputs": inputs}}), encoding="utf-8"
            )
            newer = self.runner.start("verify", self.entry)
            self.runner.recall([entry])
            inspect.assert_called_once_with(self.entry, "inspect")
            inspect.return_value = {"kept_preview": None}
            self.runner.recall([entry])
            inspect.side_effect = ValueError("KiCad cannot read Board.kicad_pcb")
            self.runner.recall([entry])
            with mock.patch.object(KeptPreview, "records", side_effect=PermissionError):
                self.runner.recall([entry])
        _, payload = self.call("GET", "/api/jobs")
        latest, earlier = json.loads(payload)["jobs"]
        self.assertEqual(latest["id"], newer.id)
        self.assertEqual((earlier["action"], earlier["status"]), ("route", "paused"))
        self.assertEqual(earlier["report"], kept)
        ended = 1798624800.0
        self.assertEqual((earlier["started"], earlier["finished"]), (ended, ended))

        server = Server(self.app, "127.0.0.1", 0)
        asked = threading.Event()
        with mock.patch.object(self.runner, "recall", lambda _: asked.set()):
            running = threading.Thread(target=server.run)
            running.start()
            self.assertTrue(asked.wait(10))
            server.http.shutdown()
            running.join(10)

    def test_page_is_public_but_every_api_call_needs_the_token(self):
        self.assertEqual(self.call("GET", "/", headers={})[0], 200)
        self.assertEqual(self.call("GET", "/api/projects", headers={})[0], 401)
        self.assertEqual(
            self.call(
                "GET", "/api/projects", headers={"Authorization": "Bearer wrong"}
            )[0],
            401,
        )
        status, payload = self.call("GET", "/api/projects")
        self.assertEqual(
            (status, json.loads(payload)["projects"][0]["path"]), (200, self.entry)
        )

    def test_a_board_named_at_the_start_is_served_from_its_own_folder(self):
        folder = Path(self.folder.name) / "Elsewhere"
        folder.mkdir()
        chosen = (folder / "Mine.kicad_pro").resolve()
        chosen.write_text("", encoding="utf-8")
        request = {"project": str(chosen), "action": "verify"}
        self.assertEqual(self.call("POST", "/api/jobs", request)[0], 404)
        self.app = ServeApp(self.runner.workspace, "secret", self.runner, chosen=chosen)
        status, payload = self.call("GET", "/api/projects")
        self.assertEqual(
            (status, [item["name"] for item in json.loads(payload)["projects"]]),
            (200, ["Mine", "Board"]),
        )
        self.assertEqual(self.call("POST", "/api/jobs", request)[0], 202)
        self.assertEqual(self.runner.last[0].project, str(chosen))

    def test_a_workspace_project_named_by_its_board_is_listed_once(self):
        chosen = Path(self.entry).with_suffix(".kicad_pcb")
        app = ServeApp(self.runner.workspace, "secret", self.runner, chosen=chosen)
        self.assertEqual(app.projects(), [{"name": "Board", "path": str(chosen)}])

    def test_projects_of_the_same_name_are_told_apart_by_their_paths(self):
        chosen = Path(self.folder.name).resolve() / "Board.kicad_pro"
        app = ServeApp(self.runner.workspace, "secret", self.runner, chosen=chosen)
        self.assertEqual(
            [item["name"] for item in app.projects()], [str(chosen), self.entry]
        )

    def test_ten_wrong_tokens_quiet_an_address_but_the_right_token_still_works(self):
        now = [0.0]
        self.app.lockout = TokenLockout(clock=lambda: now[0])
        wrong = {"Authorization": "Bearer wrong"}
        with mock.patch("sys.stderr", new_callable=io.StringIO) as log:
            for _ in range(TokenLockout.ATTEMPTS):
                status, _, _ = self.app.handle("GET", "/api/projects", wrong, b"", "a")
                self.assertEqual(status, 401)
            quiet = self.app.handle("GET", "/api/projects", wrong, b"", "a")[0]
            right = self.app.handle("GET", "/api/projects", self.auth, b"", "a")[0]
            other = self.app.handle("GET", "/api/projects", wrong, b"", "b")[0]
            now[0] = TokenLockout.WINDOW_S
            later = self.app.handle("GET", "/api/projects", wrong, b"", "a")[0]
        self.assertEqual((quiet, right, other, later), (429, 200, 401, 401))
        self.assertEqual(
            log.getvalue().count("wrong access token from a\n"),
            TokenLockout.ATTEMPTS + 1,
        )
        self.assertRegex(log.getvalue(), rf"^{self.TIME} autopcb serve: wrong access")

    def test_info_always_answers_and_its_wrong_tokens_count(self):
        wrong = {"Authorization": "Bearer wrong"}
        with mock.patch("sys.stderr", new_callable=io.StringIO) as log:
            for _ in range(TokenLockout.ATTEMPTS + 5):
                status, _, body = self.app.handle("GET", "/api/info", wrong, b"", "a")
                self.assertEqual((status, json.loads(body)["authorized"]), (200, False))
            self.assertEqual(
                self.app.handle("GET", "/api/projects", wrong, b"", "a")[0], 429
            )
        self.assertEqual(log.getvalue().count("\n"), TokenLockout.ATTEMPTS)
        self.assertEqual(self.app.handle("GET", "/api/info", {}, b"", "a")[0], 200)
        status, _, body = self.app.handle("GET", "/api/info", self.auth, b"", "a")
        self.assertEqual((status, json.loads(body)["authorized"]), (200, True))

    def test_page_left_open_with_an_old_token_never_blocks_pairing_again(self):
        now = [0.0]
        self.app.lockout = TokenLockout(clock=lambda: now[0])
        stale = {"Authorization": "Bearer old"}
        refused = 0
        with mock.patch("sys.stderr", new_callable=io.StringIO) as log:
            for poll in range(100):
                now[0] = 3.0 * poll
                self.app.handle("GET", "/api/jobs", stale, b"", "phone")
                now[0] += 1.5
                status, _, body = self.app.handle(
                    "GET", "/api/info", self.auth, b"", "phone"
                )
                refused += status != 200 or not json.loads(body)["authorized"]
        self.assertEqual(refused, 0)
        self.assertLessEqual(log.getvalue().count("\n"), 5 * TokenLockout.ATTEMPTS)

    def test_a_full_disk_stops_an_apply_from_the_phone_in_plain_words(self):
        board = Path(self.entry).with_suffix(".kicad_pcb")
        full = "raise OSError(28, 'No space left on device')"
        untouched = (
            "AutoPCB could not save, because the disk is full. The board was not "
            "changed. Free some space, then try again."
        )
        # The command cannot print its report either, so only a traceback arrives.
        for code, told in (
            (full, untouched),
            (
                f"open({str(board)!r}, 'w').write('new'); {full}",
                "AutoPCB could not finish, because the disk is full. The saved board "
                "has changed. Free some space, then load the board again and check it.",
            ),
        ):
            with self.subTest(told=told):
                job = Job("apply", self.entry)
                command = [sys.executable, "-I", "-c", code]
                with mock.patch.object(self.runner, "command", return_value=command):
                    JobRunner._run(self.runner, job, "a" * 32)
                self.assertEqual((job.status, job.report), ("failed", {"error": told}))
        # The same for Undo, which saves the board as Apply does.
        job = Job("undo", self.entry)
        command = [sys.executable, "-I", "-c", full]
        with mock.patch.object(self.runner, "command", return_value=command):
            JobRunner._run(self.runner, job, "a" * 32)
        self.assertEqual((job.status, job.report), ("failed", {"error": untouched}))
        # Python raises this before the command starts, when one disk holds everything.
        none = FileNotFoundError(2, "No usable temporary directory found in ['/tmp']")
        job = Job("apply", self.entry)
        with mock.patch.object(tempfile, "mkdtemp", side_effect=none):
            JobRunner._run(self.runner, job, "a" * 32)
        self.assertEqual(job.report, {"error": untouched})

    def test_token_with_other_characters_is_wrong_not_an_error(self):
        odd = {"Authorization": "Bearer \xe9\u20ac"}
        with mock.patch("sys.stderr", new_callable=io.StringIO) as log:
            status, _, _ = self.app.handle("GET", "/api/projects", odd, b"", "a")
        self.assertEqual((status, log.getvalue().count("\n")), (401, 1))

    def test_the_jobs_place_says_loading_until_the_server_has_named_them(self):
        page = self.call("GET", "/", headers={})[1].decode()
        # Else it says that there are no jobs while that is not known.
        self.assertRegex(page, '<div id="jobs"[^>]* data-text="loading">')

    def test_page_announces_changes_and_shows_keyboard_focus(self):
        page = self.call("GET", "/", headers={})[1].decode()
        self.assertIn('id="jobs" class="empty" role="status" aria-live="polite"', page)
        self.assertIn(":focus-visible", page)
        self.assertIn('alt = local.text("board_alt", { name: project.name })', page)
        self.assertIn("<h1>AutoPCB</h1>", page)

    def test_token_in_the_url_is_never_accepted(self):
        self.assertEqual(
            self.call("GET", "/api/projects?token=secret", headers={})[0], 401
        )
        self.assertEqual(
            self.call("GET", "/api/board.svg?token=secret", headers={})[0], 401
        )

    def test_info_is_public_and_says_whether_the_token_is_right(self):
        status, payload = self.call("GET", "/api/info", headers={})
        info = json.loads(payload)
        self.assertEqual((status, info["product"], info["api"]), (200, "AutoPCB", 1))
        self.assertEqual(info["version"], VERSION)
        self.assertFalse(info["authorized"])
        self.assertTrue(json.loads(self.call("GET", "/api/info")[1])["authorized"])
        wrong = {"Authorization": "Bearer wrong"}
        self.assertFalse(
            json.loads(self.call("GET", "/api/info", headers=wrong)[1])["authorized"]
        )

    def test_pairing_link_keeps_the_token_in_the_fragment(self):
        server = Server(self.app, "127.0.0.1", 0)
        self.addCleanup(server.http.server_close)
        self.assertRegex(server.url, r"^http://127\.0\.0\.1:\d+/#token=secret$")

    def test_a_server_on_every_address_links_to_one_that_a_phone_can_open(self):
        if Server.reachable("0.0.0.0") == "0.0.0.0":
            self.skipTest("needs a network")
        server = Server(self.app, "0.0.0.0", 0)
        threading.Thread(target=server.run, daemon=True).start()
        self.addCleanup(server.http.shutdown)
        host, port = urllib.parse.urlsplit(server.url).netloc.split(":")
        self.assertNotEqual(host, "0.0.0.0")
        with socket.create_connection((host, int(port)), timeout=5):
            pass

    @unittest.skipUnless(importlib.util.find_spec("segno"), "needs autopcb[phone]")
    def test_pairing_code_draws_the_link(self):
        drawn = PairingCode.draw("http://127.0.0.1:8765/#token=secret", colored=False)
        self.assertGreater(len(drawn.splitlines()), 10)

    @unittest.skipUnless(importlib.util.find_spec("segno"), "needs autopcb[phone]")
    def test_pairing_code_is_white_on_black_in_a_terminal_of_any_color(self):
        link = "http://127.0.0.1:8765/#token=secret"
        plain = PairingCode.draw(link, colored=False).splitlines()
        self.assertEqual(
            PairingCode.draw(link, colored=True).splitlines(),
            [f"\033[38;5;231;48;5;16m{line}\033[0m" for line in plain],
        )

    def test_jobs_are_limited_to_known_actions_workspace_projects_and_one_per_project(
        self,
    ):
        self.assertEqual(
            self.call("POST", "/api/jobs", {"action": "rm", "project": self.entry})[0],
            400,
        )
        self.assertEqual(
            self.call(
                "POST", "/api/jobs", {"action": "verify", "project": "/etc/passwd"}
            )[0],
            404,
        )
        self.assertEqual(
            self.call("POST", "/api/jobs", {"action": "apply", "project": self.entry})[
                0
            ],
            400,
        )
        status, payload = self.call(
            "POST", "/api/jobs", {"action": "verify", "project": self.entry}
        )
        self.assertEqual((status, json.loads(payload)["status"]), (202, "running"))
        self.assertEqual(
            self.call("POST", "/api/jobs", {"action": "route", "project": self.entry})[
                0
            ],
            409,
        )
        self.assertEqual(
            self.runner.command(self.entry, "verify")[-3:],
            ["--project", self.entry, "verify"],
        )

    def test_undo_runs_autopcb_undo_for_the_copy_the_page_names(self):
        for request, argument in (
            (
                {"copy": "20261230T100000Z-Board.kicad_pcb"},
                ["--", "20261230T100000Z-Board.kicad_pcb"],
            ),
            ({"copy": "--help"}, ["--", "--help"]),
        ):
            with self.subTest(request=request):
                request = {**request, "action": "undo", "project": self.entry}
                status, _ = self.call("POST", "/api/jobs", request)
                self.assertEqual(status, 202)
                job, given = self.runner.last
                printed = """print('{"status": "undone"}')"""
                command = [sys.executable, "-I", "-c", printed]
                with mock.patch.object(
                    self.runner, "command", return_value=command
                ) as asked:
                    JobRunner._run(self.runner, job, given)
                asked.assert_called_once_with(self.entry, "undo", *argument)
                self.assertEqual(job.status, "undone")
                self.assertFalse(job.can_cancel)

    def test_undo_without_the_copy_is_refused_so_a_second_tap_undoes_nothing(self):
        for request in ({}, {"copy": ""}, {"copy": None}):
            with self.subTest(request=request):
                request = {**request, "action": "undo", "project": self.entry}
                self.assertEqual(self.call("POST", "/api/jobs", request)[0], 400)
        self.assertEqual(json.loads(self.call("GET", "/api/jobs")[1])["jobs"], [])

    def test_the_jobs_tell_which_apply_the_saved_board_can_undo(self):
        entry = Path(self.entry)
        board = entry.with_suffix(".kicad_pcb")

        def offers():
            """The copies that the server offers to put back."""
            return json.loads(self.call("GET", "/api/jobs")[1])["undo"]

        self.assertEqual(offers(), {})
        results = self.app.workspace.storage(entry).results
        history = ApplyHistory(results / "autoroute" / "preimages")
        board.write_bytes(b"routed")
        copy = history.keep("apply", board.name, b"bare", b"routed", run_id="a" * 32)
        self.assertEqual(offers(), {self.entry: copy.name})
        board.write_bytes(b"routed, then drawn on in KiCad")
        self.assertEqual(offers(), {})
        board.write_bytes(b"routed")
        board.unlink()
        self.assertEqual(offers(), {})

    def checked(self, findings: list, opens: int = 0) -> Path:
        """Publish a check of the project's files with these findings, as verify does."""
        entry = Path(self.entry)
        report = self.app.workspace.storage(entry).results / "verification.json"
        native = {"passed": False, "open_connections": opens, "findings": findings}
        hashes = SourceSnapshot.capture(ProjectPaths(entry)).hashes
        publish_report(report, {"native": native, "inputs": hashes})
        return report

    def problems(self) -> tuple[int, dict]:
        """The answer to the page's question for the project's problems."""
        url = "/api/problems?" + urllib.parse.urlencode({"project": self.entry})
        status, payload = self.call("GET", url)
        return status, json.loads(payload)

    def test_the_problems_of_the_last_check_are_listed_with_their_places(self):
        self.assertEqual(self.problems()[1], {"checked": None, "rows": []})
        found = {"check": "violations", "severity": "warning", "description": "Clipped"}
        places = [
            {**found, "positions_mm": [{"x": n, "y": 2, "description": f"Line {n}"}]}
            for n in range(60)
        ]
        sheet = {
            "check": "erc",
            "severity": "error",
            "description": "Pin not connected",
            "positions_mm": [{"x": 1, "y": 1, "description": "Pin 1"}],
        }
        report = self.checked([*places, sheet])
        status, listed = self.problems()
        self.assertEqual((status, listed["changed"]), (200, False))
        self.assertEqual(listed["checked"], report.stat().st_mtime)
        error, warning = listed["rows"]
        self.assertEqual(
            error,
            {
                "check": "Schematic",
                "severity": "error",
                "message": "Pin not connected",
                "on_board": False,
                "count": 1,
                "places": [{"name": "Pin 1", "at": [1, 1]}],
            },
        )
        self.assertEqual((warning["check"], warning["count"]), ("Board", 60))
        self.assertEqual(len(warning["places"]), 50)
        self.assertEqual(warning["places"][0], {"name": "Line 0", "at": [0, 2]})
        board = Path(self.entry).with_suffix(".kicad_pcb")
        board.write_text("drawn on since", encoding="utf-8")
        self.assertTrue(self.problems()[1]["changed"])
        board.unlink()
        self.assertTrue(self.problems()[1]["changed"])

    def test_a_check_report_that_cannot_be_read_is_told(self):
        report = self.checked([])
        report.write_text('{"inputs": {}}', encoding="utf-8")
        status, answer = self.problems()
        self.assertEqual(status, 400)
        self.assertEqual(
            answer["error"], f"The report of the last check cannot be read: {report}"
        )

    def test_a_board_picture_shows_the_saved_board_or_a_preview(self):
        saved = {"bounds": [[0, 0], [10, 10]], "tracks": [], "footprints": []}
        missing = {"start": [1, 1], "end": [2, 2], "label": "GND"}
        reports = {
            ("inspect",): {"geometry": saved},
            ("compare", "b" * 32): {"after": {**saved, "open": [missing]}},
        }

        def read(project, *arguments):
            """The report of a reader that was asked for the test's project."""
            self.assertEqual(project, self.entry)
            return reports[arguments]

        url = "/api/board.svg?" + urllib.parse.urlencode({"project": self.entry})
        with mock.patch.object(self.runner, "read", read):
            status, picture = self.call("GET", url)
            self.assertEqual((status, picture[:4]), (200, b"<svg"))
            self.assertNotIn(BoardColors.OPEN.encode(), picture)
            preview = self.call("GET", f"{url}&run_id={'b' * 32}")[1]
            self.assertIn(BoardColors.OPEN.encode(), preview)

    def test_a_reader_that_fails_tells_why(self):
        for code, reason in (
            ("""print('{"error": "No board"}'); raise SystemExit(2)""", "No board"),
            ("raise SystemExit('It broke')", "It broke\n"),
        ):
            command = [sys.executable, "-I", "-c", code]
            with (
                self.subTest(reason=reason),
                mock.patch.object(self.runner, "command", return_value=command),
                self.assertRaises(ValueError) as failed,
            ):
                self.runner.read(self.entry, "inspect")
            self.assertEqual(str(failed.exception), reason)

    def test_a_job_s_report_leaves_out_the_list_of_open_connections(self):
        report = {"status": "paused", "best_preview_opens": 2, "open_items": [[], []]}
        job = self.run_command(f"print({json.dumps(report)!r})")
        self.assertEqual(job.status, "paused")
        self.assertEqual(job.report, {"status": "paused", "best_preview_opens": 2})

    def test_a_job_s_report_counts_the_findings_and_leaves_out_their_list(self):
        counted = {"passed": False, "open_connections": 2}
        warning = {"check": "DRC", "severity": "warning", "positions_mm": []}
        findings = [{**warning, "description": text} for text in ("Small", "Near")]
        report = {"status": "blocked", "native": {**counted, "findings": findings}}
        job = self.run_command(f"print({json.dumps(report)!r})")
        self.assertEqual(
            job.report,
            {
                "status": "blocked",
                "native": counted,
                "found": "0 other errors · 2 warnings",
            },
        )

    def test_a_job_ends_as_failed_whatever_went_wrong(self):
        job = Job("apply", self.entry)
        with mock.patch.object(self.runner, "command", side_effect=TypeError("odd")):
            JobRunner._run(self.runner, job, 5)
        self.assertEqual((job.status, job.report), ("failed", {"error": "odd"}))
        self.assertIsNotNone(job.finished)

    def test_a_cancelled_job_is_never_called_failed(self):
        called = []

        class WatchedJob(Job):
            """A job that keeps every status it gets."""

            def __setattr__(self, name, value):
                """Note a status before it is kept."""
                if name == "status":
                    called.append(value)
                super().__setattr__(name, value)

        job = WatchedJob("route", self.entry, cancelled=True)
        with mock.patch.object(self.runner, "command", side_effect=OSError("ended")):
            JobRunner._run(self.runner, job, None)
        self.assertEqual(called, ["running", "cancelled"])

    def test_a_job_tells_for_how_long_it_runs_or_ran(self):
        job = Job("route", self.entry, started=100.0)
        with mock.patch("time.time", return_value=142.7):
            self.assertEqual(job.as_dict()["seconds"], 42)
        job.finished = 105.5
        self.assertEqual(job.as_dict()["seconds"], 5)

    def cancelled(self, action: str, code: str, ready: str = "") -> tuple[dict, dict]:
        """Cancel a job that runs some Python code.

        Inputs:
            action: Action of the job.
            code: What its command runs.
            ready: Name of the file that the command writes when it may be cancelled;
                empty to cancel it before its process is there.
        Outputs:
            The job as the server answers the wish, and as it is once it has ended.
        """
        runner = JobRunner(self.runner.workspace)
        self.app.runner = runner
        command = [sys.executable, "-I", "-c", code]
        held = threading.Event()

        def made(*_):
            """The command, once the test lets the job start its process."""
            held.wait(10)
            return command

        with mock.patch.object(runner, "command", made):
            job = runner.start(action, self.entry)
            if ready:
                held.set()
                for _ in range(1000):
                    if Path(ready).exists():
                        break
                    time.sleep(0.02)
            status, answer = self.call("POST", "/api/cancel", {"job": job.id})
            held.set()
            for _ in range(1000):
                if job.finished:
                    break
                time.sleep(0.02)
        self.assertEqual(status, 200)
        return json.loads(answer), job.as_dict()

    def test_a_running_search_or_check_can_be_cancelled(self):
        ready = Path(self.folder.name) / "ready"
        scratch = Path(self.folder.name) / "scratch"
        code = (
            "import pathlib, tempfile, time\n"
            f"pathlib.Path({str(scratch)!r}).write_text(tempfile.mkdtemp())\n"
            f"pathlib.Path({str(ready)!r}).touch()\n"
            "time.sleep(60)"
        )
        for action in ("route", "verify"):
            for moment in ("", str(ready)):
                with self.subTest(action=action, moment=moment):
                    ready.unlink(missing_ok=True)
                    asked, ended = self.cancelled(action, code, moment)
                    # Windows ends the process before the server answers the wish.
                    self.assertIn(asked["status"], ("running", "cancelled"))
                    self.assertFalse(asked["can_cancel"])
                    self.assertEqual(
                        (ended["status"], ended["report"]), ("cancelled", {})
                    )
                    self.assertLess(ended["seconds"], 30)
        # A process that Windows ends by force cannot delete its own files.
        self.assertFalse(Path(scratch.read_text(encoding="utf-8")).exists())

    def test_a_server_that_stops_leaves_no_temporary_folder_of_its_job(self):
        code = (
            "import sys, threading, time\n"
            "from autopcb.serve import JobRunner\n"
            "runner = JobRunner(None)\n"
            "work = [sys.executable, '-I', '-c', 'import time; time.sleep(0.5)']\n"
            "runner.command = lambda *_: work\n"
            "asked = 'verify', 'a'\n"  # by a request, whose thread is a daemon
            "threading.Thread(target=runner.start, args=asked, daemon=True).start()\n"
            "while not any(job.process for job in [*runner.jobs.values()]):\n"
            "    time.sleep(0.01)"
        )
        scratch = Path(self.folder.name) / "scratch"
        scratch.mkdir()
        temporary = dict.fromkeys(("TMPDIR", "TEMP", "TMP"), str(scratch))
        environment = {**JobRunner.environment(), **temporary}
        subprocess.run([sys.executable, "-c", code], env=environment, check=True)
        self.assertEqual(list(scratch.iterdir()), [])

    def test_a_job_that_changes_or_writes_files_is_not_cancelled(self):
        asked, ended = self.cancelled("export", """print('{"status": "draft"}')""")
        self.assertEqual((asked["can_cancel"], ended["status"]), (False, "draft"))
        self.assertEqual(self.call("POST", "/api/cancel", {"job": "none"})[0], 404)

    def test_a_job_that_ended_before_the_wish_keeps_its_result(self):
        ready = Path(self.folder.name) / "ready"
        code = (
            "import pathlib, signal, time\n"
            "signal.signal(signal.SIGTERM, lambda *_: None)\n"
            """print('{"status": "paused"}', flush=True)\n"""
            f"pathlib.Path({str(ready)!r}).touch()\n"
            "time.sleep(1)"
        )
        ended = self.cancelled("route", code, str(ready))[1]
        self.assertEqual(ended["status"], "paused")

    def test_a_running_preview_tells_how_far_it_is(self):
        seen = []

        class WatchedJob(Job):
            """A job that keeps every report it gets."""

            def __setattr__(self, name, value):
                """Note a report before it is kept."""
                if name == "report" and value:
                    seen.append(value)
                super().__setattr__(name, value)

        job = self.run_command(
            "import sys\n"
            """print('{"event": "stage", "message": "Planning"}', file=sys.stderr)\n"""
            """print('{"event": "round", "preview_opens": 7}', file=sys.stderr)\n"""
            """print('{"event": "step", "step": "check"}', file=sys.stderr)\n"""
            """print('No board')\n""",
            WatchedJob,
        )
        step = {"event": "step", "step": "check"}
        self.assertEqual(
            seen[:2],
            [{"best_preview_opens": 7}, {"best_preview_opens": 7, "step": step}],
        )
        self.assertEqual(job.status, "failed")

    def test_a_command_without_a_report_leaves_its_last_words(self):
        job = self.run_command(
            "import sys\n"
            """print('{"event": "round", "preview_opens": 7}', file=sys.stderr)\n"""
            "sys.exit('The board is gone')"
        )
        self.assertEqual(job.status, "failed")
        self.assertEqual(job.report, {"error": "The board is gone\n"})

    def test_server_answers_over_http_with_the_token(self):
        server = Server(self.app, "127.0.0.1", 0)
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        self.addCleanup(server.http.shutdown)
        base = server.url.split("/#")[0]
        with urllib.request.urlopen(
            urllib.request.Request(base + "/api/jobs", headers=self.auth)
        ) as response:
            self.assertEqual(json.loads(response.read()), {"jobs": [], "undo": {}})
        with self.assertRaises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(base + "/api/jobs?token=wrong")
        self.assertEqual(refused.exception.code, 401)

    def test_a_request_without_the_token_is_refused_before_its_body_is_read(self):
        server = Server(self.app, "127.0.0.1", 0)
        threading.Thread(target=server.run, daemon=True).start()
        self.addCleanup(server.http.shutdown)
        with socket.create_connection(server.http.server_address[:2], 10) as client:
            client.sendall(
                b"POST /api/jobs HTTP/1.1\r\nContent-Length: 9999999\r\n\r\n"
            )
            self.assertIn(b" 401 ", client.recv(100))

    def test_a_client_that_says_nothing_is_dropped_after_a_minute(self):
        server = Server(self.app, "127.0.0.1", 0)
        handler = server.http.RequestHandlerClass
        self.assertEqual(handler.timeout, 60)
        threading.Thread(target=server.run, daemon=True).start()
        self.addCleanup(server.http.shutdown)
        with (
            mock.patch.object(handler, "timeout", 0.1),
            socket.create_connection(server.http.server_address[:2], 10) as client,
        ):
            self.assertEqual(client.recv(1), b"")

    def test_server_starts_without_looking_up_a_host_name(self):
        with mock.patch("socket.getfqdn") as lookup:
            server = Server(self.app, "127.0.0.1", 0)
        self.addCleanup(server.http.server_close)
        lookup.assert_not_called()
        self.assertEqual(server.http.server_port, server.http.server_address[1])

    def test_only_addresses_beyond_this_computer_need_tls(self):
        for host in ("127.0.0.1", "127.4.5.6", "::1", "localhost"):
            self.assertTrue(ServeCertificate.local(host), host)
        for host in ("0.0.0.0", "192.168.1.20", "100.64.0.7", "laptop.tail.ts.net"):
            self.assertFalse(ServeCertificate.local(host), host)

    @unittest.skipUnless(
        importlib.util.find_spec("cryptography"), "needs autopcb[phone]"
    )
    def test_certificate_is_kept_between_runs_with_a_private_key(self):
        folder = Path(self.folder.name) / "serve"
        certificate = ServeCertificate(folder)
        self.assertTrue(certificate())
        pin = certificate.pin()
        self.assertRegex(pin, r"^[0-9a-f]{64}$")
        self.assertTrue(ServeCertificate(folder)())
        self.assertEqual(ServeCertificate(folder).pin(), pin)
        if os.name == "posix":
            self.assertEqual(certificate.key.stat().st_mode & 0o777, 0o600)
        certificate.cert.write_text("damaged", encoding="ascii")
        certificate.key.chmod(0o644)
        self.assertTrue(certificate())
        self.assertNotEqual(certificate.pin(), pin)
        if os.name == "posix":
            self.assertEqual(certificate.key.stat().st_mode & 0o777, 0o600)

    def test_token_is_kept_between_runs_in_a_file_only_its_owner_reads(self):
        folder = Path(self.folder.name) / "serve"
        token = ServeToken(folder)()
        self.assertRegex(token, r"^[A-Za-z0-9_-]{22}$")
        self.assertEqual(ServeToken(folder)(), token)
        kept = folder / "token"
        self.assertEqual(kept.read_text(encoding="ascii"), token)
        kept.chmod(0o644)
        self.assertEqual(ServeToken(folder)(), token)
        if os.name == "posix":
            self.assertEqual(kept.stat().st_mode & 0o777, 0o600)
        replaced = ServeToken(folder).new()
        self.assertNotEqual(replaced, token)
        self.assertEqual(ServeToken(folder)(), replaced)
        if os.name == "posix":
            self.assertEqual(kept.stat().st_mode & 0o777, 0o600)
        for damaged in ("", "short", "\xff" * 22):
            kept.write_bytes(damaged.encode("latin-1"))
            self.assertRegex(ServeToken(folder)(), r"^[A-Za-z0-9_-]{22}$")
        self.assertEqual([path.name for path in folder.iterdir()], ["token"])

    def serve(self, *arguments):
        """Run ``autopcb serve`` up to the point where it would start serving.

        Inputs:
            arguments: Extra command-line arguments.
        Outputs:
            The token in the pairing link.
        """
        status, _ = self.start(*arguments)
        self.assertEqual(status, 0)
        return re.search(r"#token=([^&\s]+)", self.links[0][0]).group(1)

    def refused(self, *arguments):
        """The error of a ``serve`` command that must not start."""
        status, printed = self.start(*arguments)
        report = json.loads(printed)
        self.assertEqual((status, report["status"]), (2, "blocked"))
        return report["error"]

    def start(
        self, *arguments, before=(), workspace=True, encoding="utf-8", terminal=False
    ):
        """Run ``serve`` once and return its exit status and what it printed.

        The per-user folder is ``user`` in the temporary folder and the socket is
        closed without serving a request. ``links`` then holds what a running server
        had in its pairing link files, with the files' permissions.

        Inputs:
            arguments: Extra command-line arguments.
            before: Arguments that stand before ``serve``.
            workspace: Whether the command names the temporary folder as workspace.
            encoding: Encoding of the output.
            terminal: Whether the output is a terminal.
        """
        user = Path(self.folder.name) / "user"
        printed = io.TextIOWrapper(io.BytesIO(), encoding=encoding)
        printed.isatty = lambda: terminal
        chosen = ("--workspace", self.folder.name) if workspace else ()
        self.links = []

        def serve(server):
            """Read the link files as a client would, and close the socket."""
            for path in Path(self.folder.name).rglob("pairing-link-*.txt"):
                mode = path.stat().st_mode & 0o777
                self.links.append((path.read_text(encoding="utf-8"), mode))
            if terminal:
                self.links.append((server.url, None))
            server.http.server_close()

        with (
            mock.patch.object(UserData, "__call__", return_value=user),
            mock.patch.object(Server, "run", serve),
            mock.patch("signal.signal"),
            contextlib.redirect_stdout(printed),
        ):
            status = cli.main([*chosen, *before, "serve", "--port", "0", *arguments])
        printed.flush()
        # Windows ends each line with CR LF, which a reader of the output takes off.
        text = printed.buffer.getvalue().decode(encoding)
        return status, text.replace("\r\n", "\n")

    def test_serve_keeps_its_token_across_restarts_until_a_new_one_is_asked_for(self):
        first = self.serve()
        kept = Path(self.folder.name) / "user" / "serve" / "token"
        self.assertEqual(kept.read_text(encoding="ascii"), first)
        self.assertEqual(self.serve(), first)
        replaced = self.serve("--new-token")
        self.assertNotEqual(replaced, first)
        self.assertEqual(self.serve(), replaced)

    def test_serve_never_sends_the_kept_token_over_plain_http_beyond_this_computer(
        self,
    ):
        kept = self.serve()
        with mock.patch.object(ServeCertificate, "__call__", return_value=False):
            exposed = self.serve("--host", "0.0.0.0")
            self.assertNotEqual(exposed, kept)
            self.assertNotEqual(self.serve("--host", "0.0.0.0", "--new-token"), exposed)
        self.assertEqual(self.serve(), kept)

    def test_serve_refuses_a_project_that_does_not_exist(self):
        status, printed = self.start(before=("--project", "missing.kicad_pro"))
        self.assertEqual(status, 2)
        self.assertIn("no KiCad project at missing.kicad_pro", printed)

    def test_serve_says_when_only_this_computer_can_open_the_link(self):
        self.assertIn("A phone needs --host", self.start()[1])
        with mock.patch.object(ServeCertificate, "__call__", return_value=False):
            printed = self.start("--host", "0.0.0.0")[1]
        self.assertIn("Open this link on your phone", printed)

    def test_serve_keeps_running_when_its_output_cannot_hold_the_qr_code(self):
        with (
            mock.patch.object(ServeCertificate, "__call__", return_value=False),
            mock.patch.object(PairingCode, "draw", return_value="\u2588"),
        ):
            status, _ = self.start(
                "--host", "0.0.0.0", encoding="cp1252", terminal=True
            )
        self.assertEqual(status, 0)

    def test_serve_keeps_the_token_out_of_output_that_is_not_a_terminal(self):
        with (
            mock.patch.object(ServeCertificate, "__call__", return_value=False),
            mock.patch.object(PairingCode, "draw", return_value="the code") as draw,
        ):
            status, printed = self.start("--host", "0.0.0.0")
        self.assertEqual(status, 0)
        ((link, mode),) = self.links
        self.assertRegex(link, r"^http://[^/]+:\d+/#token=[\w-]{22}\n$")
        address, token = link.strip().split("/#token=")
        self.assertNotIn(token, printed)
        self.assertNotIn("#token", printed)
        self.assertIn(f"Address without the token: {address}/", printed)
        path = re.search(r"^(.+pairing-link-\d+\.txt)$", printed, re.M).group(1)
        self.assertEqual(
            Path(path).parent, Path(self.folder.name).resolve() / "results" / "serve"
        )
        self.assertFalse(Path(path).exists(), "the link goes when the server stops")
        if os.name == "posix":
            self.assertEqual(mode, 0o600)
        draw.assert_not_called()

    def test_serve_prints_the_link_and_its_code_in_a_terminal(self):
        with (
            mock.patch.object(ServeCertificate, "__call__", return_value=False),
            mock.patch.object(PairingCode, "draw", return_value="the code"),
        ):
            status, printed = self.start("--host", "0.0.0.0", terminal=True)
        self.assertEqual(status, 0)
        self.assertIn(self.links[-1][0], printed)
        self.assertIn("the code", printed)
        self.assertEqual(list(Path(self.folder.name).rglob("pairing-link-*")), [])

    def test_serve_stops_when_the_link_can_be_told_nowhere(self):
        with mock.patch.object(PrivateFile, "write", side_effect=OSError("no room")):
            with mock.patch.object(ServeToken, "__call__", return_value="k" * 22):
                error = self.refused()
        self.assertIn("no room", error)
        self.assertIn("in a terminal", error)

    def test_an_installed_server_opens_the_workspace_of_the_desktop(self):
        with (
            mock.patch.object(sys, "frozen", True, create=True),
            mock.patch("autopcb.native.Native.prepare_tools"),
        ):
            status, printed = self.start(workspace=False)
        self.assertEqual(status, 0)
        workspace = (Path(self.folder.name) / "user" / "Workspace").resolve()
        self.assertIn(f"AutoPCB is serving {workspace}.", printed)

    def test_a_server_that_cannot_start_does_not_replace_the_token(self):
        kept = self.serve()
        with mock.patch.object(Server, "__init__", side_effect=OSError("in use")):
            self.assertEqual(self.refused("--new-token"), "in use")
        self.assertEqual(self.serve(), kept)

    def test_serve_works_with_a_token_of_its_own_when_none_can_be_kept(self):
        with mock.patch.object(ServeToken, "new", side_effect=OSError("read-only")):
            self.assertRegex(self.serve(), r"^[A-Za-z0-9_-]{22}$")
            self.assertEqual(self.refused("--new-token"), "read-only")

    BROWSER = """
const box = () => ({ textContent: process.argv.at(-2), replaceChildren() {}, append() {}, setAttribute() {}, addEventListener() {}, querySelector: box });
const tabs = ["board", "jobs", "problems"].map((place) => (
  { dataset: { place }, marks: {}, setAttribute(name, value) { this.marks[name] = value; } }));
globalThis.stage = { tabs, latest: box(), check: box() };
globalThis.document = {
  documentElement: {}, createElement: box, querySelector: box,
  getElementById: (id) => stage[id] || box(),
  querySelectorAll: (which) => which === "nav button" ? tabs : [],
};
Object.defineProperty(globalThis, "navigator", { value: { languages: ["en"] } });
globalThis.location = { hash: "#token=old", pathname: "/" };
globalThis.history = { replaceState() {}, pushState(state) { this.state = state; } };
globalThis.sessionStorage = { setItem() {}, getItem: () => "" };
let asked = 0;
globalThis.fetch = async () => {
  asked += 1;
  return { ok: false, status: Number(process.argv.at(-1)), json: async () => ({ error: "refused" }) };
};
const timers = [];
globalThis.setInterval = (callback) => timers.push(callback);
globalThis.clearInterval = (id) => { timers[id - 1] = null; };
"""

    SCREEN = """
/** An element that remembers what the page puts into it. */
class Part {
  constructor(tag, parts = []) { Object.assign(this, { tag, parts, words: "", marks: {}, built: 0, dataset: {}, style: {} }); }
  get textContent() { return this.words + this.parts.map((part) => part.textContent ?? part).join(""); }
  set textContent(words) { Object.assign(this, { words, parts: [] }); }
  append(...parts) { this.parts.push(...parts); }
  replaceChildren(...parts) { this.textContent = ""; this.append(...parts); this.built += 1; }
  setAttribute(name, value) { this.marks[name] = value; }
  removeAttribute(name) { delete this[name]; }
  querySelector() { return this.inner ||= new Part("p"); }
  scrollIntoView() {}
  focus() { this.focused = true; }
  showModal() { this.open = true; }
  close() { this.open = false; this.onclose?.(); }
  all() { return [this, ...this.parts.flatMap((part) => part.all ? part.all() : [])]; }
}
const parts = {}, actions = ["verify", "route", "export", "undo"].map(() => new Part("button"));
const part = (id) => parts[id] ||= new Part(id);
const tabs = stage.tabs;
parts.latest = stage.latest;  // the page gave these their handlers when it loaded
parts.check = stage.check;
Object.assign(marks, { picture: part("board"), line: part("marked") });
Object.assign(problems, { head: part("problems-head"), box: part("problems"), check: part("check") });
actions.forEach((button, n) => {
  const action = ["verify", "route", "export", "undo"][n];
  button.onclick = () => start(action, action === "undo" ? { copy: offers[selected.path] } : {});
});
parts.undo = actions.at(-1);
document.getElementById = part;
document.createElement = (tag) => new Part(tag);
document.querySelector = (which) => which === "dialog[open]" ? globalThis.top : part(which);
document.querySelectorAll = (which) => which === ".project" ? part("projects").parts
  : which === "dialog[open]" ? [part("viewer"), part("message")].filter((dialog) => dialog.open)
  : [...actions, ...(which.startsWith("main") ? part("jobs").all().filter((node) => node.tag === "button") : [])];
URL.createObjectURL = (blob) => blob;
URL.revokeObjectURL = () => {};
globalThis.scrollTo = (across, down) => { part("scrolled").to = down; };
const asked = [];
const lost = async () => { throw new TypeError("Failed to fetch"); };
const says = (body, status = 200) => async () => ({ ok: status < 400, status, json: async () => body, blob: async () => body });
let answers = {};  // by path, for the requests to come
globalThis.fetch = async (path, { body }) => {
  const name = path.split("?")[0].slice(5) + (body ? "+" : "");
  asked.push(body ? `${name} ${body}` : name);
  return (answers[name] || says({ jobs: [], projects: [] }))();
};
const settled = () => new Promise((done) => setTimeout(done, 5));
"""

    def screen_output(self, *steps: str) -> list:
        """What the page's document says after its script and some steps ran in Node.js.

        Inputs:
            steps: Script of each step, which returns a value.
        Outputs:
            The value of each step.
        """
        runs = "\n".join(
            f"told.push(await (async () => {{ {step} }})());" for step in steps
        )
        tail = (
            f"(async () => {{ {self.SCREEN}\nawait settled(); refresh(); await settled();"
            f" asked.length = 0; const told = [];\n{runs}\n"
            "console.log(JSON.stringify(told)); })();"
        )
        return json.loads(self.page_output(tail).splitlines()[-1])

    def page_output(self, tail: str, status: str = "200") -> str:
        """Run the page's script in Node.js and return what it prints.

        Inputs:
            tail: script to run after the page's own.
            status: HTTP status of every answer the page gets.
        """
        page = PAGE.read_text("utf-8")
        script = re.search(r"<script>(.*)</script>", page, re.S)
        texts = re.search(r'<script id="texts".*?>(.*?)</script>', page, re.S)
        sentences = json.dumps(SENTENCES.read_text(encoding="utf-8"))
        browser = f"{self.BROWSER}stage.sentences = {{ textContent: {sentences} }};"
        return subprocess.run(
            ["node", "-", texts.group(1), status],
            # A command line on Windows holds at most 32,767 characters.
            input=browser + script.group(1) + tail,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
            timeout=60,
        ).stdout.strip()

    def job_list(self, jobs: list[dict]) -> list[list[str]]:
        """The tag and the text of everything on the page's job list.

        Inputs:
            jobs: jobs the server answers with, newest first.
        """
        tail = f"""
globalThis.fetch = async () => ({{ ok: true, status: 200, json: async () => ({{ jobs: {json.dumps(jobs)} }}) }});
const made = [];
document.createElement = (tag) => {{ const node = box(); made.push([tag, node]); return node; }};
loadJobs().then(() => console.log(JSON.stringify(made.map(([tag, node]) => [tag, node.textContent]))));
"""
        return json.loads(self.page_output(tail).splitlines()[-1])

    def apply_buttons(self, jobs: list[dict]) -> int:
        """Count the buttons on the page's job list; ``jobs`` as for ``job_list``."""
        return sum(tag == "button" for tag, _ in self.job_list(jobs))

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_page_shows_each_sentence_of_the_program_in_its_language(self):
        catalogue = json.loads(SENTENCES.read_text(encoding="utf-8"))["sentences"]
        # Each sentence with a value in each place, as the program fills it.
        rows = [
            {
                language: re.sub(
                    r"\{(\w+)\}",
                    lambda name: "7" if name[1] == "count" else f"<{name[1]}>",
                    text,
                )
                for language, text in row.items()
            }
            for row in catalogue
        ]
        english = json.dumps([row["en"] for row in rows])
        for language in ("es", "hi", "zh-Hans"):
            tail = f"""
const page = new Localization(local.catalogue, ["{language}"],
  JSON.parse(stage.sentences.textContent).sentences);
console.log(JSON.stringify({english}.map((sentence) => page.explain(sentence))));
"""
            with self.subTest(language=language):
                self.assertEqual(
                    json.loads(self.page_output(tail).splitlines()[-1]),
                    [row[language] for row in rows],
                )

    def stops(self) -> list[str]:
        """What most often stops a route or an apply, as the program writes it."""
        folder = Path(self.folder.name)
        (folder / "autopcb.json").write_text("{", encoding="utf-8")
        sheet = '(kicad_sch (sheet (property "Sheetfile" "sub.kicad_sch")))'
        (folder / "top.kicad_sch").write_text(sheet, encoding="utf-8")
        said = [
            CheckpointDecoder.changed_files({"a.kicad_pcb": "1"}, {}),
            CheckpointDecoder.changed_files({"a": "1", "b": "1"}, {}),
            CheckpointDecoder.changed_files(dict.fromkeys("abcde", "1"), {}),
            f"The routing settings have {CheckpointDecoder.CHANGED}",
        ]
        room = AvailableMemory(physical=8 * GIB, commit=GIB)
        for call in (
            lambda: read_config(folder / "autopcb.json"),
            lambda: ProjectPaths(folder / "top.kicad_sch").sheets(),
            lambda: MemoryBudget.plan(room, memory_gib=1),
            lambda: MemoryBudget.plan(room, memory_gib=3),
        ):
            with self.assertRaises((ValueError, MemoryError)) as stopped:
                call()
            said.append(str(stopped.exception))
        return said

    # Written where only KiCad's Python can bring them about.
    STOPS_IN_KICAD = (
        "An older KiCad saved this board, and routing cannot tell the new file format "
        "from a change. Open the board in KiCad's PCB editor, save it once, and route "
        "again.",
        "The board gives several items the same ID, among them pad 1 of R1. Open the "
        "board in KiCad's PCB editor, which gives each its own ID, then save it and "
        "retry.",
        "a.kicad_dru is not saved as UTF-8, so KiCad can skip a rule in it (line 3). "
        "Save the file as UTF-8 in a text editor.",
        "KiCad cannot read a.kicad_dru and would check the board without any of its "
        "rules. In KiCad's PCB editor, open File > Board Setup > Custom Rules, choose "
        "Check Rule Syntax and correct what it names.",
        "Routing inputs or policy changed; discard this result and retry",
        "Routing policy or design evidence changed during preparation",
        "Routing tools changed; use run --renew RUN_ID to revalidate the preview "
        "with current code",
        "KiCad DRC timed out after 1800 seconds. ",
    )

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_page_translates_what_most_often_stops_a_route_or_an_apply(self):
        reasons = [*self.stops(), *self.STOPS_IN_KICAD]
        tail = f"""
const hindi = new Localization(local.catalogue, ["hi"],
  JSON.parse(stage.sentences.textContent).sentences);
console.log(JSON.stringify({json.dumps(reasons)}.map((one) => hindi.explain(one))));
"""
        shown = json.loads(self.page_output(tail).splitlines()[-1])
        for reason, words in zip(reasons, shown):
            with self.subTest(reason=reason[:60]):
                self.assertRegex(words, "[\u0900-\u097f]")

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_page_translates_the_program_s_reasons_and_leaves_kicad_s(self):
        refusal = ApplyHistory(Path(self.folder.name) / "none").refusal("0" * 64)
        reasons = [
            ElectricalReview.MISSING,
            refusal,
            f"differential pair /A+ / /A-: {CoupledPairs.DRAWN}",
            "The board in KiCad has changes that are not saved (a track). KiCad makes "
            "some itself when it opens a board of an older version. "
            + OpenEditor.BEFORE_UNDO,
        ]
        kicad = "Missing connection between items"
        report = {
            "error": refusal,
            "action": "undo",
        }
        export = {
            "blockers": [ElectricalReview.MISSING, kicad],
            "found": "0 errors · 2 warnings",
        }
        tail = f"""
const hindi = new Localization(local.catalogue, ["hi"],
  JSON.parse(stage.sentences.textContent).sentences);
console.log(JSON.stringify({json.dumps([*reasons, kicad])}.map((one) => hindi.explain(one))));
local.sentences = hindi.sentences;
console.log(summary({json.dumps({"report": report})}));
console.log(summary({json.dumps({"action": "export", "report": export})}));
"""
        said, error, blockers = self.page_output(tail).splitlines()[-3:]
        said = json.loads(said)
        for reason, shown in zip(reasons, said):
            self.assertRegex(shown, "[\u0900-\u097f]", reason)
            self.assertNotIn("KiCad makes some", shown)
        self.assertEqual(said[-1], kicad)
        self.assertEqual(error, said[1])
        catalogue = json.loads(SENTENCES.read_text(encoding="utf-8"))["sentences"]
        hi = {row["en"]: row["hi"] for row in catalogue}
        self.assertEqual(
            blockers,
            " · ".join(
                (
                    hi["{count} errors"].replace("{count}", "0"),
                    hi["{count} warnings"].replace("{count}", "2"),
                    said[0],
                    kicad,
                )
            ),
        )

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_page_stops_asking_once_its_token_is_refused(self):
        tail = """
setTimeout(async () => {
  for (let tick = 0; tick < 5; tick += 1) { for (const timer of timers) if (timer) await timer(); }
  console.log(asked);
}, 0);
"""
        asked = {
            status: self.page_output(tail, status) for status in ("401", "429", "500")
        }
        self.assertEqual(asked, {"401": "2", "429": "2", "500": "12"})

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_page_tells_when_the_computer_is_silent_and_recovers(self):
        tail = """
const shown = {};
document.getElementById = (id) => shown[id] ||= Object.assign(box(), {
  textContent: "",
  replaceChildren(...nodes) { this.textContent = ""; this.append(...nodes); },
  append(...nodes) { this.textContent += nodes.map((node) => node.textContent).join(); },
});
const lost = async () => { throw new TypeError("Failed to fetch"); };
const asleep = (path, { signal }) => new Promise((done, fail) => {
  signal.addEventListener("abort", () => fail(new Error("aborted")));
});
const well = async (path) => ({
  ok: true, status: 200, json: async () => ({ jobs: [], projects: [{ name: "Board", path: "b" }] }),
});
globalThis.setTimeout = (callback) => queueMicrotask(callback);
setImmediate(async () => {
  for (const answer of [lost, well, asleep, well]) {
    globalThis.fetch = answer;
    for (const timer of timers) await timer();
    console.log(shown.projects.textContent + "|" + shown.jobs.textContent);
  }
});
"""
        page = PAGE.read_text("utf-8")
        silent = json.loads(re.search(r'"unreachable": (".*?")', page).group(1))
        self.assertEqual(
            self.page_output(tail).splitlines()[-4:],
            [
                f"{silent}|{silent}",
                "Board|No jobs yet. Tap a project on Board to begin.",
                f"Board|{silent}",
                "Board|No jobs yet. Tap a project on Board to begin.",
            ],
        )

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_buttons_are_pale_until_the_server_has_answered(self):
        preview = {"run_id": "r", "saved_board_opens": 4, "best_preview_opens": 0}
        route = {"id": 1, "action": "route", "project": "a", "status": "paused"}
        jobs = json.dumps({"jobs": [{**route, "finished": 1, "report": preview}]})
        pale = "return document.querySelectorAll('main .act').map((node) => node.disabled);"
        steps = (
            f"answers.jobs = says({jobs}); await loadJobs(); {pale}",
            f"answers['jobs+'] = lost; start('verify', {{}}, 'a'); {pale}",
            f"await settled(); {pale}",
            "return asked;",
        )
        before, waiting, after, asked = self.screen_output(*steps)
        self.assertEqual((before[4:], waiting), ([False], [True] * 5))
        self.assertEqual(after, [False] * 5)
        self.assertEqual(
            asked, ["jobs", 'jobs+ {"action":"verify","project":"a"}', "jobs"]
        )

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_the_job_list_is_built_anew_only_when_a_job_has_changed(self):
        job = {"id": 1, "action": "route", "project": "a", "status": "running"}
        first = {**job, "seconds": 59}
        step = {"event": "step", "step": "check"}
        show = (
            "answers.jobs = says({{ jobs: [{}] }}); await loadJobs();"
            "return [part('jobs').built, part('jobs').textContent];"
        )
        shown = self.screen_output(
            *(
                show.format(json.dumps(state))
                for state in (
                    first,
                    {**job, "seconds": 62},
                    {**job, "seconds": 65, "report": {"step": step}},
                )
            ),
            "answers.jobs = lost; await loadJobs(); return part('jobs').built;",
            show.format(json.dumps(first)),
        )
        builds = [count for count, _ in (*shown[:3], shown[4])]
        self.assertEqual(
            [count - builds[0] for count in (*builds, shown[3])], [0, 0, 1, 3, 2]
        )
        for (_, text), clock in zip((*shown[:3], shown[4]), ("0:59", "1:02", "1:05")):
            self.assertIn(clock, text)

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_only_the_time_of_a_running_job_is_kept_from_a_screen_reader(self):
        job = {"id": 1, "action": "route", "project": "a", "status": "running"}
        ended = {**job, "id": 2, "status": "paused", "finished": 1798628400}
        jobs = json.dumps({"jobs": [{**job, "seconds": 5}, ended]})
        silent, dated = self.screen_output(
            f"answers.jobs = says({jobs}); await loadJobs();"
            "return part('jobs').all().filter((node) => node.marks?.['aria-live'])"
            ".map((node) => [node.marks['aria-live'], node.textContent]);",
            "return part('jobs').textContent;",
        )
        self.assertEqual(silent, [["off", "0:05"]])
        self.assertRegex(dated, r"Dec (29|30|31), \d+:\d\d")

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_a_job_that_can_be_cancelled_has_a_button_for_it(self):
        job = {"id": "j", "action": "route", "project": "a", "status": "running"}
        for can_cancel, pressed in (
            (True, ['cancel+ {"job":"j"}', "jobs"]),
            (False, []),
        ):
            jobs = json.dumps({"jobs": [{**job, "can_cancel": can_cancel}]})
            with self.subTest(can_cancel=can_cancel):
                buttons, asked = self.screen_output(
                    f"answers.jobs = says({jobs}); await loadJobs(); asked.length = 0;"
                    "globalThis.stop = part('jobs').all().filter((node) => node.tag === 'button');"
                    "return stop.map((node) => node.textContent);",
                    "stop.forEach((node) => node.onclick()); await settled(); return asked;",
                )
                self.assertEqual(buttons, ["Cancel"] if can_cancel else [])
                self.assertEqual(asked, pressed)

    CHOSEN = """
part("projects").append(part("row"));
const seen = () => [part("board").hidden, part("board").src || "", part("board-state").textContent];
globalThis.seen = seen;
answers["board.svg"] = () => new Promise((done, fail) => { globalThis.drawn = done; globalThis.failed = fail; });
choose({ path: "a", name: "A" }, part("row"));
await settled();
"""

    PLACES = (
        "return [places.current, ...['board', 'jobs', 'problems']"
        ".map((name) => !part('place-' + name).hidden),"
        " tabs.map((tab) => tab.marks['aria-current']).join()];"
    )

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_a_place_takes_the_screen_and_back_returns_to_the_one_before(self):
        back = "onpopstate({ state: history.state = null }); " + self.PLACES
        jobs, again, board = self.screen_output(
            f"tabs[1].onclick(); {self.PLACES}",
            "globalThis.steps = 0; history.pushState = () => steps += 1;"
            "tabs[1].onclick(); return steps;",
            back,
        )
        self.assertEqual(jobs, ["jobs", False, True, False, "false,page,false"])
        self.assertEqual(again, 0)  # a tap on the place shown is no new step
        self.assertEqual(board, ["board", True, False, False, "page,false,false"])

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_back_closes_a_dialog_on_top_and_keeps_the_place(self):
        opened, shown = self.screen_output(
            "tabs[1].onclick(); places.over(part('viewer')); return history.state;",
            "onpopstate({ state: history.state = { place: 'jobs' } });"
            "return [part('viewer').open, places.current];",
        )
        # The dialog is a step of its own, so Back closes it also on the first place.
        self.assertEqual(opened, {"place": "jobs", "dialog": True})
        self.assertEqual(shown, [False, "jobs"])

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_a_message_is_a_step_too_that_goes_when_it_is_closed_by_its_button(self):
        opened, closed, stacked = self.screen_output(
            "globalThis.went = 0; history.back = () => went += 1;"
            "tell(new Error('No')); return [history.state.dialog, part('message').open];",
            "part('message').close(); return went;",
            # A message over the enlarged board adds no step, and closing it takes none.
            "history.state = null; places.over(part('viewer'));"
            "globalThis.steps = 0; history.pushState = () => steps += 1;"
            "globalThis.top = part('viewer'); tell(new Error('No'));"
            "globalThis.top = part('viewer'); part('message').close(); return [steps, went];",
        )
        self.assertEqual((opened, closed, stacked), ([True, True], 1, [0, 1]))

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_a_started_job_is_shown_and_a_refused_one_stays_with_the_board(self):
        refused, started = self.screen_output(
            "answers['jobs+'] = says({ error: 'busy' }, 409);"
            f"await start('verify', {{}}, 'a'); {self.PLACES}",
            "answers['jobs+'] = says({ id: 1 }, 202);"
            f"await start('verify', {{}}, 'a'); {self.PLACES}",
        )
        self.assertEqual((refused[0], started[0]), ("board", "jobs"))

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_the_newest_job_of_the_chosen_project_is_named_below_its_board(self):
        route = {"id": 2, "action": "route", "project": "a", "status": "running"}
        other = {**route, "id": 3, "project": "b"}
        check = {**route, "id": 1, "action": "verify", "status": "blocked"}
        jobs = json.dumps(
            {"jobs": [other, {**route, "seconds": 7}, {**check, "finished": 1}]}
        )
        line = "return [part('latest').hidden, part('latest').textContent];"
        nothing, named, tapped = self.screen_output(
            f"await loadJobs(); {line}",
            f"{self.CHOSEN} answers.jobs = says({jobs}); await loadJobs(); {line}",
            f"part('latest').onclick(); {self.PLACES}",
        )
        self.assertEqual(nothing, [True, ""])
        self.assertEqual(named, [False, "Preview routing · Running · 0:07"])
        self.assertEqual(tapped[0], "jobs")

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_the_board_place_says_when_the_computer_is_out_of_reach(self):
        route = {"id": 1, "action": "route", "project": "a", "status": "running"}
        jobs = json.dumps({"jobs": [{**route, "seconds": 7}]})
        line = "return [part('latest').hidden, part('latest').textContent];"
        offline, back = self.screen_output(
            f"{self.CHOSEN} answers.jobs = says({jobs}); await loadJobs();"
            f"answers.jobs = lost; await loadJobs(); {line}",
            f"answers.jobs = says({jobs}); await loadJobs(); {line}",
        )
        # Else the job's last state stands there as if it were still so.
        self.assertEqual(offline[0], False)
        self.assertTrue(offline[1].startswith("Cannot reach"), offline)
        self.assertEqual(back, [False, "Preview routing · Running · 0:07"])

    SVG = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 30 20"'
        ' width="300" height="200"></svg>'
    )

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_a_problem_marks_its_place_on_the_board(self):
        found = {
            "checked": 1798628400,
            "changed": False,
            "rows": [
                {
                    "check": "Board",
                    "severity": "error",
                    "message": "Short",
                    "on_board": True,
                    "count": 1,
                    "places": [{"name": "Via", "at": [12, 7]}],
                }
            ],
        }
        ring = 'return marks.picture.src.text().then((svg) => (svg.match(/cx="12" cy="7"/g) || []).length);'
        shown, place, rings, told, after = self.screen_output(
            f"{self.CHOSEN} drawn(await says(new Blob([{json.dumps(self.SVG)}]))());"
            f"await settled(); answers.problems = says({json.dumps(found)});"
            "tabs[2].onclick(); await settled();"
            "return part('problems').all().filter((node) => node.tag === 'button')"
            ".map((node) => node.textContent);",
            "part('problems').all().find((node) => node.tag === 'button').onclick();"
            "await settled(); return places.current;",
            ring,
            "return [part('marked').hidden, part('marked').querySelector().textContent];",
            f"marks.put(null); await settled(); {ring}",
        )
        self.assertEqual((shown, place), (["Show on board"], "board"))
        self.assertEqual((rings, after), (2, 0))  # a dark ring under a light one
        self.assertEqual(told, [False, "Marked: Error · Board · Short · Via"])

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_a_jump_to_a_problem_takes_the_focus_to_the_board_that_names_it(self):
        page = PAGE.read_text("utf-8")
        # Else the focus falls on the page's body, and nothing tells what is marked.
        self.assertRegex(page, '<img id="board"[^>]* aria-describedby="mark-words"')
        self.assertIn('<span id="mark-words"></span>', page)
        focused = self.screen_output(
            f"{self.CHOSEN} answers.problems = says({json.dumps(self.LISTED)});"
            "tabs[2].onclick(); await settled();"
            "part('problems').all().find((node) => node.tag === 'button').onclick();"
            "return [places.current, part('board').focused || false];"
        )
        self.assertEqual(focused, [["board", True]])

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_a_mark_from_a_check_of_other_files_says_so(self):
        older = json.dumps({**self.LISTED, "changed": True})
        told = self.screen_output(
            f"{self.CHOSEN} answers.problems = says({older});"
            "tabs[2].onclick(); await settled();"
            "part('problems').all().find((node) => node.tag === 'button').onclick();"
            "return part('marked').querySelector().textContent;"
        )
        # The place may have moved or be mended since.
        self.assertEqual(
            told,
            [
                "Marked: Error · Board · Short · A · "
                "the files have changed since this check"
            ],
        )

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_the_problems_place_tells_how_it_stands(self):
        listed = {
            "checked": 1798628400,
            "changed": True,
            "rows": [
                {
                    "check": "Schematic",
                    "severity": "warning",
                    "message": "Pin",
                    "on_board": False,
                    "count": 1,
                    "places": [{"name": "Pin 1", "at": [1, 1]}],
                },
                {
                    "check": "Open connection",
                    "severity": "error",
                    "message": "Missing",
                    "on_board": True,
                    "count": 9,
                    "places": [{"name": "A", "at": [1, 1]}, {"name": "", "at": [2, 2]}],
                },
            ],
        }
        state = (
            "return [part('problems-head').textContent, part('problems').textContent,"
            " part('check').hidden];"
        )
        unchosen, unchecked, found, none, failed = self.screen_output(
            f"tabs[2].onclick(); await settled(); {state}",
            f"tabs[0].onclick(); {self.CHOSEN} answers.problems = says({{ checked: null, rows: [] }});"
            f"tabs[2].onclick(); await settled(); {state}",
            f"answers.problems = says({json.dumps(listed)}); await problems.load('a'); {state}",
            "answers.problems = says({ checked: 1, changed: false, rows: [] });"
            f"await problems.load('a'); {state}",
            f"answers.problems = says({{ error: 'gone' }}, 404); await problems.load('a'); {state}",
        )
        self.assertEqual(unchosen, ["", "Choose a project on Board first.", True])
        self.assertEqual(
            unchecked, ["", "This project has not been checked yet.", False]
        )
        self.assertRegex(found[0], r"^Checked Dec .*the files have changed since")
        self.assertEqual(
            found[1],
            "WarningSchematicPinOn the schematic. Open it in KiCad."
            "ErrorOpen connectionMissing9 placesAPlace 2more places: 7",
        )
        self.assertEqual(none[1:], ["The last check found nothing.", True])
        self.assertEqual(failed, ["", "gone", True])

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_the_line_about_the_check_is_written_only_when_it_changes(self):
        told = self.screen_output(
            "let writes = 0, words = '';"
            "Object.defineProperty(part('problems-head'), 'textContent',"
            " { get: () => words, set: (now) => { writes += 1; words = now; } });"
            "for (const running of [true, true, false, false]) problems.title(running);"
            "return writes;"
        )
        self.assertEqual(told, [2])

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_a_finished_check_is_read_into_the_problems_place_that_is_shown(self):
        check = {"id": 1, "action": "verify", "project": "a", "status": "running"}
        done = {**check, "status": "blocked", "finished": 1}
        running = json.dumps({"jobs": [check]})
        finished = json.dumps({"jobs": [done]})
        before, told, after = self.screen_output(
            f"{self.CHOSEN} answers.jobs = says({running}); await loadJobs();"
            "tabs[2].onclick(); await settled(); asked.length = 0; await loadJobs();"
            "return [...asked];",
            "return part('problems-head').textContent;",
            f"asked.length = 0; answers.jobs = says({finished}); await loadJobs();"
            "await settled(); return asked;",
        )
        self.assertEqual(before, ["jobs"])
        self.assertEqual(told, "a new check is running")
        self.assertEqual(after, ["jobs", "problems"])

    LISTED = {
        "checked": 1798628400,
        "changed": False,
        "rows": [
            {
                "check": "Board",
                "severity": "error",
                "message": "Short",
                "on_board": True,
                "count": 2,
                "places": [{"name": "A", "at": [1, 1]}, {"name": "B", "at": [2, 2]}],
            }
        ],
    }

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_the_same_findings_stay_listed_so_opened_places_stay_open(self):
        built = "await problems.load('a'); return part('problems').built;"
        other = {**self.LISTED, "rows": []}
        answer = "answers.problems = says({}, {});"
        shown = self.screen_output(
            answer.format(json.dumps(self.LISTED), 200) + built,
            answer.format(json.dumps({**self.LISTED, "checked": 1}), 200) + built,
            answer.format(json.dumps(other), 200) + built,
            answer.format(json.dumps({"error": "gone"}), 404) + built,
            answer.format(json.dumps(other), 200) + built,
        )
        first = shown[0]
        self.assertEqual([n - first for n in shown], [0, 0, 1, 1, 2])

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_the_problems_are_read_again_once_the_computer_is_back(self):
        found = json.dumps(self.LISTED)
        offline, online = self.screen_output(
            f"{self.CHOSEN} answers.problems = answers.jobs = lost;"
            "tabs[2].onclick(); await settled(); await loadJobs(); await settled();"
            "return part('problems').textContent;",
            f"answers.problems = says({found}); delete answers.jobs;"
            "await loadJobs(); await settled(); return part('problems').textContent;",
        )
        self.assertTrue(offline.startswith("Cannot reach"), offline)
        self.assertTrue(online.startswith("ErrorBoardShort2 places"), online)

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_open_problems_are_read_again_for_changes_made_elsewhere(self):
        found = json.dumps(self.LISTED)
        again = "asked.length = 0; problems.read -= 13000; await loadJobs();"
        soon, later, away = self.screen_output(
            f"{self.CHOSEN} answers.problems = says({found});"
            "tabs[2].onclick(); await settled(); asked.length = 0; await loadJobs();"
            "await settled(); return [...asked];",
            f"{again} await settled(); return [...asked];",
            f"tabs[0].onclick(); await settled(); {again} await settled(); return asked;",
        )
        self.assertEqual(soon, ["jobs"])
        self.assertEqual(later, ["jobs", "problems"])
        self.assertEqual(away, ["jobs"])

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_no_check_is_offered_while_one_runs(self):
        check = {"id": 1, "action": "verify", "project": "a", "status": "running"}
        failed = {**check, "status": "failed", "finished": 1}
        unchecked = "answers.problems = says({ checked: null, rows: [] });"
        jobs = (
            "answers.jobs = says({{ jobs: [{}] }}); await loadJobs(); await settled();"
        )
        running, ended = self.screen_output(
            f"{self.CHOSEN} {unchecked} {jobs.format(json.dumps(check))}"
            "tabs[2].onclick(); await settled(); return part('check').hidden;",
            f"{jobs.format(json.dumps(failed))} return part('check').hidden;",
        )
        self.assertEqual((running, ended), (True, False))

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_a_ring_shows_a_place_also_off_the_board(self):
        tail = f"""
const svg = {json.dumps(self.SVG)};
console.log(/viewBox="[^"]*" width="[^"]*" height="[^"]*"/.exec(BoardMark.ringed(svg, [15, 10]))[0]);
console.log(/viewBox="[^"]*" width="[^"]*" height="[^"]*"/.exec(BoardMark.ringed(svg, [40, 10]))[0]);
"""
        self.assertEqual(
            self.page_output(tail).splitlines(),
            [
                'viewBox="0 0 30 20" width="300" height="200"',
                'viewBox="0 0 42 20" width="420" height="200"',
            ],
        )

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_the_line_below_a_board_tells_whether_it_is_drawn(self):
        loading, drawn, place = self.screen_output(
            f"{self.CHOSEN} return seen();",
            "drawn(await says('picture')()); await settled(); return seen();",
            "return [part('scrolled').to, part('chooser').open];",
        )
        self.assertEqual(loading, [True, "", "Loading…"])
        self.assertEqual(drawn, [False, "picture", "Tap the board to enlarge it."])
        # The list folds away, and the page shows the chosen board at its top.
        self.assertEqual(place, [0, False])

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_a_board_is_asked_for_again_only_after_a_lost_connection(self):
        for ending, told, again in (
            (
                "failed(new TypeError('Failed to fetch'))",
                "Cannot reach",
                ["Loading…", 1],
            ),
            ("drawn(await says({ error: 'No board' }, 400)())", "No board", None),
        ):
            with self.subTest(ending=ending):
                shown, later = self.screen_output(
                    f"{self.CHOSEN} {ending}; await settled(); asked.length = 0; return seen();",
                    "await refresh(); await settled();"
                    "return [part('board-state').textContent,"
                    " asked.filter((name) => name === 'board.svg').length];",
                )
                self.assertTrue(shown[0])
                self.assertTrue(shown[2].startswith(told), shown)
                self.assertEqual(later, again or [told, 0])

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_a_message_that_nothing_answered_goes_when_the_job_turns_up(self):
        old = {"id": 1, "action": "verify", "project": "a", "status": "blocked"}
        new = {**old, "id": 2, "action": "route", "status": "running"}
        other = {**new, "id": 3, "project": "b"}
        told = "await settled(); return part('message').open || false;"
        steps = [
            f"answers.jobs = says({{ jobs: {json.dumps(jobs)} }}); await loadJobs(); {told}"
            for jobs in ([old], [other, old], [new, other, old])
        ]
        steps.insert(1, f"answers['jobs+'] = lost; start('route', {{}}, 'a'); {told}")
        self.assertEqual(self.screen_output(*steps), [False, True, True, False])
        refused = "answers['jobs+'] = says({ error: 'busy' }, 409);"
        steps[1] = f"{refused} start('route', {{}}, 'a'); {told}"
        self.assertEqual(self.screen_output(*steps), [False, True, True, True])

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_a_preview_that_is_being_drawn_says_so(self):
        report = {"run_id": "r", "saved_board_opens": 4, "best_preview_opens": 0}
        route = {"id": 1, "action": "route", "project": "a", "status": "paused"}
        jobs = json.dumps({"jobs": [{**route, "finished": 1, "report": report}]})
        button = "return part('jobs').all().find((node) => node.tag === 'button').textContent;"
        self.assertEqual(
            self.screen_output(
                f"answers.jobs = says({jobs}); await loadJobs(); {button}",
                "answers['board.svg'] = () => new Promise((done) => { globalThis.drawn = done; });"
                f"review('a', 'A', 'r'); await settled(); {button}",
                f"drawn(await says('picture')()); await settled(); {button}",
            ),
            ["See the preview", "Loading…", "Apply this preview"],
        )

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_red_and_green_are_kept_for_what_failed_and_what_is_done(self):
        colors = {
            "ok": ("native_passed", "preview_zero_opens", "saved_work_in_progress"),
            "bad": ("blocked", "failed", "interrupted"),
            "": ("running", "paused", "stalled", "cancelled", "draft"),
        }
        for color, states in colors.items():
            jobs = [{"id": n, "action": "x", "status": s} for n, s in enumerate(states)]
            shown = self.screen_output(
                f"answers.jobs = says({{ jobs: {json.dumps(jobs)} }}); await loadJobs();"
                "return part('jobs').all().map((node) => node.className || '')"
                ".filter((name) => name.startsWith('pill'));"
            )[0]
            self.assertEqual(shown, [f"pill {color}"] * len(states))

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_both_dialogs_have_a_name_for_a_screen_reader(self):
        page = PAGE.read_text("utf-8")
        self.assertIn(
            '<dialog id="message" aria-labelledby="reason"><p id="reason">', page
        )
        tail = """
viewer.dialog = { setAttribute: (name, value) => console.log(name, value), showModal() {} };
viewer.show = () => {};
viewer.open({ naturalWidth: 1, naturalHeight: 1, src: "", alt: "Board preview of A" });
"""
        self.assertEqual(self.page_output(tail), "aria-label Board preview of A")

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_page_itself_tells_why_an_action_was_refused(self):
        tail = """
const line = box();
const dialog = { querySelector: () => line, showModal() { this.open = true; } };
document.getElementById = (id) => id === "message" ? dialog : box();
start("route", {}, "a").then(() => console.log(dialog.open, line.textContent));
"""
        self.assertEqual(self.page_output(tail, "409").splitlines()[-1], "true refused")

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_page_offers_to_apply_only_a_preview_that_improves_the_board(self):
        jobs = [
            {
                "action": "route",
                "project": "a.kicad_pro",
                "status": "preview_zero_opens",
                "finished": 1,
                "report": {
                    "run_id": "r",
                    "saved_board_opens": before,
                    "best_preview_opens": after,
                },
            }
            for before, after in ((4, 0), (4, 2), (0, 0), (4, 4))
        ]
        self.assertEqual(self.apply_buttons(jobs), 2)

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_page_offers_a_saved_preview_no_more(self):
        report = {"run_id": "r", "saved_board_opens": 4, "best_preview_opens": 0}
        route = {"action": "route", "status": "preview_zero_opens", "finished": 1}
        saved = {"action": "apply", "status": "saved_work_in_progress", "finished": 2}
        for jobs, buttons in (
            ([("a", saved), ("a", route)], 0),
            ([("b", saved), ("a", route)], 1),
            ([("a", route), ("a", saved)], 1),
        ):
            jobs = [{**job, "project": name, "report": report} for name, job in jobs]
            with self.subTest(jobs=jobs):
                self.assertEqual(self.apply_buttons(jobs), buttons)
        jobs[1]["report"] = {}
        jobs[0]["report"] = {**report, "best_preview_opens": 2}
        for listed, told in (
            (jobs, "2 of 4 open connections remain; you can apply this preview"),
            (jobs[::-1], "preview 2 open"),
        ):
            texts = [text or "" for _, text in self.job_list(listed)]
            self.assertTrue(any(text.startswith(told) for text in texts), texts)

    UNDO = (
        "return [part('undo').hidden, part('undo').disabled,"
        " part('jobs').all().filter((node) => node.textContent === 'Undo apply'"
        " && node.tag === 'button').map((node) => node.disabled)];"
    )

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_undo_apply_stands_by_the_board_and_its_apply_while_it_can_be_done(self):
        applied = {"id": 1, "action": "apply", "project": "a", "finished": 1}
        applied["status"] = "saved_work_in_progress"
        applied["report"] = {"preimage": "/p/1-A.kicad_pcb"}
        running = {"id": 2, "action": "verify", "project": "a", "status": "running"}
        answer = "answers.jobs = says({{ jobs: {}, undo: {} }}); await loadJobs(); "
        offered = {"a": "1-A.kicad_pcb"}
        shown = self.screen_output(
            *(
                self.CHOSEN * (n == 0)
                + answer.format(json.dumps(jobs), json.dumps(undo))
                + self.UNDO
                for n, (jobs, undo) in enumerate(
                    (
                        ([applied], offered),
                        ([running, applied], offered),
                        ([applied], {"a": "0-A.kicad_pcb"}),
                        ([applied], {}),
                    )
                )
            )
        )
        self.assertEqual(
            shown,
            [
                [False, False, [False]],
                [False, True, [True]],
                [False, False, []],  # an older copy, so not of this job
                [True, False, []],
            ],
        )

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_undo_apply_sends_the_copy_and_shows_the_jobs(self):
        applied = {"id": 1, "action": "apply", "project": "a", "finished": 1}
        applied["status"] = "saved_work_in_progress"
        applied["report"] = {"preimage": "/p/1-A.kicad_pcb"}
        jobs = json.dumps({"jobs": [applied], "undo": {"a": "1-A.kicad_pcb"}})
        sent = 'jobs+ {"action":"undo","project":"a","copy":"1-A.kicad_pcb"}'
        for tap in (
            "actions.at(-1).onclick();",
            "part('jobs').all().find((node) => node.textContent === 'Undo apply').onclick();",
        ):
            with self.subTest(tap=tap):
                asked, place = self.screen_output(
                    f"{self.CHOSEN} answers.jobs = says({jobs}); await loadJobs();"
                    "answers['jobs+'] = says({ id: 2 }, 202); asked.length = 0;"
                    f"{tap} await settled(); return asked;",
                    "return places.current;",
                )
                self.assertEqual((asked[0], place), (sent, "jobs"))

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_undo_apply_goes_with_the_project_that_it_was_offered_for(self):
        offered = json.dumps({"jobs": [], "undo": {"a": "1-A.kicad_pcb"}})
        of_a, of_b = self.screen_output(
            f"{self.CHOSEN} answers.jobs = says({offered}); await loadJobs();"
            "return part('undo').hidden;",
            # The server has yet to answer for the project chosen now.
            "answers.jobs = () => new Promise(() => {});"
            "choose({ path: 'b', name: 'B' }, part('row')); return part('undo').hidden;",
        )
        self.assertEqual((of_a, of_b), (False, True))

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_an_undone_apply_says_so_and_offers_the_preview_again(self):
        report = {"run_id": "r", "saved_board_opens": 4, "best_preview_opens": 0}
        route = {"action": "route", "status": "preview_zero_opens", "finished": 1}
        apply = {"action": "apply", "status": "saved_work_in_progress", "finished": 2}
        apply["report"] = {"preimage": "/p/1-A.kicad_pcb"}
        undone = {"action": "undo", "status": "undone", "finished": 3}
        undone["report"] = {
            "restored": "/p/1-A.kicad_pcb",
            "preimage": "/p/2-A.kicad_pcb",
        }
        jobs = [
            {**job, "project": "a", "report": job.get("report", report)}
            for job in (undone, apply, route)
        ]
        self.assertEqual(self.apply_buttons(jobs), 1)
        self.assertIn(
            "the board from before the Apply is saved again · "
            "the replaced board is kept as 2-A.kicad_pcb",
            [text for _, text in self.job_list(jobs)],
        )

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_a_preview_cannot_be_applied_while_a_job_of_its_project_runs(self):
        report = {"run_id": "r", "saved_board_opens": 4, "best_preview_opens": 0}
        route = {"action": "route", "status": "preview_zero_opens", "finished": 1}
        for running, disabled in (("a", True), ("b", False)):
            jobs = [
                {"action": "apply", "status": "running", "project": running},
                {**route, "project": "a", "report": report},
            ]
            tail = f"""
globalThis.fetch = async () => ({{ ok: true, status: 200, json: async () => ({{ jobs: {json.dumps(jobs)} }}) }});
preview = {{ runId: "r", picture: box() }};
const made = [];
document.createElement = () => {{ made.push(box()); return made.at(-1); }};
loadJobs().then(() => console.log(made.find((node) => node.textContent === "Apply this preview").disabled));
"""
            with self.subTest(running=running):
                self.assertEqual(
                    self.page_output(tail).splitlines()[-1], str(disabled).lower()
                )

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_page_drops_the_picture_of_a_board_that_is_no_longer_chosen(self):
        tail = """
const answers = {};
globalThis.fetch = (url) => new Promise((done) => {
  const project = new URL(url, "http://phone").searchParams.get("project");
  answers[project] = () => done({ ok: true, blob: async () => project });
});
URL.createObjectURL = (blob) => blob;
URL.revokeObjectURL = () => {};
const picture = {};
const drawn = [draw(picture, { project: "slow" }), draw(picture, { project: "quick" })];
answers.quick();
answers.slow();
Promise.all(drawn).then(() => console.log(picture.src));
"""
        self.assertEqual(self.page_output(tail).splitlines()[-1], "quick")

    def told(self, job: dict) -> str:
        """The page's words on a job."""
        return self.page_output(f"console.log(summary({json.dumps(job)}));")

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_page_names_the_copy_of_the_board_before_an_apply(self):
        for path in ("/home/a/preimages/1-A.kicad_pcb", "C:\\a\\1-A.kicad_pcb"):
            self.assertEqual(
                self.told({"action": "apply", "report": {"preimage": path}}),
                "the board before is kept as 1-A.kicad_pcb",
            )

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_page_says_that_the_record_of_a_saved_run_is_old(self):
        report = {"preimage": "/a/1-A.kicad_pcb", "record_error": "Start a new one."}
        self.assertEqual(
            self.told({"action": "apply", "report": report}),
            "Start a new one. · the board before is kept as 1-A.kicad_pcb",
        )
        report["record_error"] = None
        self.assertEqual(
            self.told({"action": "apply", "report": report}),
            "the board before is kept as 1-A.kicad_pcb",
        )

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_page_counts_what_a_check_found(self):
        native = {"open_connections": 0, "passed": False}
        report = {"native": native, "found": "0 errors · 2 warnings", "blockers": ["x"]}
        self.assertEqual(
            self.told({"action": "verify", "report": report}),
            "0 open, checks do not pass · 0 errors · 2 warnings",
        )
        report = {"native": {**native, "passed": True}, "found": ""}
        self.assertEqual(self.told({"report": report}), "0 open, checks pass")

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_page_tells_what_a_draft_still_lacks(self):
        report = {"blockers": ["a", "b", "c", "d"], "package": "/results/draft"}
        self.assertEqual(
            self.told({"action": "export", "report": report}),
            "a · b · c · more reasons: 1 · /results/draft",
        )

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_page_says_once_why_nets_stay_open(self):
        report = {"best_preview_opens": 2, "blocked_nets": {"A": "why", "B": "why"}}
        tail = f"console.log(summary({{ report: {json.dumps(report)} }}));"
        self.assertEqual(self.page_output(tail).split(" · ")[1:], ["why"])

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_two_fingers_zoom_the_board_around_the_place_between_them(self):
        tail = """
const at = (clientX, clientY) => ({ clientX, clientY });
const before = BoardViewer.grip([at(100, 100), at(200, 100)]);
const after = BoardViewer.grip([at(90, 120), at(290, 120)]);
const place = BoardViewer.zoomed({ x: 0, y: 0, scale: 1 }, before, after, after.spread / before.spread);
console.log(JSON.stringify(place));
console.log(BoardViewer.zoomed(place, before, before, 1000).scale, BoardViewer.zoomed(place, before, before, 0.01).scale);
"""
        place, limits = self.page_output(tail).splitlines()
        # The board's point 150, 100 is now below the fingers' middle at 190, 120.
        self.assertEqual(json.loads(place), {"x": -110, "y": -80, "scale": 2})
        self.assertEqual(limits, "40 1")

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_the_key_that_enlarges_a_board_does_not_also_close_it(self):
        tail = """
const picture = box(), done = [];
viewer.open = () => done.push("open");
viewer.attach(picture);
const press = (target, key, repeat) => target.onkeydown({ key, repeat, preventDefault: () => done.push("kept") });
for (const key of ["Enter", " ", "Tab"]) press(picture, key, false);
press(picture, "Enter", true);
done.push("held");
press(viewer.dialog, "Enter", true);
press(viewer.dialog, "Enter", false);
console.log(done.join(" "));
"""
        self.assertEqual(self.page_output(tail), "kept open kept open held kept")

    VIEW = """
viewer.dialog.clientWidth = 400;
viewer.dialog.clientHeight = 800;
viewer.picture = { style: {} };
viewer.board = { width: 200, height: 100 };
const place = () => console.log(viewer.place.x, viewer.place.y);
"""

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_an_enlarged_board_cannot_leave_the_screen(self):
        tail = """
viewer.show({ x: 900, y: 900, scale: 2 });
place();
viewer.show({ x: 9000, y: 9000, scale: 8 });
place();
viewer.show({ x: -9000, y: -9000, scale: 8 });
place();
viewer.dialog.open = true;
[viewer.dialog.clientWidth, viewer.dialog.clientHeight] = [800, 400];
onresize();
place();
"""
        self.assertEqual(
            self.page_output(self.VIEW + tail).splitlines(),
            # At twice the size it is 400 pixels high, less than the screen.
            ["0 -400", "0 -2400", "-2800 -3200", "-2800 -2800"],
        )

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_an_enlarged_board_follows_the_mouse_only_while_a_button_is_down(self):
        tail = """
const at = (clientX, buttons) => ({ pointerId: 1, clientX, clientY: 0, buttons });
viewer.show({ x: -400, y: -2800, scale: 8 });
viewer.dialog.onpointerdown(at(100, 1));
viewer.dialog.onpointermove(at(150, 1));
place();
viewer.dialog.onpointermove(at(300, 0));
place();
"""
        self.assertEqual(
            self.page_output(self.VIEW + tail).splitlines(), ["-350 -2800"] * 2
        )

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_page_tells_the_step_of_a_running_preview(self):
        step = {"event": "step", "step": "draw", "message": "", "done": 3, "total": 8}
        report = {"best_preview_opens": 2, "step": step}
        tail = f"console.log(summary({{ report: {json.dumps(report)} }}));"
        self.assertEqual(
            self.page_output(tail), "preview 2 open · Drawing tracks: net 3 of 8"
        )

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_page_tells_what_a_finished_preview_reached(self):
        for opens, told in (
            (0, "all open connections are routed"),
            (2, "2 of 9 open connections remain; you can apply"),
            (9, "no connection was closed; the saved board is unchanged"),
        ):
            with self.subTest(opens=opens):
                report = {"best_preview_opens": opens, "saved_board_opens": 9}
                tail = f"console.log(summary({{ report: {json.dumps(report)} }}));"
                self.assertTrue(self.page_output(tail).startswith(told))

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_page_counts_the_pairs_that_a_preview_draws(self):
        pairs = [[f"D{n}+", f"D{n}-"] for n in range(5)]
        legs = [[], [{}], [], [], [{}, {}]]
        coupled = [{"nets": n, "legs": found} for n, found in zip(pairs, legs)]
        report = {"pairs_as_tracks": pairs, "coupled_pairs": coupled}
        tail = f"console.log(summary({{ report: {json.dumps(report)} }}));"
        self.assertEqual(
            self.page_output(tail),
            "pairs drawn side by side (2): D1+ / D1-, D4+ / D4- · "
            "pairs drawn as ordinary tracks (5): D0+ / D0-, D1+ / D1-, D2+ / D2-, …",
        )

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_page_gives_three_reasons_and_counts_the_others(self):
        report = {"blocked_nets": {net: f"why {net}" for net in "ABCDE"}}
        tail = f"console.log(summary({{ report: {json.dumps(report)} }}));"
        self.assertEqual(
            self.page_output(tail), "why A · why B · why C · more reasons: 2"
        )

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_page_gives_the_reasons_of_other_nets_before_those_of_pairs(self):
        pairs = {f"D{n}": f"differential pair {n}: no way" for n in range(4)}
        report = {"blocked_nets": {**pairs, "A": "update the board"}}
        tail = f"console.log(summary({{ report: {json.dumps(report)} }}));"
        self.assertEqual(
            self.page_output(tail).split(" · ")[:2],
            ["update the board", "differential pair 0: no way"],
        )

    @unittest.skipUnless(
        importlib.util.find_spec("cryptography"), "needs autopcb[phone]"
    )
    def test_server_answers_over_tls_with_the_pinned_certificate(self):
        certificate = ServeCertificate(Path(self.folder.name) / "serve")
        certificate()
        server = Server(self.app, "127.0.0.1", 0, certificate)
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        self.addCleanup(server.http.shutdown)
        self.assertRegex(
            server.url,
            rf"^https://127\.0\.0\.1:\d+/#token=secret&pin={certificate.pin()}$",
        )
        base = server.url.split("/#")[0]
        with self.assertRaises(urllib.error.URLError):
            urllib.request.urlopen(base + "/api/info")
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        request = urllib.request.Request(base + "/api/jobs", headers=self.auth)
        with urllib.request.urlopen(request, context=context) as response:
            self.assertEqual(json.loads(response.read()), {"jobs": [], "undo": {}})
        with mock.patch("sys.stderr", new_callable=io.StringIO) as log:
            with socket.create_connection(server.http.server_address[:2]) as plain:
                plain.sendall(b"GET / HTTP/1.1\r\n\r\n")
                with contextlib.suppress(ConnectionError):
                    plain.recv(1)
            for _ in range(1000):
                if log.getvalue():
                    break
                time.sleep(0.02)
        self.assertRegex(
            log.getvalue(), rf"^{self.TIME} Dropped a connection from 127\.0\.0\.1: "
        )
        self.assertNotIn("Traceback", log.getvalue())
        presented = ssl.get_server_certificate(server.http.server_address[:2])
        der = ssl.PEM_cert_to_DER_cert(presented)
        self.assertEqual(hashlib.sha256(der).hexdigest(), certificate.pin())

    def test_a_browser_that_refuses_the_certificate_again_and_again_is_logged_once(
        self,
    ):
        server = Server(self.app, "127.0.0.1", 0)
        self.addCleanup(server.http.server_close)
        with (
            mock.patch("sys.stderr", new_callable=io.StringIO) as log,
            mock.patch("time.strftime", side_effect=("first", "second")),
        ):
            for phone in ("192.168.1.7", "192.168.1.7", "192.168.1.8"):
                try:
                    raise ssl.SSLError(1, "certificate unknown")
                except ssl.SSLError:
                    server.http.handle_error(None, (phone, 50000))
        self.assertEqual(
            [line.split(":")[0] for line in log.getvalue().splitlines()],
            [
                f"{at} Dropped a connection from 192.168.1.{phone}"
                for at, phone in (("first", 7), ("second", 8))
            ],
        )


if __name__ == "__main__":
    unittest.main()
