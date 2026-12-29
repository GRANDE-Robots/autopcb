"""test_app_texts.py: tests of the phone apps' shared texts and generated files.

Every text exists in every language, the files the apps compile are exactly what the
catalogue renders, and the iOS sources ask only for texts the catalogue holds.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import contextlib
import io
import json
import plistlib
import re
import unittest
from unittest import mock
from xml.etree import ElementTree

from utils import app_texts
from utils.app_texts import APPS, AppTextFiles, AppTexts


class AppTextTests(unittest.TestCase):
    """Tests of apps/texts.json and the string files generated from it."""

    SECTIONS = ("shared", "android", "ios", "ios_info")

    def setUp(self):
        """Read the catalogue."""
        self.catalogue = json.loads((APPS / "texts.json").read_text(encoding="utf-8"))
        self.languages = self.catalogue["languages"]

    def test_apps_offer_english_spanish_hindi_and_simplified_chinese(self):
        self.assertEqual(self.languages, ["en", "es", "hi", "zh-Hans"])
        self.assertEqual(list(self.catalogue["review"]), self.languages[1:])

    def test_every_text_exists_in_every_language_with_the_same_placeholders(self):
        placeholder = re.compile(r"%[\d$]*[a-zA-Z@]|\{\w+\}")
        for section in self.SECTIONS:
            for key, text in self.catalogue[section].items():
                if isinstance(text, str):
                    continue
                self.assertEqual(list(text), self.languages, key)
                for language in self.languages:
                    self.assertTrue(text[language].strip(), (key, language))
                    self.assertEqual(
                        placeholder.findall(text[language]),
                        placeholder.findall(text["en"]),
                        (key, language),
                    )

    def test_a_key_belongs_to_one_section(self):
        keys = [key for section in self.SECTIONS for key in self.catalogue[section]]
        self.assertEqual(len(keys), len(set(keys)))

    def test_generated_files_are_what_the_catalogue_renders(self):
        self.assertEqual(AppTextFiles().stale(), [])

    def test_android_files_are_resource_xml_that_keeps_quotes_and_ampersands(self):
        files = AppTexts(self.catalogue).files()
        default = ElementTree.fromstring(
            files["android/app/src/main/res/values/strings.xml"]
        )
        texts = {node.get("name"): node for node in default}
        self.assertEqual(texts["link_hint"].get("translatable"), "false")
        self.assertIn("&pin=", texts["link_hint"].text)
        self.assertIn("AutoPCB\\'s", texts["status_untrusted"].text)
        translated = {
            name for name, node in texts.items() if not node.get("translatable")
        }
        for folder in ("values-es", "values-hi", "values-b+zh+Hans"):
            other = ElementTree.fromstring(
                files[f"android/app/src/main/res/{folder}/strings.xml"]
            )
            self.assertEqual({node.get("name") for node in other}, translated, folder)

    def test_ios_tables_hold_one_quoted_line_per_text(self):
        files = AppTexts(self.catalogue).files()
        line = re.compile(r'^"(\w+)" = "((?:[^"\\]|\\.)*)";$')
        expected = set(self.catalogue["shared"]) | set(self.catalogue["ios"])
        for language in self.languages:
            table = files[f"ios/Resources/{language}.lproj/Localizable.strings"]
            body = table.split("*/\n", 1)[1].splitlines()
            self.assertEqual({line.match(row).group(1) for row in body}, expected)

    def test_ios_sources_ask_only_for_texts_the_catalogue_holds_and_for_all_of_them(
        self,
    ):
        swift = "".join(
            path.read_text(encoding="utf-8")
            for folder in ("Sources", "Core")
            for path in sorted((APPS / "ios" / folder).glob("*.swift"))
        )
        asked = set(
            re.findall(
                r'(?:\b(?:Text|Button|TextField|Label)\(|String\(localized: |return )"(\w+)"',
                swift,
            )
        )
        self.assertEqual(
            asked, set(self.catalogue["shared"]) | set(self.catalogue["ios"])
        )

    def test_asking_for_help_writes_nothing(self):
        with (
            mock.patch.object(app_texts.AppTextFiles, "write") as write,
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaises(SystemExit),
        ):
            app_texts.main(["--help"])
        write.assert_not_called()

    def test_info_plist_carries_the_english_usage_descriptions(self):
        with (APPS / "ios" / "Resources" / "Info.plist").open("rb") as handle:
            plist = plistlib.load(handle)
        for key, text in self.catalogue["ios_info"].items():
            self.assertEqual(plist[key], text["en"])


if __name__ == "__main__":
    unittest.main()
