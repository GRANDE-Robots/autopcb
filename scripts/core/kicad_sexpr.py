"""kicad_sexpr.py: read KiCad S-expressions while preserving the original source text.

The parser records spans instead of reformatting the document.  Callers can
therefore edit individual expressions without rewriting unrelated geometry,
UUIDs, formatting, or line endings.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import gc
import json
import re
import threading
from typing import Iterator, NamedTuple


class Atom(NamedTuple):
    """A quoted or unquoted token in the original text."""

    start: int
    end: int
    value: str


class Form(NamedTuple):
    """One complete parenthesized expression and its direct contents."""

    start: int
    end: int
    items: tuple[Atom | Form, ...]

    @property
    def name(self) -> str:
        """The expression's leading atom, or an empty string when it has none."""
        if not self.items or not isinstance(self.items[0], Atom):
            return ""
        return self.items[0].value

    def atoms(self) -> tuple[Atom, ...]:
        """The tokens directly inside the expression."""
        return tuple(item for item in self.items if isinstance(item, Atom))

    def children(self, name: str | None = None) -> tuple[Form, ...]:
        """The nested expressions directly inside, optionally only those called ``name``."""
        return tuple(
            item
            for item in self.items
            if isinstance(item, Form) and (name is None or item.name == name)
        )

    def descendants(self) -> Iterator[Form]:
        """Yield nested forms without depending on Python's recursion limit."""
        pending = list(reversed(self.children()))
        while pending:
            current = pending.pop()
            yield current
            pending.extend(reversed(current.children()))


class KiCadString:
    """Encodes text as a quoted KiCad string and decodes quoted tokens."""

    ESCAPES = {'"': '"', "\\": "\\", "n": "\n", "r": "\r", "t": "\t"}
    ESCAPED = re.compile(r"\\([\s\S])")

    def __call__(self, value: str) -> str:
        """Encode a text property as a quoted KiCad string."""
        return json.dumps(value, ensure_ascii=False)

    def decode(self, text: str) -> str:
        """Decode common KiCad escapes and preserve unfamiliar escape sequences.

        Inputs:
            text: A token including its surrounding quotes.
        """
        value = text[1:-1]
        if "\\" not in value:
            return value
        return self.ESCAPED.sub(
            lambda escape: self.ESCAPES.get(escape[1], escape[0]), value
        )


quote = KiCadString()

# The pattern of a quoted string.
STRING = r'"[^"\\]*(?:\\[\s\S][^"\\]*)*"'


class SExpressionParser:
    """Parses one KiCad S-expression into forms that keep their source spans.

    It keeps the forms of the texts it read last, because the steps of a run ask for the
    same documents again and again. A text is known by its whole content.
    """

    # A word, "(", ")", a quoted string, or the quote of a string without an end.
    TOKEN = re.compile(rf'\s*(?:([^()\s"]+)|(\()|(\))|({STRING})|("))')
    # The forms take about 28 bytes for each character, so these take 110 MB.
    KEPT_CHARACTERS = 4_000_000

    def __init__(self):
        """Start without any kept text."""
        self._kept: dict[str, Form] = {}
        self._size = 0
        self._lock = threading.Lock()

    def __call__(self, source: str) -> Form:
        """Parse exactly one expression, rejecting extra or unbalanced text.

        Outputs:
            The root form. Raises ValueError for text outside the expression,
            a second top-level expression, an unnamed or unclosed expression,
            or an unterminated string.
        """
        with self._lock:
            root = self._kept.pop(source, None)
            if root is not None:
                self._kept[source] = root
                return root
        # Forms hold no cycles, and each collection would visit all of them again.
        collecting = gc.isenabled()
        gc.disable()
        try:
            root = self._read(source)
        finally:
            if collecting:
                gc.enable()
        if len(source) <= self.KEPT_CHARACTERS:
            with self._lock:
                if source not in self._kept:
                    self._kept[source] = root
                    self._size += len(source)
                while self._size > self.KEPT_CHARACTERS:
                    oldest = next(iter(self._kept))
                    del self._kept[oldest]
                    self._size -= len(oldest)
        return root

    def _read(self, source: str) -> Form:
        """Build the forms of a text, as ``__call__`` describes them."""
        word, opening, closing, string = range(1, 5)  # The groups of TOKEN.
        enclosing: list[tuple[int, list[Atom | Form] | None]] = []
        root: Form | None = None
        start, items = 0, None  # The innermost open expression.
        for token in self.TOKEN.finditer(
            source, 1 if source.startswith("\ufeff") else 0, len(source.rstrip())
        ):
            kind = token.lastindex
            if kind == opening:
                if root is not None:
                    raise ValueError("Multiple top-level S-expressions")
                enclosing.append((start, items))
                start, items = token.start(kind), []
                continue
            begin, end = token.span(kind)
            if items is None:
                raise ValueError(
                    f"Unexpected ')' at character {begin}"
                    if kind == closing
                    else f"Unexpected text outside S-expression at character {begin}"
                )
            if kind == word:
                items.append(Atom(begin, end, token[kind]))
            elif kind == string:
                items.append(Atom(begin, end, quote.decode(token[kind])))
            elif kind == closing:
                if not items or not isinstance(items[0], Atom):
                    raise ValueError(f"Expression has no name at character {start}")
                form = Form(start, end, tuple(items))
                start, items = enclosing.pop()
                if items is None:
                    root = form
                else:
                    items.append(form)
            else:
                raise ValueError(f"Unterminated quoted string at character {begin}")
        if root is None:
            raise ValueError("Unclosed or missing S-expression")
        return root


parse = SExpressionParser()


class DirectChildren:
    """Selects a document's root children by name without building the full tree."""

    CONTENT = rf'[^()"]*(?:{STRING}[^()"]*)*'
    # The start of an expression, with its end if it holds no other one, or an end; each
    # with what follows up to the next parenthesis.
    PART = re.compile(
        rf'\(\s*([^()\s"]+|{STRING}){CONTENT}(?:(\)){CONTENT})?|\){CONTENT}'
    )

    def __call__(self, source: str, name: str) -> tuple[str, ...]:
        """Select root children while checking the syntax of the whole text.

        Inputs:
            source: The whole S-expression text.
            name: The child expression name to select.
        Outputs:
            The source text of each matching direct child, in order. Raises the
            ValueError of the parser for text that is not exactly one expression.
        """
        selected: list[str] = []
        begin = depth = cursor = 0
        for part in self.PART.finditer(source):
            if part.start() != cursor:
                break
            cursor = part.end()
            title, closed = part.groups()
            if title is None:
                depth -= 1
                end = part.start() + 1
                if depth == 1 and begin:
                    selected.append(source[begin:end])
                    begin = 0
                elif not depth:
                    if source[end:].strip():
                        break
                    return tuple(selected)
                continue
            if depth == 1 and name == (
                quote.decode(title) if title[0] == '"' else title
            ):
                if closed:
                    selected.append(source[part.start() : part.end(2)])
                else:
                    begin = part.start()
            if not closed:
                depth += 1
            elif not depth:
                break
        return tuple(
            source[form.start : form.end] for form in parse(source).children(name)
        )


select_direct_children = DirectChildren()
