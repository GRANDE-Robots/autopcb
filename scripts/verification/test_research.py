"""test_research.py: check what a source lookup downloads and refuses.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import io
import json
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError

from autopcb import research
from autopcb.research import SourceLookup


class Response(io.BytesIO):
    """A downloaded document with the URL it was finally read from."""

    def __init__(self, content: bytes, url: str):
        """Hold the document bytes and the final URL."""
        super().__init__(content)
        self.url = url


class SourceLookupTests(unittest.TestCase):
    """Tests for the only AutoPCB job that uses the network."""

    def setUp(self):
        """Choose an output folder that does not exist yet."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.output = Path(folder.name) / "sources"

    def look_up(self, *sources, content=b"%PDF-1.7", final_url=None):
        """Run a lookup with every download answered from memory.

        Inputs:
            sources: Source URL of each part.
            content: Bytes of every document.
            final_url: URL after redirects; the requested one when None.
        Outputs:
            The lookup's report. ``self.requests`` holds the requests it made.
        """
        self.requests = []

        def answer(request, timeout):
            """Record a request and return the document."""
            self.requests.append(request)
            return Response(content, final_url or request.full_url)

        parts = {f"U{i}": {"source": source} for i, source in enumerate(sources)}
        with mock.patch.object(research, "urlopen", answer):
            return SourceLookup.run(
                {"proposal_id": "p", "components": parts}, self.output
            )

    def assert_refused(self, message, *sources, **answer):
        """Assert that a lookup fails and leaves no folder behind."""
        with self.assertRaisesRegex(ValueError, message):
            self.look_up(*sources, **answer)
        self.assertFalse(self.output.exists())

    def test_each_distinct_source_is_saved_once_with_its_hash(self):
        report = self.look_up(
            "https://b.example/2", "https://a.example/1", "https://b.example/2"
        )
        self.assertEqual(
            [(file["file"], file["source"]) for file in report["sources"]],
            [
                ("source-01.pdf", "https://a.example/1"),
                ("source-02.pdf", "https://b.example/2"),
            ],
        )
        self.assertEqual(
            report["sources"][0]["sha256"], sha256(b"%PDF-1.7").hexdigest()
        )
        self.assertEqual((self.output / "source-01.pdf").read_bytes(), b"%PDF-1.7")
        saved = json.loads((self.output / "sources.json").read_text(encoding="utf-8"))
        self.assertEqual(saved, report)

    def test_a_request_carries_nothing_but_the_source_url(self):
        self.look_up("https://a.example/1", content=b" <html>")
        (request,) = self.requests
        self.assertEqual((request.get_method(), request.data), ("GET", None))
        self.assertEqual(set(request.headers), {"User-agent", "Accept"})
        self.assertTrue((self.output / "source-01.html").is_file())

    def test_only_https_without_credentials_is_requested(self):
        for source in (
            "http://a.example/1",
            "file:///etc/passwd",
            "https://user:secret@a.example/1",
            "https:///1",
        ):
            with self.subTest(source=source):
                self.assert_refused("HTTPS source URL is required", source)
                self.assertEqual(self.requests, [])

    def test_a_redirect_to_plain_http_is_refused(self):
        self.assert_refused(
            "redirected", "https://a.example/1", final_url="http://a.example/1"
        )

    def test_an_empty_or_oversized_document_is_refused(self):
        for content in (b"", b"0" * (25 * 1024**2 + 1)):
            with self.subTest(size=len(content)):
                self.assert_refused(
                    "download limit", "https://a.example/1", content=content
                )

    def test_a_failed_download_names_its_source(self):
        source = "https://a.example/1"
        refusal = HTTPError(source, 429, "Too Many Requests", None, None)
        with (
            mock.patch.object(research, "urlopen", side_effect=refusal),
            self.assertRaisesRegex(OSError, f"{source}: HTTP Error 429"),
        ):
            SourceLookup.run({"components": {"U1": {"source": source}}}, self.output)
        self.assertFalse(self.output.exists())

    def test_a_proposal_names_between_one_and_24_sources(self):
        self.assert_refused("between one and 24")
        self.assert_refused(
            "between one and 24", *(f"https://a.example/{i}" for i in range(25))
        )


if __name__ == "__main__":
    unittest.main()
