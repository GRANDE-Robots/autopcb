"""app_texts.py: write the phone apps' string files from apps/texts.json.

The Android and iOS apps show the same pairing and connection messages. Each text
and its translations are written once, in apps/texts.json, and this module renders
the files each platform compiles: Android ``strings.xml`` per language and iOS
``Localizable.strings`` and ``InfoPlist.strings`` per language.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from xml.sax.saxutils import escape

APPS = Path(__file__).resolve().parents[2] / "apps"


class AppTexts:
    """The string files of both apps, rendered from one catalogue."""

    SOURCE = "Generated from apps/texts.json by scripts/utils/app_texts.py; edit the catalogue."
    COPYRIGHT = "Copyright: GRANDE Robots and Aaron John Sabu"

    def __init__(self, catalogue: dict):
        """Inputs:
        catalogue: ``languages`` (tags, English first) and the sections ``shared``,
            ``android``, ``ios`` and ``ios_info``. A section maps each key to its text
            per language, or to one string that is the same in every language.
        """
        self.catalogue = catalogue
        self.languages: list[str] = catalogue["languages"]

    def texts(self, sections: tuple[str, ...], language: str) -> dict[str, str]:
        """The translated texts of some sections in one language, by key."""
        return {
            key: text[language]
            for section in sections
            for key, text in self.catalogue[section].items()
            if isinstance(text, dict)
        }

    def android(self, language: str) -> str:
        """One Android ``strings.xml``.

        Outputs:
            The translated texts of ``shared`` and ``android`` in the language. The
            English file also holds the texts that are the same in every language,
            marked untranslatable.
        """
        lines = [
            '<?xml version="1.0" encoding="utf-8"?>',
            "<!--",
            f"  strings.xml: every text the app shows ({language}).",
            f"  {self.SOURCE}",
            "",
            f"  {self.COPYRIGHT}",
            "-->",
            "<resources>",
        ]
        if language == self.languages[0]:
            lines += [
                f'    <string name="{key}" translatable="false">{self.android_text(text)}</string>'
                for key, text in self.catalogue["android"].items()
                if isinstance(text, str)
            ]
        lines += [
            f'    <string name="{key}">{self.android_text(text)}</string>'
            for key, text in self.texts(("shared", "android"), language).items()
        ]
        return "\n".join([*lines, "</resources>", ""])

    @staticmethod
    def android_text(text: str) -> str:
        """A text as Android resource XML: markup, quotes and backslashes escaped."""
        quoted = text.replace("\\", "\\\\").replace("'", "\\'").replace('"', '\\"')
        return escape(quoted)

    def ios(self, name: str, sections: tuple[str, ...], language: str) -> str:
        """One iOS ``.strings`` table.

        Inputs:
            name: File name, for the header.
            sections: Catalogue sections the table holds.
            language: Language tag.
        Outputs:
            One ``"key" = "text";`` line per text, quotes and backslashes escaped.
        """
        lines = [
            f"/* {name}: texts of the iOS app ({language}).",
            f"   {self.SOURCE}",
            "",
            f"   {self.COPYRIGHT} */",
        ]
        for key, text in self.texts(sections, language).items():
            quoted = text.replace("\\", "\\\\").replace('"', '\\"')
            lines.append(f'"{key}" = "{quoted}";')
        return "\n".join([*lines, ""])

    def files(self) -> dict[str, str]:
        """Every generated file.

        Outputs:
            File text by path relative to the apps folder. English is the Android
            default ``values`` folder; a tag with a script, such as zh-Hans, becomes
            the folder ``values-b+zh+Hans``. iOS uses ``<tag>.lproj``.
        """
        files = {}
        for language in self.languages:
            qualifier = (
                "b+" + language.replace("-", "+") if "-" in language else language
            )
            folder = (
                "values" if language == self.languages[0] else f"values-{qualifier}"
            )
            files[f"android/app/src/main/res/{folder}/strings.xml"] = self.android(
                language
            )
            for name, sections in (
                ("Localizable.strings", ("shared", "ios")),
                ("InfoPlist.strings", ("ios_info",)),
            ):
                path = f"ios/Resources/{language}.lproj/{name}"
                files[path] = self.ios(name, sections, language)
        return files


class AppTextFiles:
    """The generated string files as they are on disk."""

    def __init__(self, apps: Path = APPS):
        """Inputs:
        apps: Folder that holds ``texts.json`` and the two app folders.
        """
        self.apps = apps
        catalogue = json.loads((apps / "texts.json").read_text(encoding="utf-8"))
        self.expected = AppTexts(catalogue).files()

    def stale(self) -> list[str]:
        """The generated files that are missing or differ from the catalogue."""
        return [
            path
            for path, text in self.expected.items()
            if not (self.apps / path).is_file()
            or (self.apps / path).read_text(encoding="utf-8") != text
        ]

    def write(self) -> list[str]:
        """Write the stale files and return their paths."""
        stale = self.stale()
        for path in stale:
            target = self.apps / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(self.expected[path], encoding="utf-8", newline="\n")
        return stale


class AppTextCommand:
    """Command-line entry: bring the generated string files up to date."""

    def __call__(self, argv: list[str] | None = None) -> int:
        """Write the stale files and print them as one JSON report."""
        argparse.ArgumentParser(description=__doc__).parse_args(argv)
        json.dump({"status": "written", "files": AppTextFiles().write()}, sys.stdout)
        print()
        return 0


main = AppTextCommand()

if __name__ == "__main__":
    raise SystemExit(main())
