"""test_kicad_sexpr.py: check the forms, spans and errors of KiCad texts, and which are kept.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import random
import unittest
from unittest import mock

from core.kicad_sexpr import (
    Atom,
    Form,
    SExpressionParser,
    parse,
    quote,
    select_direct_children,
)


class ReadingTests(unittest.TestCase):
    """Tests of the forms that a text gives and of the texts that are refused."""

    def test_words_strings_and_forms_keep_their_places(self):
        self.assertEqual(
            parse('\ufeff (a "b \\"c\\"\\n"(d\t-1.5)e"f")\n'),
            Form(
                2,
                29,
                (
                    Atom(3, 4, "a"),
                    Atom(5, 16, 'b "c"\n'),
                    Form(16, 24, (Atom(17, 18, "d"), Atom(19, 23, "-1.5"))),
                    Atom(24, 25, "e"),
                    Atom(25, 28, "f"),
                ),
            ),
        )

    def test_unfamiliar_escapes_stay(self):
        for text, value in (
            (r'"a\\b\tc"', "a\\b\tc"),
            (r'"\x\"\r"', '\\x"\r'),
            ('"\\\n"', "\\\n"),
            ('""', ""),
        ):
            with self.subTest(text=text):
                self.assertEqual(quote.decode(text), value)

    def test_every_refused_text_says_where(self):
        for text, reason in (
            ("", "Unclosed or missing S-expression"),
            ("\ufeff \n", "Unclosed or missing S-expression"),
            ("(root (a)", "Unclosed or missing S-expression"),
            (" root", "Unexpected text outside S-expression at character 1"),
            ('"root', "Unexpected text outside S-expression at character 0"),
            ("(root) x", "Unexpected text outside S-expression at character 7"),
            ("(root) \ufeff", "Unexpected text outside S-expression at character 7"),
            ("(root (a)))", "Unexpected ')' at character 10"),
            ("(root) (second)", "Multiple top-level S-expressions"),
            ("(root ())", "Expression has no name at character 6"),
            ("((bad))", "Expression has no name at character 0"),
            ('(root (a "b\\"))', "Unterminated quoted string at character 9"),
            ('(root "a\\', "Unterminated quoted string at character 6"),
        ):
            with self.subTest(text=text), self.assertRaises(ValueError) as refused:
                parse(text)
            self.assertEqual(str(refused.exception), reason)

    def test_children_are_selected_without_the_forms_of_the_text(self):
        text = '(root (a "(b)" 1) (b (a 2)) ("a" (c (d ")")) 3) (a))\n'
        with mock.patch("core.kicad_sexpr.parse", side_effect=AssertionError):
            self.assertEqual(
                select_direct_children(text, "a"),
                ('(a "(b)" 1)', '("a" (c (d ")")) 3)', "(a)"),
            )

    def test_varied_documents_read_as_they_were_written(self):
        chance = random.Random(20261101)
        names = ("setup", "layer", "a", "x y", 'quote"name', "\u03bb")
        values = ("a", "(setup)", 'a"b', r"a\\b", "\n", "\ufeff")

        def write(depth=0):
            """Write a random expression of up to four nested levels.

            Outputs:
                Its text, with bare and quoted names, and its content as nested tuples.
            """
            name = chance.choice(names)
            texts, contents = [name if name.isalnum() else quote(name)], [name]
            for _ in range(chance.randrange(4)):
                if depth < 4 and chance.random() < 0.6:
                    text, content = write(depth + 1)
                else:
                    content = chance.choice(values)
                    text = quote(content)
                texts.append(text)
                contents.append(content)
            return f"({chance.choice((' ', chr(10) + chr(9))).join(texts)})", tuple(
                contents
            )

        def content(text, item):
            """The content of an atom or form, whose place in ``text`` must hold it."""
            part = text[item.start : item.end]
            if isinstance(item, Atom):
                self.assertIn(part, (item.value, quote(item.value)))
                return item.value
            self.assertEqual((part[0], part[-1]), ("(", ")"))
            return tuple(content(text, child) for child in item.items)

        for _ in range(500):
            text, written = write()
            self.assertEqual(content(text, parse(text)), written)


class KeptFormsTests(unittest.TestCase):
    """Tests that equal texts share their forms within a limit."""

    def setUp(self):
        """Watch a parser that may keep 20 characters."""
        self.parser = SExpressionParser()
        self.parser.KEPT_CHARACTERS = 20
        watch = mock.patch.object(self.parser, "_read", wraps=self.parser._read)
        self.read = watch.start()
        self.addCleanup(watch.stop)

    def reads(self, *texts):
        """Parse the texts and return those that were read, each as a new string."""
        self.read.reset_mock()
        for text in texts:
            self.assertEqual(self.parser(text.encode().decode()), parse(text))
        return [call.args[0] for call in self.read.call_args_list]

    def test_a_text_is_read_again_only_when_it_differs(self):
        self.assertEqual(
            self.reads("(a 1)", "(a 1)", "(a 2)", "(a 1)"), ["(a 1)", "(a 2)"]
        )

    def test_the_text_used_longest_ago_makes_room(self):
        first, second, third = "(a 1234)", "(b 1234)", "(c 1234)"
        self.reads(first, second, first, third)
        self.assertEqual(self.reads(first, third, second), [second])

    def test_a_text_above_the_limit_is_not_kept(self):
        long = "(a 12345678901234567890)"
        self.reads("(b 1)")
        self.assertEqual(self.reads(long, long, "(b 1)"), [long, long])

    def test_a_refused_text_is_refused_again(self):
        for _ in range(2):
            with self.assertRaises(ValueError):
                self.parser("(a")


if __name__ == "__main__":
    unittest.main()
