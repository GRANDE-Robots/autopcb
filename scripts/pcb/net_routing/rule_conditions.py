"""rule_conditions.py: judge the conditions of KiCad's custom design rules before copper is
drawn.

A condition is read as KiCad 10 reads it: ``||`` binds tighter than ``&&``, text compares
without regard to case, and ``*`` and ``?`` in a text on the right stand for any
characters. Where KiCad looks at finished copper, a search has to judge a track that does
not exist yet, so an answer has four grades instead of two.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import operator
import re
from collections.abc import Iterator
from dataclasses import dataclass
from enum import IntEnum
from functools import lru_cache
from typing import ClassVar


class Truth(IntEnum):
    """How far a condition is known to hold.

    The grades are in order, so AND is the least and OR the greatest of its sides.
    ``UNREAD`` is a fact about a new track that a search cannot know; a rule that rests on
    it is left to KiCad's check. ``MAYBE`` is a fact about the board that is not worked
    out; such a rule counts when it asks for more.
    """

    NO = 0
    UNREAD = 1
    MAYBE = 2
    YES = 3

    @classmethod
    def of(cls, value) -> Truth:
        """Judge a value as KiCad does: any number but 0 holds, text and nothing do not."""
        if isinstance(value, Truth):
            return value
        number = isinstance(value, (int, float, NetNumber))
        return cls.YES if number and value else cls.NO

    @property
    def certain(self) -> bool:
        """Whether the answer is known."""
        return self in (Truth.NO, Truth.YES)

    def __invert__(self) -> Truth:
        """The answer to the opposite question."""
        return {Truth.NO: Truth.YES, Truth.YES: Truth.NO}.get(self, self)


class Wildcard:
    """Tells whether a name fits a text in which * and ? stand for any characters."""

    def __call__(self, text: str, name: str, *, exact_case: bool = True) -> bool:
        """Compare the whole name."""
        return self._pattern(text, exact_case).fullmatch(name) is not None

    @staticmethod
    @lru_cache(maxsize=1024)
    def _pattern(text: str, exact_case: bool) -> re.Pattern:
        """Compile a text to a regular expression."""
        return re.compile(
            "".join({"*": ".*", "?": "."}.get(c, re.escape(c)) for c in text),
            re.DOTALL if exact_case else re.DOTALL | re.IGNORECASE,
        )


wildcard = Wildcard()


@dataclass(frozen=True)
class Text:
    """A text value of a condition.

    Inputs:
        names: the names that the value answers to, the full one first.
        exact_case: whether capitals count, as they do in layer names.
        literal: whether the rule itself holds the text, so that it can have wildcards.
    """

    names: tuple[str, ...]
    exact_case: bool = False
    literal: bool = False

    def equals(self, other: Text) -> bool:
        """Whether KiCad takes this text, on the left, for equal to the other one."""
        exact = self.exact_case or other.exact_case
        if other.literal:
            return any(
                wildcard(other.names[0], name, exact_case=exact) for name in self.names
            )
        first, second = self.names[0], other.names[0]
        # Capitals always count between two items: KiCad compares their nets, not names.
        ignore_case = self.literal and not exact
        return first == second or (ignore_case and first.lower() == second.lower())


@dataclass(frozen=True)
class NetNumber:
    """The number of a net, which KiCad gives for the property Net.

    Inputs:
        net: net name; the number itself is not known.
    """

    net: str

    def __bool__(self) -> bool:
        """Whether the number is not 0, which stands for no net."""
        return bool(self.net)


@dataclass(frozen=True)
class Selector:
    """A courtyard or a named area that a condition asks about.

    Inputs:
        kind: "courtyard", "front courtyard", "back courtyard", "area", or "enclosing
            area" for one that holds the whole item.
        name: the reference, library identifier, area name or area identifier, which can
            have wildcards.
    """

    kind: str
    name: str

    COURTYARDS: ClassVar = {
        f"{verb}{side}courtyard": f"{side} courtyard".strip()
        for verb in ("inside", "intersects")
        for side in ("", "front", "back")
    }
    AREAS: ClassVar = {
        "insidearea": "area",
        "intersectsarea": "area",
        "intersectskeepout": "area",
        "enclosedbyarea": "enclosing area",
    }

    @classmethod
    def of(cls, function: str, arguments: tuple[str, ...] | None) -> Selector | None:
        """The courtyard or area that a function asks about.

        Inputs:
            function: name of a rule function in lower case, or of a property.
            arguments: the texts it gets; None for a property.
        Outputs:
            The selector; None for another function, and for a class of components, which
            is not looked up.
        """
        kind = cls.COURTYARDS.get(function) or cls.AREAS.get(function)
        if kind is None or not arguments or arguments[0].startswith("${"):
            return None
        return cls(kind, arguments[0])

    def names(self, text: str) -> bool:
        """Whether the selector asks for something with this name. KiCad takes the texts A
        and B for the items themselves, which are no courtyard and no area."""
        return self.name not in {"A", "B"} and wildcard(self.name, text)


@dataclass(frozen=True)
class RuleItem:
    """What is known about one item, A or B, when a condition is judged.

    Inputs:
        kind: Track, Pad, Via, Keepout, or Shape for a text, a drawing or a zone.
        layer: the names of the copper layer that the rule is judged on, KiCad's first.
        net: net name.
        net_class: name of the net's effective class, which lists several with commas.
        net_classes: the classes that the effective one joins.
        mate: the net that KiCad pairs with this one by name, or "".
        certain: selectors of the courtyards and areas that the item surely meets.
        possible: selectors of those that it can meet.
        saved: whether the board has the item already, so that it can have properties
            that are not listed here.
        layers: the names of all copper layers the item is on; those of ``layer`` when
            empty.
        pad_type: KiCad's name for the type of a pad, such as "SMD".
    """

    kind: str
    layer: tuple[str, ...]
    net: str
    net_class: str
    net_classes: tuple[str, ...]
    mate: str = ""
    certain: frozenset[Selector] = frozenset()
    possible: frozenset[Selector] = frozenset()
    saved: bool = False
    layers: tuple[str, ...] = ()
    pad_type: str = ""

    # Properties by the kinds of items that have them, as KiCad 10 looks them up. A track
    # has none of them.
    FIELDS: ClassVar = {
        "Pad": frozenset(
            (
                *("component class", "componentclass", "copper layers"),
                *("do not populate", "exclude from bill of materials"),
                *("exclude from position files", "exempt from courtyard requirement"),
                *("fabrication property", "hole shape", "hole size x", "hole size y"),
                *("library link", "not in schematic", "pad number", "pad shape"),
                *("pad to die delay", "pad to die length", "pin name"),
                *("pin type", "position x", "position y", "reference", "size x"),
                "size y",
            )
        ),
        "Via": frozenset(
            (
                *("capping", "diameter", "filling", "hole", "layer bottom"),
                *("layer top", "position x", "position y", "via type"),
            )
        ),
        "Shape": frozenset(("name",)),
    }
    PLACES: ClassVar = frozenset(
        f"{end} {axis}" for end in ("start", "end", "origin") for axis in "xy"
    )

    @staticmethod
    def field_name(name: str) -> str:
        """The name of a property as KiCad looks it up."""
        return name.replace("_", " ").lower()

    def value(self, name: str):
        """A property of the item.

        Outputs:
            Its value, None when such an item has no such property, or UNREAD or MAYBE for
            one that is not known.
        """
        name = self.field_name(name)
        if name == "type":
            return Truth.MAYBE if self.kind == "Shape" else Text((self.kind,))
        if name == "netname":
            return Text((self.net,))
        if name == "netclass":
            return Text((self.net_class, *self.net_classes))
        if name == "net class":
            # KiCad compares this one only with the joined name of several classes.
            return Text((self.net_class,))
        if name == "net":
            return NetNumber(self.net)
        if name == "layer":
            return self._own_layer()
        if name == "pad type":
            return Text((self.pad_type,)) if self.kind == "Pad" else None
        if name in self.FIELDS.get(self.kind, ()):
            return Truth.MAYBE
        return None if any(name in f for f in self.FIELDS.values()) else Truth.UNREAD

    def _own_layer(self) -> Text | Truth | None:
        """The layer property: a via has none, and that of a pad on several layers is the
        side of its part."""
        if self.kind == "Via":
            return None
        if self._on_others:
            return Truth.MAYBE
        return Text(self.layer, exact_case=True)

    @property
    def _on_others(self) -> bool:
        """Whether the item is on other copper layers too."""
        return not set(self.layers) <= set(self.layer)

    @property
    def _in_part(self) -> bool:
        """Whether the item can belong to a footprint."""
        return self.kind in {"Pad", "Shape"}

    def answer(self, function: str, arguments: tuple[str, ...], other: RuleItem | None):
        """What one of KiCad's rule functions says about the item.

        Inputs:
            function: its name in lower case.
            arguments: its texts.
            other: the second item, or None when the rule is about one item.
        """
        first = arguments[0] if arguments else ""
        selector = Selector.of(function, arguments)
        if selector is not None:
            if selector in self.certain:
                return Truth.YES
            return Truth.MAYBE if selector in self.possible else Truth.NO
        if function in {"memberof", "memberofgroup"}:
            return Truth.MAYBE if self.saved else Truth.NO
        if function in {
            "hascomponentclass",
            "memberoffootprint",
            "memberofsheet",
            "memberofsheetorchildren",
        }:
            return Truth.MAYBE if self._in_part else Truth.NO
        if function == "getfield":
            return Truth.MAYBE if self._in_part else Text(("",))
        if function in {"isblindburiedvia", "isblindvia", "isburiedvia", "ismicrovia"}:
            return Truth.MAYBE if self.kind == "Via" else Truth.NO
        if function == "isplated":
            plated = self.kind == "Via" or self.pad_type == "Through-hole"
            return Truth.YES if plated else Truth.NO
        yes = {
            "existsonlayer": lambda: any(
                wildcard(first, name) for name in self.layers or self.layer
            ),
            "hasexactnetclass": lambda: self.net_class == first,
            "hasnetclass": lambda: any(
                wildcard(first, name) for name in self.net_classes
            ),
            "indiffpair": lambda: self._pair_fits(first),
            "iscoupleddiffpair": lambda: (
                other is not None and bool(self.mate) and other.net == self.mate
            ),
        }.get(function)
        return Truth.UNREAD if yes is None else Truth.YES if yes() else Truth.NO

    def _pair_fits(self, text: str) -> bool:
        """Whether the item's net is in a pair whose common name fits a text."""
        if not self.mate:
            return False
        differ = next(i for i, (a, b) in enumerate(zip(self.net, self.mate)) if a != b)
        name = self.net[:differ]
        return wildcard(text, name) or (
            name.endswith("_") and wildcard(text, name[:-1])
        )


@dataclass(frozen=True)
class Condition:
    """A part of a condition; calling it with the items A and B gives its value."""

    @property
    def parts(self) -> tuple[Condition, ...]:
        """The parts that this one joins."""
        return ()

    @property
    def unread(self) -> bool:
        """Whether a part asks what a search cannot judge."""
        return any(part.unread for part in self.parts)

    def __iter__(self) -> Iterator[Condition]:
        """Every part, this one first."""
        yield self
        for part in self.parts:
            yield from part

    def requires(self, leaf) -> bool:
        """Whether the condition holds only when a part holds that passes a test.

        Inputs:
            leaf: tells whether a comparison or a function passes.
        """
        return leaf(self)


@dataclass(frozen=True)
class Always(Condition):
    """The condition of a rule without one."""

    def __call__(self, first: RuleItem, second: RuleItem | None):
        """Hold for every item."""
        return Truth.YES


@dataclass(frozen=True)
class Unread(Condition):
    """A part in a form that is not judged, such as a calculation."""

    @property
    def unread(self) -> bool:
        """Always."""
        return True

    def __call__(self, first: RuleItem, second: RuleItem | None):
        """Leave the answer to KiCad."""
        return Truth.UNREAD


@dataclass(frozen=True)
class Literal(Condition):
    """A text, or a number with lengths in nm."""

    value: Text | float

    def __call__(self, first: RuleItem, second: RuleItem | None):
        """Give the value itself."""
        return self.value


@dataclass(frozen=True)
class Subject(Condition):
    """What a condition asks of an item, A, B or AB, or of the layer L.

    Inputs:
        item: "A", "B", "AB" or "L".
        name: a property or a function; "" for the layer.
        arguments: the texts that a function gets, or None for a property.
    """

    item: str
    name: str = ""
    arguments: tuple[str, ...] | None = None

    @property
    def field(self) -> str:
        """The property as KiCad looks it up; "" for a function or the layer."""
        return "" if self.arguments is not None else RuleItem.field_name(self.name)

    @property
    def selector(self) -> Selector | None:
        """The courtyard or area that the function asks about, if it does."""
        return Selector.of(self.name.lower(), self.arguments)

    @property
    def unread(self) -> bool:
        """Whether ``RuleItem`` has no answer for a new track."""
        track = RuleItem("Track", ("F.Cu",), "", "", ())
        return self(track, track) is Truth.UNREAD

    def __call__(self, first: RuleItem, second: RuleItem | None):
        """Look the property up, or ask the function."""
        if self.item == "L":
            return Text(first.layer, exact_case=True)
        item, other = (second, first) if self.item == "B" else (first, second)
        if self.arguments is None:
            return None if item is None else item.value(self.name)
        if item is None:
            return Truth.NO
        return item.answer(self.name.lower(), self.arguments, other)


@dataclass(frozen=True)
class Comparison(Condition):
    """Two values and the sign between them.

    Inputs:
        sign: ==, !=, <, <=, > or >=.
        left, right: the values.
    """

    sign: str
    left: Condition
    right: Condition

    ORDER: ClassVar = {
        "<": operator.lt,
        "<=": operator.le,
        ">": operator.gt,
        ">=": operator.ge,
    }

    @property
    def parts(self) -> tuple[Condition, ...]:
        """Both sides."""
        return self.left, self.right

    @property
    def saved_place(self) -> bool:
        """Whether the item has to start, end or lie at one exact coordinate, as in a rule
        that exempts one saved track."""
        return self.sign == "==" and any(
            isinstance(side, Subject) and side.field in RuleItem.PLACES
            for side in self.parts
        )

    @property
    def unread(self) -> bool:
        """Whether a side is unread; the place of a saved track says enough."""
        return not self.saved_place and super().unread

    def __call__(self, first: RuleItem, second: RuleItem | None):
        """Compare the values; new copper never is at a saved place."""
        if self.saved_place:
            sides = [s for s in self.parts if isinstance(s, Subject)]
            items = [second if side.item == "B" else first for side in sides]
            saved = all(item is not None and item.saved for item in items)
            return Truth.UNREAD if saved else Truth.NO
        left, right = self.left(first, second), self.right(first, second)
        unknown = [v for v in (left, right) if isinstance(v, Truth) and not v.certain]
        if self.sign in self.ORDER:
            if unknown:
                return min(unknown)
            if isinstance(left, NetNumber) or isinstance(right, NetNumber):
                return Truth.MAYBE
            holds = self.ORDER[self.sign](self._number(left), self._number(right))
        elif left is None or right is None:
            return Truth.NO
        elif unknown:
            return min(unknown)
        else:
            if isinstance(left, Text) and isinstance(right, Text):
                holds = left.equals(right)
            elif isinstance(left, Text) or isinstance(right, Text):
                holds = False
            elif isinstance(left, NetNumber) and isinstance(right, NetNumber):
                holds = left == right
            elif isinstance(left, NetNumber) or isinstance(right, NetNumber):
                return Truth.MAYBE
            else:
                holds = self._number(left) == self._number(right)
            holds = holds == (self.sign == "==")
        return Truth.YES if holds else Truth.NO

    @staticmethod
    def _number(value) -> float:
        """A value as a number: 1 for a true answer, 0 for text and for nothing."""
        if isinstance(value, Truth):
            return float(value is Truth.YES)
        return value if isinstance(value, (int, float)) else 0.0


@dataclass(frozen=True)
class Not(Condition):
    """The opposite of a part."""

    part: Condition

    @property
    def parts(self) -> tuple[Condition, ...]:
        """The part."""
        return (self.part,)

    def __call__(self, first: RuleItem, second: RuleItem | None):
        """Turn the answer round."""
        return ~Truth.of(self.part(first, second))

    def requires(self, leaf) -> bool:
        """A negated part says nothing about what has to hold."""
        return False


@dataclass(frozen=True)
class Joined(Condition):
    """Two parts joined by && or ||."""

    sign: str
    left: Condition
    right: Condition

    @property
    def parts(self) -> tuple[Condition, ...]:
        """Both sides."""
        return self.left, self.right

    def __call__(self, first: RuleItem, second: RuleItem | None):
        """Combine the answers."""
        pick, enough = (min, Truth.NO) if self.sign == "&&" else (max, Truth.YES)
        left = Truth.of(self.left(first, second))
        if left is enough:
            return left
        return pick(left, Truth.of(self.right(first, second)))

    def requires(self, leaf) -> bool:
        """One side is enough for &&; both have to require it for ||."""
        needed = [part.requires(leaf) for part in self.parts]
        return any(needed) if self.sign == "&&" else all(needed)


class ConditionReader:
    """Reads the text of a condition."""

    TOKEN: ClassVar = re.compile(
        r"""\s*(?:(?P<text>'(?:\\'|[^'\\]|\\(?!'))*')
        |(?P<number>\d+\.?\d*|\.\d+)\s*(?P<unit>[A-Za-z]+)?
        |(?P<name>[A-Za-z_]\w*)
        |(?P<sign>&&|\|\||[=!<>]=|[-+*/()<>!.,]))""",
        re.VERBOSE,
    )
    # nm for a length; other units keep their number, which is only ever compared.
    UNITS: ClassVar = {"mm": 1e6, "mil": 25400.0, "in": 25.4e6}
    # How tightly a sign binds, loosest first. In KiCad || binds tighter than &&.
    BINDING: ClassVar = {
        **{"&&": 1, "||": 2},
        **dict.fromkeys(("==", "!=", "<", "<=", ">", ">="), 4),
        **{"+": 6, "-": 6, "*": 7, "/": 7},
    }
    NOT_BINDING: ClassVar = 5

    def __call__(self, source: str) -> Condition:
        """Read a condition.

        Outputs:
            The condition. One that cannot be read, which includes one that KiCad cannot
            read either, comes back as ``Unread``.
        """
        try:
            tokens = self._tokens(source)
            condition = self._read(tokens, 0)
            if tokens:
                raise ValueError(f"Nothing can follow here: {tokens[0]}")
        except ValueError:
            return Unread()
        return condition

    @classmethod
    def _tokens(cls, source: str) -> list[tuple[str, object]]:
        """Split a text into (kind, value) pairs."""
        tokens, at, end = [], 0, len(source.rstrip())
        while at < end:
            match = cls.TOKEN.match(source, at)
            if match is None:
                raise ValueError(f"Not a rule expression: {source[at:]}")
            at = match.end()
            if match["text"]:
                # The only escape there is; KiCad keeps every other backslash.
                tokens.append(("text", match["text"][1:-1].replace("\\'", "'")))
            elif match["number"]:
                scale = cls.UNITS.get(match["unit"], 1.0)
                tokens.append(("number", float(match["number"]) * scale))
            else:
                kind = "name" if match["name"] else "sign"
                tokens.append((kind, match[kind]))
        return tokens

    def _read(self, tokens: list, least: int) -> Condition:
        """Read as far as the signs bind at least as tightly as asked."""
        left = self._value(tokens)
        while (
            tokens
            and tokens[0][0] == "sign"
            and self.BINDING.get(tokens[0][1], -1) >= least
        ):
            sign = tokens.pop(0)[1]
            right = self._read(tokens, self.BINDING[sign] + 1)
            if sign in {"&&", "||"}:
                left = Joined(sign, left, right)
            elif self.BINDING[sign] == self.BINDING["=="]:
                left = Comparison(sign, left, right)
            else:
                left = Unread()
        return left

    def _value(self, tokens: list) -> Condition:
        """Read a value, a property, a function, or a part in brackets."""
        kind, value = self._next(tokens)
        if kind == "text":
            return Literal(Text((value,), literal=True))
        if kind == "number":
            return Literal(value)
        if value == "!":
            return Not(self._read(tokens, self.NOT_BINDING))
        if value == "(":
            part = self._read(tokens, 0)
            self._next(tokens, ")")
            return part
        if kind == "sign":
            raise ValueError(f"No value starts with {value}")
        if tokens[:1] != [("sign", ".")]:
            if value == "L":
                return Subject("L")
            raise ValueError(f"Not an item: {value}")
        if value not in {"A", "B", "AB"}:
            raise ValueError(f"Not an item: {value}")
        self._next(tokens, ".")
        name_kind, name = self._next(tokens)
        if name_kind != "name":
            raise ValueError(f"Not a property: {name}")
        if tokens[:1] != [("sign", "(")]:
            return Subject(value, name)
        self._next(tokens, "(")
        arguments = []
        while tokens[:1] != [("sign", ")")]:
            if arguments:
                self._next(tokens, ",")
            argument_kind, argument = self._next(tokens)
            if argument_kind != "text":
                raise ValueError(f"Not a text: {argument}")
            arguments.append(argument)
        self._next(tokens, ")")
        return Subject(value, name, tuple(arguments))

    @staticmethod
    def _next(tokens: list, expected: str | None = None) -> tuple[str, object]:
        """Take the next token, which has to be the expected sign if one is named."""
        if not tokens or (expected and tokens[0] != ("sign", expected)):
            raise ValueError(f"Expected {expected or 'a value'}")
        return tokens.pop(0)


read_condition = ConditionReader()
