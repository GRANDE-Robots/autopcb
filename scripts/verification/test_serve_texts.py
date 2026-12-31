"""test_serve_texts.py: tests of the phone page's texts and language choice.

Every language holds every text with the same placeholders, each sentence that the page
translates is one that the program writes, and a browser that prefers Spanish, Hindi or
Simplified Chinese is shown the page in that language.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import ast
import errno
import json
import re
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from autopcb.findings import VerificationFindings
from autopcb.layout import Layout
from autopcb.serve import (
    PAGE,
    SENTENCES,
    Job,
    JobRunner,
    ServeApp,
    Server,
    TokenLockout,
)
from autopcb.workspace import Workspace
from pcb.net_routing.apply_history import write_failure
from pcb.net_routing.controller import CheckpointDecoder, conflict_policy
from pcb.net_routing.steps import StepNews
from utils.build_pdf import RenderTools


class PageTexts:
    """The texts the phone page carries, read from its source."""

    def __init__(self) -> None:
        """Read the page and the JSON block that holds its texts."""
        self.source = PAGE.read_text(encoding="utf-8")
        block = re.search(
            r'<script id="texts" type="application/json">(.*?)</script>',
            self.source,
            re.DOTALL,
        )
        self.by_language: dict[str, dict[str, str]] = json.loads(block.group(1))
        catalogue = json.loads(SENTENCES.read_text(encoding="utf-8"))
        # The program's sentences, each by the English that it writes.
        self.sentences = {row["en"]: row for row in catalogue["sentences"]}
        self.count = len(catalogue["sentences"])

    @staticmethod
    def placeholders(text: str) -> list[str]:
        """The sorted ``{name}`` placeholders of one text."""
        return sorted(re.findall(r"\{(\w+)\}", text))


class WrittenSentences:
    """The texts that the product writes, to check the sentences that the page knows."""

    FOLDERS = ("autopcb", "core", "pcb")

    @classmethod
    def template(cls, node: ast.AST) -> str | None:
        """A text of the sources with {} where a value goes; None for other code."""
        if isinstance(node, ast.Constant):
            return node.value if isinstance(node.value, str) else None
        if isinstance(node, ast.JoinedStr):
            return "".join(cls.template(part) or "{}" for part in node.values)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            sides = cls.template(node.left), cls.template(node.right)
            if sides != (None, None):
                return "".join("{}" if side is None else side for side in sides)
        return None

    def sources(self) -> set[str]:
        """Every text and f-string of the product's Python sources, as templates."""
        scripts = Path(__file__).resolve().parents[1]
        return {
            text
            for folder in self.FOLDERS
            for path in (scripts / folder).rglob("*.py")
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
            if (text := self.template(node)) is not None
        }

    @staticmethod
    def counts() -> list[str]:
        """Every phrase that counts what a check found, for one finding and two."""
        found = []
        for number, severity, opens in (
            (number, severity, opens)
            for number in (1, 2)
            for severity in ("error", "warning", "blocked", "review")
            for opens in (0, 1)
        ):
            item = {"check": "violations", "description": "x", "positions_mm": []}
            native = {
                "passed": False,
                "open_connections": opens,
                "findings": [{**item, "severity": severity}] * number,
            }
            found += VerificationFindings({"native": native}).counts()
        return found

    @staticmethod
    def composed() -> list[str]:
        """Messages that the program puts together from parts."""
        kept = "AutoPCB cannot keep a copy of the board in"
        # A signal ends a process on Linux and macOS only, and Windows names no 9.
        names = {9: "SIGKILL", 15: "SIGTERM"}
        with mock.patch("signal.Signals", lambda n: SimpleNamespace(name=names[n])):
            ended = [Layout._failure("", code) for code in (-9, -15, 3)]
        pad = [{"reference": "J1", "pad": "2"}]
        trace = {"net": "/D+", "signal_layer": "F.Cu", "reference_layer": "B.Cu"}
        gap = {"type": "sampled_reference_gap", "position_mm": {"x": 1, "y": 1}}
        findings = [
            {**trace, **gap, "gap_spans": [{**gap, "endpoint_pads": pads}]}
            for pads in (pad, [])
        ]
        findings += [
            {**trace, "type": kind, "positions_mm": [], **spans}
            for kind, spans in (
                ("sampled_reference_gap", {"gap_spans": []}),
                ("sampled_reference_gap", {}),
                ("via_transition", {}),
                ("unsupported_trace", {}),
            )
        ]
        report = {
            "native": {"passed": True, "open_connections": 0, "findings": []},
            "reference_screen": {"findings": findings},
        }
        pair = {"nets": ["/A+", "/A-"], "unreached": {"R1": "why"}, "legs": []}
        reasons = conflict_policy({}, {}, [{**pair, "reason": None}])["open_pairs"]
        return [
            *(row.message for row in VerificationFindings(report).rows()),
            # The state of a pair, which follows its names.
            *(reason.split(": ", 1)[1] for reason in reasons.values()),
            *ended,
            *(
                CheckpointDecoder.changed_files(dict.fromkeys(names, ""), {})
                for names in ("a", "ab", "abcde")
            ),
            f"The routing settings have {CheckpointDecoder.CHANGED}",
            *(
                write_failure(number, what, changed, place)
                for number, what, changed, place in (
                    (errno.ENOSPC, "AutoPCB could not save", False, "folder"),
                    (errno.EACCES, "AutoPCB cannot save in /p", False, "folder"),
                    (errno.EACCES, "AutoPCB cannot save /p/b.kicad_pcb", False, "file"),
                    (errno.ENOSPC, "AutoPCB could not finish", True, "folder"),
                    (errno.EACCES, "AutoPCB could not finish", True, "folder"),
                    (errno.EACCES, "AutoPCB could not finish", True, "file"),
                    (errno.ENOSPC, f"{kept} /p", False, "folder"),
                    (errno.EACCES, f"{kept} /p", False, "folder"),
                )
            ),
            f"{kept} /p: why. The board was not changed.",
        ]


class ServeTextTests(unittest.TestCase):
    """Tests that the page's texts are complete in every language."""

    def setUp(self):
        """Read the page texts."""
        self.texts = PageTexts()
        self.english = self.texts.by_language["en"]

    def test_page_offers_english_spanish_hindi_and_simplified_chinese(self):
        self.assertEqual(list(self.texts.by_language), ["en", "es", "hi", "zh-Hans"])

    def test_every_language_has_every_text_with_the_same_placeholders(self):
        for language, texts in self.texts.by_language.items():
            self.assertEqual(list(texts), list(self.english), language)
            for key, text in texts.items():
                self.assertTrue(text.strip(), (language, key))
                self.assertEqual(
                    PageTexts.placeholders(text),
                    PageTexts.placeholders(self.english[key]),
                    (language, key),
                )

    def test_the_page_tells_a_step_like_the_router_does(self):
        for step, text in StepNews.TEXTS.items():
            self.assertEqual(self.english[f"step_{step}"], text)

    def test_every_text_the_page_asks_for_exists_and_none_is_unused(self):
        asked = set(re.findall(r'\b(?:local|this)\.text\("(\w+)"', self.texts.source))
        asked |= set(re.findall(r'data-text="(\w+)"', self.texts.source))
        either = r'local\.text\([^"]*\? "(\w+)" : "(\w+)"'
        for pair in re.findall(either, self.texts.source):
            asked |= set(pair)
        asked |= set(JobRunner.ACTIONS)
        asked.remove("step_")
        asked |= {f"step_{step}" for step in StepNews.TEXTS}
        prefixes = "status_", "severity_"
        coded = {key for key in self.english if key.startswith(prefixes)}
        self.assertEqual(asked | coded, set(self.english))
        self.assertIn('textOr("status_" + job.status, job.status)', self.texts.source)
        self.assertIn('textOr("severity_" + row.severity', self.texts.source)

    def test_every_sentence_is_in_every_language_with_the_same_placeholders(self):
        self.assertEqual(len(self.texts.sentences), self.texts.count)
        for english, row in self.texts.sentences.items():
            self.assertEqual(list(row), list(self.texts.by_language), english)
            names = PageTexts.placeholders(english)
            self.assertEqual(len(names), len(set(names)), english)
            for language, text in row.items():
                self.assertTrue(text.strip(), (language, english))
                self.assertEqual(PageTexts.placeholders(text), names, (language, text))
                # They stand in a script block of the page.
                self.assertNotIn("<", text)

    def test_every_sentence_that_the_page_translates_is_one_the_program_writes(self):
        written = WrittenSentences()
        sources = written.sources()
        produced = written.counts() + written.composed()
        for english in self.texts.sentences:
            if re.sub(r"\{\w+\}", "{}", english) in sources:
                continue
            parts = re.split(r"\{(\w+)\}", english)
            pattern = "".join(
                re.escape(part)
                if at % 2 == 0
                else (r"\d+" if part == "count" else ".*?")
                for at, part in enumerate(parts)
            )
            self.assertTrue(
                any(re.fullmatch(pattern, message) for message in produced), english
            )


class ServedBoardCase(unittest.TestCase):
    """A workspace with one board, a blocked check and a finished routing preview."""

    @classmethod
    def setUpClass(cls):
        """Create the workspace and an app that serves it with the token ``secret``."""
        cls.folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.folder.cleanup)
        root = Path(cls.folder.name)
        board = root / "results" / "projects" / "Board"
        board.mkdir(parents=True)
        for suffix in (".kicad_pro", ".kicad_pcb", ".kicad_sch"):
            (board / f"Board{suffix}").write_text("", encoding="utf-8")
        cls.entry = str((board / "Board.kicad_pro").resolve())
        workspace = Workspace(root)
        cls.runner = JobRunner(workspace)
        checks = {"native": {"open_connections": 3, "passed": False}}
        error = {"error": "Routing needs a saved schematic and PCB"}
        for job in (
            Job("verify", cls.entry, status="blocked", finished=1.0, report=checks),
            Job("route", cls.entry, status="preview_zero_opens", finished=2.0),
            Job("route", cls.entry, status="blocked", finished=3.0, report=error),
        ):
            cls.runner.jobs[job.id] = job
        cls.app = ServeApp(workspace, "secret", cls.runner)
        cls.texts, cls.sentences = PageTexts().by_language, PageTexts().sentences

    def setUp(self):
        """Forget wrong tokens counted by an earlier test."""
        self.app.lockout = TokenLockout()


class ServeErrorTextTests(ServedBoardCase):
    """Tests that the page translates the errors that the server sends."""

    def error(self, method: str, url: str, token: str, body: bytes = b"") -> str:
        """The ``error`` sentence the server answers one request with."""
        headers = {"Authorization": f"Bearer {token}"}
        with mock.patch("sys.stderr"):
            return json.loads(self.app.handle(method, url, headers, body, "a")[2])[
                "error"
            ]

    def test_the_served_page_holds_the_sentences(self):
        page = self.app.handle("GET", "/", {}, b"")[2].decode("utf-8")
        block = re.search('<script id="sentences"[^>]*>(.*?)</script>', page, re.S)
        sent = [row["en"] for row in json.loads(block[1])["sentences"]]
        self.assertEqual(sent, list(self.sentences))

    def test_translated_errors_are_the_sentences_the_server_sends(self):
        running = Job("verify", self.entry)
        self.runner.jobs[running.id] = running
        self.addCleanup(self.runner.jobs.pop, running.id)
        start = json.dumps({"action": "route", "project": self.entry}).encode()
        stop = json.dumps({"job": "unknown"}).encode()
        sent = [
            self.error("GET", "/api/board.svg?project=elsewhere.kicad_pro", "secret"),
            self.error("POST", "/api/jobs", "secret", start),
            self.error("POST", "/api/cancel", "secret", stop),
            self.error("GET", "/api/projects", "wrong"),
        ]
        for _ in range(TokenLockout.ATTEMPTS):
            again = self.error("GET", "/api/projects", "wrong")
        self.assertEqual(again, sent[-1])
        for sentence in sent:
            self.assertIn(sentence, self.sentences)


@unittest.skipUnless(
    any(map(shutil.which, RenderTools.CHROMIUM_NAMES)),
    "needs a Chromium browser",
)
class ServeLanguageTests(ServedBoardCase):
    """Tests that a browser is shown the page in the language it prefers."""

    @classmethod
    def setUpClass(cls):
        """Serve the workspace over HTTP on this computer."""
        super().setUpClass()
        cls.server = Server(cls.app, "127.0.0.1", 0)
        threading.Thread(target=cls.server.run, daemon=True).start()
        cls.addClassCleanup(cls.server.http.shutdown)

    def page(
        self, accept: str, token: str = "secret", hint: str = "", size: str = ""
    ) -> str:
        """The page's document after its script ran in a browser.

        Inputs:
            accept: The browser's preferred languages, most preferred first.
            token: Access token placed in the link.
            hint: Language an app adds to the link as ``lang``; empty for none.
            size: Width and height of the window; the browser's own when empty.
        Outputs:
            The serialized document without the block that holds the texts of every
            language, read 5 s of page time after loading.
        """
        with tempfile.TemporaryDirectory() as profile:
            done = RenderTools.run(
                [
                    RenderTools.chrome(),
                    "--headless=new",
                    "--no-sandbox",
                    "--disable-gpu",
                    "--no-first-run",
                    f"--user-data-dir={profile}",
                    f"--accept-lang={accept}",
                    *([f"--window-size={size}"] if size else []),
                    "--virtual-time-budget=5000",
                    "--dump-dom",
                    self.server.url.replace("secret", token)
                    + (f"&lang={hint}" if hint else ""),
                ]
            )
        return re.sub(
            r'<script id="texts".*?</script>', "", done.stdout, flags=re.DOTALL
        )

    def test_preferred_language_chooses_the_texts(self):
        for accept, language in (
            ("es-MX", "es"),
            ("hi-IN", "hi"),
            ("zh-CN", "zh-Hans"),
            ("zh-Hans-SG", "zh-Hans"),
            ("zh", "zh-Hans"),
            ("fr,es", "es"),
            ("en-GB,es", "en"),
            ("zh-TW", "en"),
            ("zh-HK", "en"),
            ("fr", "en"),
        ):
            with self.subTest(accept=accept):
                page = self.page(accept)
                texts = self.texts[language]
                self.assertIn(f'<html lang="{language}">', page)
                for key in ("projects", "jobs", "verify", "route", "export"):
                    self.assertIn(f">{texts[key]}<", page)
                self.assertIn(f'"pill bad">{texts["status_blocked"]}<', page)
                self.assertIn(f'"pill ok">{texts["status_preview_zero_opens"]}<', page)
                self.assertIn(texts["native_blocked"].replace("{open}", "3"), page)
                reason = "Routing needs a saved schematic and PCB"
                self.assertIn(f">{self.sentences[reason][language]}<", page)
                self.assertIn(f"{texts['route']} · Board<", page)

    def test_the_language_an_app_puts_in_the_link_comes_before_the_browser_languages(
        self,
    ):
        for accept, hint, language in (
            ("fr", "hi", "hi"),
            ("es", "zh-Hans", "zh-Hans"),
            ("es", "en", "en"),
            ("es", "fr", "es"),
        ):
            with self.subTest(accept=accept, hint=hint):
                page = self.page(accept, hint=hint)
                self.assertIn(f'<html lang="{language}">', page)
                self.assertIn(f"{self.texts[language]['route']} · Board<", page)

    def test_a_narrow_phone_holds_text_of_twice_the_size_and_buttons_for_a_finger(self):
        widest = """<style>body { width: 320px; }</style><script>setTimeout(() => {
          document.getElementById("selected").hidden = false;
          latest.show("Preview routing · Running · 12:34");
          const nodes = [...document.querySelectorAll("body *")].filter((node) => !node.closest("dialog, script, svg"));
          const sizes = nodes.map((node) => parseFloat(getComputedStyle(node).fontSize));
          nodes.forEach((node, at) => node.style.fontSize = 2 * sizes[at] + "px");
          const found = { right: 0, lowest: 999, broken: [] };
          for (const place of Places.NAMES) {
            places.show(place);
            const shown = nodes.filter((node) => node.getClientRects().length);
            found.right = Math.max(found.right, ...shown.map((node) => node.getBoundingClientRect().right));
            for (const button of shown.filter((node) => node.matches("button, summary"))) {
              found.lowest = Math.min(found.lowest, button.getBoundingClientRect().height);
              const walker = document.createTreeWalker(button, NodeFilter.SHOW_TEXT);
              for (let part = walker.nextNode(); part; part = walker.nextNode()) {
                for (const word of part.data.matchAll(/\\S+/g)) {
                  const range = new Range();
                  range.setStart(part, word.index);
                  range.setEnd(part, word.index + word[0].length);
                  if (new Set([...range.getClientRects()].map(({ top }) => top)).size > 1) found.broken.push(word[0]);
                }
              }
            }
          }
          document.title = JSON.stringify(found);
        }, 4000)</script>"""
        larger = Path(self.folder.name) / "larger.html"
        larger.write_text(PAGE.read_text("utf-8") + widest, encoding="utf-8")
        with mock.patch("autopcb.serve.PAGE", larger):
            for language in self.texts:
                with self.subTest(language=language):
                    # An upright window, as media queries see it, with a body as narrow
                    # as a small phone: the window itself is never under 500 pixels.
                    shown = self.page(language, size="500,1000")
                    found = json.loads(re.search("<title>(.*)</title>", shown)[1])
                    self.assertLessEqual(found["right"], 320)
                    self.assertGreaterEqual(found["lowest"], 48)
                    # Chinese has no spaces, and a line may end after any sign.
                    self.assertTrue(language == "zh-Hans" or not found["broken"], found)

    def test_a_board_that_loads_takes_its_place_before_it_is_drawn(self):
        moved = """<style>body { width: 390px; }</style><script>setTimeout(() => {
          const picture = document.getElementById("board");
          const buttons = () => document.querySelector(".actions").getBoundingClientRect().top;
          let drawn;
          draw = () => new Promise((done) => { drawn = done; });
          choose({ path: "a", name: "A" });
          const loading = buttons();
          picture.onload = () => setTimeout(() => { document.title = buttons() - loading; });
          drawn(true);
          picture.src = "data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' width='300' height='200'/>";
        }, 4000)</script>"""
        chosen = Path(self.folder.name) / "chosen.html"
        chosen.write_text(PAGE.read_text("utf-8") + moved, encoding="utf-8")
        with mock.patch("autopcb.serve.PAGE", chosen):
            title = re.search("<title>(.*)</title>", self.page("en"))
        # Else a finger that is on its way to a button meets the board.
        self.assertLess(abs(float(title.group(1))), 48)

    def test_a_wrong_token_is_explained_in_the_preferred_language(self):
        for accept, language in (("es", "es"), ("hi", "hi"), ("zh-CN", "zh-Hans")):
            with self.subTest(accept=accept):
                with mock.patch("sys.stderr"):
                    page = self.page(accept, token="wrong")
                wrong = (
                    "Missing or wrong access token. Open the newest link that "
                    "autopcb serve prints."
                )
                self.assertIn(self.sentences[wrong][language], page)


if __name__ == "__main__":
    unittest.main()
