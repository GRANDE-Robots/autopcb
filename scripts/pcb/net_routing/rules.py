"""rules.py: the track widths and clearances that KiCad's net classes and custom rules
give each net.

A search has to know them before it draws. This file reads the ``track_width``,
``clearance`` and ``diff_pair_gap`` rules of a board as KiCad 10 does. The other rules, and
those that ask what a search cannot know, are left to KiCad's own check, which every result
has to pass.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from copy import copy
from dataclasses import dataclass, replace
from functools import cached_property
from pathlib import Path
from typing import ClassVar

from core.kicad_sexpr import Form, parse
from core.pcb_io import enabled_copper_layers, joined_net_classes, net_classes
from pcb.net_routing.rule_conditions import (
    Always,
    Comparison,
    Condition,
    Literal,
    RuleItem,
    Selector,
    Subject,
    Text,
    Truth,
    read_condition,
    wildcard,
)
from pcb.net_routing.rule_regions import RegionIndex, read_regions
from pcb.grid.copper import COPPER_LAYERS, Segment
from pcb.grid.obstacle import Obstacle
from pcb.grid.points import Point


@dataclass(frozen=True)
class DimensionRule:
    """One dimension that a custom rule sets.

    Inputs:
        name: rule name.
        kind: track_width, clearance or diff_pair_gap.
        condition: when the rule applies.
        layers: copper layers it applies to.
        minimum, preferred, maximum: the bounds in nm; None for one that is not set.
        unread: whether a bound was left out because it is not a plain length.
    """

    name: str
    kind: str
    condition: Condition
    layers: frozenset[str]
    minimum: int | None = None
    preferred: int | None = None
    maximum: int | None = None
    unread: bool = False

    CHOSEN_FIELDS: ClassVar = frozenset({"net class", "netclass", "netname"})
    CHOSEN_FUNCTIONS: ClassVar = frozenset(
        {"hasexactnetclass", "hasnetclass", "indiffpair"}
    )

    def matches(self, first: RuleItem, second: RuleItem | None = None) -> Truth:
        """Judge whether the rule applies to an item, or to two in either order."""
        if first.layer[0] not in self.layers:
            return Truth.NO
        truth = Truth.of(self.condition(first, second))
        if second is not None:
            truth = max(truth, Truth.of(self.condition(second, first)))
        return truth

    @cached_property
    def selectors(self) -> frozenset[Selector]:
        """The courtyards and areas that the condition asks about."""
        return frozenset(
            part.selector for part in self.condition if isinstance(part, Subject)
        ) - {None}

    @cached_property
    def names_net(self) -> bool:
        """Whether the rule can apply only to nets that it names in full."""
        return self.condition.requires(
            lambda part: self._compares(part, {"netname"}, exact=True)
        )

    @cached_property
    def selective(self) -> bool:
        """Whether the rule can apply only to certain nets, classes or pairs, or near
        certain parts or areas."""
        return self.condition.requires(
            lambda part: (
                self._compares(part, self.CHOSEN_FIELDS)
                or (
                    isinstance(part, Subject)
                    and (
                        part.selector is not None
                        or part.name.lower() in self.CHOSEN_FUNCTIONS
                    )
                )
            )
        )

    @staticmethod
    def _compares(part: Condition, fields, *, exact: bool = False) -> bool:
        """Whether a part asks that one of some properties equals a text.

        Inputs:
            part: a part of a condition.
            fields: names of properties as KiCad looks them up.
            exact: whether a text with wildcards does not count.
        """
        if not isinstance(part, Comparison) or part.sign != "==":
            return False
        return any(
            isinstance(subject, Subject)
            and subject.field in fields
            and isinstance(text, Literal)
            and isinstance(text.value, Text)
            and not (exact and set("*?") & set(text.value.names[0]))
            for subject, text in (part.parts, part.parts[::-1])
        )


class RuleReader:
    """Reads the dimension rules of a KiCad rules file."""

    KINDS: ClassVar = ("track_width", "clearance", "hole_clearance", "diff_pair_gap")
    BOUNDS: ClassVar = {"min": "minimum", "opt": "preferred", "max": "maximum"}

    def __call__(
        self,
        path: Path,
        layer_names: dict[str, tuple[str, ...]] | None = None,
        expand=str,
    ) -> tuple[DimensionRule, ...]:
        """Read the dimension rules of a rules file that KiCad can read.

        Inputs:
            path: .kicad_dru file; a missing file gives no rules.
            layer_names: names of each copper layer, KiCad's own first; only those when
                None.
            expand: puts the project's text variables into a text.
        Outputs:
            The rules, last one first because KiCad lets the last matching rule win. A
            rule that is only to be ignored is left out.
        """
        if not path.is_file():
            return ()
        # In KiCad a comment is a whole line.
        source = re.sub(
            r"(?m)^[ \t]*#.*$",
            "",
            expand(path.read_text(encoding="utf-8-sig", errors="replace")),
        )
        document = parse("(rules\n" + source + "\n)")
        names = layer_names or {layer: (layer,) for layer in COPPER_LAYERS}
        result = []
        for form in document.children("rule"):
            if self._last(form, "severity") == "ignore":
                continue
            text = self._last(form, "condition")
            condition = read_condition(text) if text.strip() else Always()
            layers = self._layers(form, names)
            result += (
                DimensionRule(
                    form.atoms()[1].value,
                    constraint.atoms()[1].value,
                    condition,
                    layers,
                    **self._bounds(constraint),
                )
                for constraint in form.children("constraint")
                if constraint.atoms()[1].value in self.KINDS
            )
        return tuple(reversed(result))

    @staticmethod
    def _last(rule: Form, clause: str) -> str:
        """The text of a rule's last clause of a kind, which replaces those before it; ""
        when there is none."""
        return "".join(form.atoms()[1].value for form in rule.children(clause)[-1:])

    @staticmethod
    def _layers(rule: Form, names: dict[str, tuple[str, ...]]) -> frozenset[str]:
        """The copper layers that a rule applies to; none for a rule about other
        layers."""
        clause = rule.children("layer")
        if not clause:
            return frozenset(names)
        outer = {"F.Cu", "B.Cu"}
        atom = clause[-1].atoms()[1]
        text = atom.value
        # In quotes these words are the names of layers.
        if text in {"outer", "inner"} and atom.end - atom.start == len(text):
            return frozenset(n for n in names if (n in outer) == (text == "outer"))
        return frozenset(
            layer
            for layer, called in names.items()
            if any(wildcard(text, name) for name in called)
        )

    def _bounds(self, constraint: Form) -> dict:
        """The bounds of a constraint in nm, and whether one of them is unread."""
        bounds = {}
        for form in constraint.children():
            if form.name in self.BOUNDS:
                text = " ".join(atom.value for atom in form.atoms()[1:])
                value = getattr(read_condition(text), "value", None)
                if isinstance(value, float):
                    bounds[self.BOUNDS[form.name]] = round(value)
                else:
                    bounds["unread"] = True
        return bounds


read_rules = RuleReader()


class RoutingRules:
    """Native net-class defaults plus the custom dimension rules of a board."""

    def __init__(
        self,
        rules,
        regions,
        classes,
        assignments,
        minimum_width,
        minimum_clearance,
        *,
        mates=None,
        members=None,
        layer_names=None,
        hole_clearance=0,
    ):
        """Hold the custom rules, regions and net classes of a board.

        Inputs:
            rules: the dimension rules, last one first.
            regions: courtyards and areas that the rules can ask about.
            classes: (track width, clearance) in nm by net class name.
            assignments: net class name by net name.
            minimum_width: board minimum track width, in nm.
            minimum_clearance: board minimum clearance, in nm.
            mates: the other net of each net that KiCad pairs by name.
            members: the classes that a net's class joins, by net name; the class alone
                for a net that is left out.
            layer_names: as for ``RuleReader``.
            hole_clearance: board clearance from a hole to copper, in nm.
        """
        self.rules, self.regions = tuple(rules), tuple(regions)
        self.classes, self.assignments = classes, assignments
        self.minimum_width, self.minimum_clearance = minimum_width, minimum_clearance
        self.mates, self.members = mates or {}, members or {}
        self.layer_names = layer_names or {layer: (layer,) for layer in COPPER_LAYERS}
        self.hole_clearance = hole_clearance
        self.selectors = frozenset(s for rule in self.rules for s in rule.selectors)
        self._obstacles = {}

    @classmethod
    def from_board(cls, board, rules_path: Path):
        """Read the rules of a native board.

        Inputs:
            board: native board.
            rules_path: the board's .kicad_dru file.
        """
        import pcbnew

        layer_names = {
            layer: tuple(
                dict.fromkeys((layer, str(board.GetLayerName(board.GetLayerID(layer)))))
            )
            for layer in enabled_copper_layers(board)
        }
        project = board.GetProject()
        rules = read_rules(
            rules_path, layer_names, lambda text: pcbnew.ExpandTextVars(text, project)
        )
        nets = {str(name): net for name, net in board.GetNetsByName().items()}
        mates = {name: board.DpCoupledNet(net) for name, net in nets.items() if name}
        design = board.GetDesignSettings()
        return cls(
            rules,
            read_regions(board, frozenset(s for r in rules for s in r.selectors)),
            {
                name: (value.GetTrackWidth(), value.GetClearance())
                for name, value in net_classes(board).items()
            },
            {name: str(net.GetNetClassName()) for name, net in nets.items() if name},
            design.m_TrackMinWidth,
            design.m_MinClearance,
            mates={
                name: str(mate.GetNetname()) for name, mate in mates.items() if mate
            },
            members={
                name: tuple(joined_net_classes(net)) for name, net in nets.items()
            },
            layer_names=layer_names,
            hole_clearance=design.m_HoleClearance,
        )

    @cached_property
    def index(self) -> RegionIndex:
        """The regions, sorted by where they are."""
        return RegionIndex(self.regions, self.selectors)

    @property
    def unread(self) -> tuple[str, ...]:
        """The names of the rules that a search leaves to KiCad's check, at least in part,
        in the order of the file."""
        return tuple(
            dict.fromkeys(
                rule.name
                for rule in reversed(self.rules)
                if rule.unread or rule.condition.unread
            )
        )

    def track(
        self,
        net: str,
        layer: str,
        certain: frozenset[Selector] = frozenset(),
        possible: frozenset[Selector] = frozenset(),
    ) -> RuleItem:
        """Describe a new track of a net on a layer.

        Inputs:
            net: net name.
            layer: copper layer.
            certain: selectors of the regions that it surely meets.
            possible: selectors of those that it can meet.
        """
        return RuleItem(
            "Track",
            self.layer_names.get(layer, (layer,)),
            net,
            *self.class_of(net),
            self.mates.get(net, ""),
            certain,
            possible,
        )

    def via(
        self, net: str, layer: str, possible: frozenset[Selector] = frozenset()
    ) -> RuleItem:
        """Describe a new through via of a net, as it is judged on a layer.

        Inputs:
            net, layer, possible: as for ``track``.
        """
        every = tuple(name for called in self.layer_names.values() for name in called)
        item = self.track(net, layer, possible=possible)
        return replace(item, kind="Via", layers=every)

    def class_of(self, net: str) -> tuple[str, tuple[str, ...]]:
        """The effective net class of a net, and the classes that it joins."""
        joined = self.assignments.get(net, "Default")
        return joined, self.members.get(net, (joined,))

    def choices(
        self, kind: str, bound: str, first: RuleItem, second: RuleItem | None = None
    ) -> tuple[DimensionRule | None, ...]:
        """List the rules that can set a bound.

        Inputs:
            kind: track_width, clearance, hole_clearance or diff_pair_gap.
            bound: minimum, preferred or maximum.
            first, second: the items; None for a dimension of one item.
        Outputs:
            The last rule that surely applies and sets the bound, or None for the
            default; and before it the later ones that may apply.
        """
        found = []
        for rule in self.rules:
            if rule.kind == kind and getattr(rule, bound) is not None:
                truth = rule.matches(first, second)
                if truth >= Truth.MAYBE:
                    found.append(rule)
                if truth is Truth.YES:
                    return tuple(found)
        return (*found, None)

    def pair_size(
        self, nets: tuple[str, str], layer: str, width: int, gap: int, between: int
    ) -> tuple[int, int, int]:
        """The dimensions, in nm, that the rules give a pair on a layer.

        Inputs:
            nets: the two nets.
            layer: copper layer.
            width, gap: track width and gap that the net classes ask for, in nm.
            between: clearance between the nets without a custom rule, in nm.
        Outputs:
            The preferred track width and gap of the rules, or those of the net classes,
            within the limits of the rules, and the clearance between the nets. The gap is
            no less than that clearance. Rules about courtyards and areas do not count; a
            rule that may apply counts where it asks for more.
        """
        first, second = (self.track(net, layer) for net in nets)
        width = max(
            self._within("track_width", width, self.minimum_width, item)
            for item in (first, second)
        )
        gap = self._within("diff_pair_gap", gap, self.minimum_clearance, first, second)
        between = max(
            rule.minimum if rule is not None and rule.minimum else between
            for rule in self.choices("clearance", "minimum", first, second)
        )
        return width, max(gap, between), between

    def widest_gap(self, nets: tuple[str, str]) -> int | None:
        """The largest gap in nm that the rules allow a pair on both outer layers, or None
        for any, as for nets that KiCad does not pair by name.

        A rule for a courtyard or an area counts everywhere where it allows more.
        """
        if self.mates.get(nets[0]) != nets[1]:
            return None
        layers = [
            self.choices(
                "diff_pair_gap",
                "maximum",
                *(self.track(net, layer, possible=self.selectors) for net in nets),
            )
            for layer in ("F.Cu", "B.Cu")
        ]
        return min(
            (
                max(rule.maximum for rule in found)
                for found in layers
                if None not in found
            ),
            default=None,
        )

    def pair_clearance(
        self, nets: tuple[str, str], kinds: tuple[str, str], between: int
    ) -> int:
        """The largest clearance, in nm, that the rules can ask for between new copper of
        the two nets of a pair on the outer layers.

        Inputs:
            nets: the two nets.
            kinds: "Track" or "Via" for the copper of the one and of the other.
            between: clearance between the nets without a custom rule, in nm.
        """
        make = {"Track": self.track, "Via": self.via}
        return max(
            between if rule is None or not rule.minimum else rule.minimum
            for layer in ("F.Cu", "B.Cu")
            for pair in (nets, nets[::-1])
            for rule in self.choices(
                "clearance",
                "minimum",
                *(make[kind](net, layer) for kind, net in zip(kinds, pair)),
            )
        )

    def _within(self, kind: str, value: int, least: int, *items: RuleItem) -> int:
        """Replace a value by the preferred one of the rules and keep it within their
        limits, where ``least`` is the lower limit of the board; all in nm."""
        preferred, maxima, minima = (
            [
                default if rule is None else getattr(rule, bound)
                for rule in self.choices(kind, bound, *items)
            ]
            for bound, default in (
                ("preferred", value),
                ("maximum", 10**12),
                ("minimum", least),
            )
        )
        return max(*minima, min(*maxima, max(preferred)))

    def of_obstacle(
        self, obstacle: Obstacle, layer: str
    ) -> tuple[frozenset[Selector], frozenset[Selector]]:
        """The selectors of the regions that an obstacle surely meets on a layer, and of
        those that it can meet."""
        if not self.index:
            return frozenset(), frozenset()
        # The entry holds the obstacle, so no other one can get its identity.
        _, found = self._obstacles.setdefault(id(obstacle), (obstacle, {}))
        if layer not in found:
            found[layer] = self.index.of_obstacle(obstacle, layer)
        return found[layer]

    def profile(
        self,
        net: str,
        width: int,
        clearance: int,
        *,
        width_floor: int = 0,
        clearance_floor: int = 0,
        mate: tuple[str, int] | None = None,
    ):
        """Build the dimension profile of one net.

        Inputs:
            net: net name.
            width: default track width in nm.
            clearance: default clearance in nm.
            width_floor: hard minimum track width in nm.
            clearance_floor: hard minimum clearance in nm.
            mate: the other net of a coupled pair and the clearance in nm that KiCad
                allows between them. The tracks of a pair are as wide as asked, also
                when the net class has wider ones.
        Outputs:
            The RoutingProfile. Raises ValueError when the net's effective net class
            is not available.
        """
        name = self.assignments.get(net, "Default")
        if name not in self.classes:
            raise ValueError(
                f"{net}: native effective net class {name!r} is not available"
            )
        return RoutingProfile(
            self, net, name, width, clearance, width_floor, clearance_floor, mate
        )


class RoutingProfile:
    """The track widths and clearances one net must use, from board defaults and custom
    rules."""

    # How far beyond its copper a track is cut at a region. The grid often has a place
    # where the copper just touches the region: the piece from there is not too short.
    MARGIN: ClassVar = 20_000
    CLEARANCES: ClassVar = {"clearance", "hole_clearance"}
    UNPLATED: ClassVar = "NPTH, mechanical"
    KINDS: ClassVar = {
        **{"pad": "Pad", "via": "Via", "copper": "Track"},
        **{"shape": "Shape", "keepout": "Keepout"},
    }

    def __init__(
        self,
        source,
        net,
        net_class,
        width,
        clearance,
        width_floor,
        clearance_floor,
        mate=None,
    ):
        """Resolve the widths and clearances of one net.

        Inputs:
            source: the RoutingRules.
            net: net name.
            net_class: effective net class name.
            width: default track width in nm.
            clearance: default clearance in nm.
            width_floor: hard minimum track width in nm.
            clearance_floor: hard minimum clearance in nm.
            mate: as for ``RoutingRules.profile``.
        """
        self.source, self.net, self.net_class = source, net, net_class
        self.width, self.clearance = width, clearance
        self.mate = mate
        # KiCad uses Board Setup dimensions as defaults; a matching custom
        # rule can override them. Explicit caller floors (for example, a
        # qualified electrical limit) remain hard constraints everywhere.
        # width_at/clearance_at retain board defaults outside proven overrides.
        self.width_floor = max(1, width_floor)
        self.clearance_floor = max(0, clearance_floor)
        self._default_width = max(
            width,
            0 if mate else source.classes[net_class][0],
            self.width_floor,
            source.minimum_width,
        )
        self._widths, self._clearances = {}, {}
        self._ranges, self._minimum_clearances = {}, {}
        self._last_track = None
        self._ruled = any(rule.kind in self.CLEARANCES for rule in source.rules)
        # Regions that the rest of a track may meet, though the part at hand does not.
        self._elsewhere = frozenset()
        ranges = [self._range(layer) for layer in source.layer_names]
        self.minimum_width = min(narrowest for narrowest, _ in ranges)
        self.maximum_width = max(widest for _, widest in ranges)
        asked = [
            rule.minimum
            for rule in source.rules
            if rule.kind == "clearance" and rule.minimum
        ]
        self.minimum_clearance = max(self.clearance_floor, min((clearance, *asked)))
        self.maximum_clearance = max(
            clearance,
            self.clearance_floor,
            source.minimum_clearance,
            *(v[1] for v in source.classes.values()),
            *(
                rule.minimum
                for rule in source.rules
                if rule.kind in self.CLEARANCES and rule.minimum
            ),
        )

    @cached_property
    def anywhere(self) -> RoutingProfile | None:
        """This profile with the clearances that a part of a track needs wherever the rest
        of the track lies.

        KiCad asks the rules about a whole track, also about its parts outside a region
        that it touches. None when no clearance depends on a region.
        """
        if not self.source.index or not any(
            rule.kind in self.CLEARANCES and rule.selectors
            for rule in self.source.rules
        ):
            return None
        profile = copy(self)
        profile._elsewhere = self.source.selectors
        profile._clearances, profile._last_track = {}, None
        return profile

    def width_at(self, segment: Segment) -> int:
        """Width, in nm, of a track that is not cut into pieces.

        Outputs:
            The largest width any possibly matching rule requires, or the net default,
            but no more than any of them allows. Raises ValueError when a rule allows no
            track as wide as the net needs.
        """
        certain, possible = self._met(segment, self.minimum_width)
        key = segment.layer, certain, possible
        if key not in self._widths:
            item = self.source.track(self.net, segment.layer, certain, possible)
            limits = self.source.choices("track_width", "maximum", item)
            if None not in limits:
                limit = max(limits, key=lambda rule: rule.maximum)
                if limit.maximum < self.width_floor:
                    raise ValueError(
                        f"{self.net}: width conflicts with saved rule {limit.name!r}"
                    )
            self._widths[key] = max(
                self.width_floor,
                min(
                    (
                        self._width_range(item)[1],
                        *(rule.maximum for rule in limits if rule is not None),
                    )
                ),
            )
        return self._widths[key]

    def _width_range(self, item: RuleItem) -> tuple[int, int]:
        """The least and the greatest width, in nm, that a track can need.

        A preferred width replaces the default, but one for every net does not make a
        track narrower than its net class asks for. A minimum only makes a track wider,
        except that a rule for a named net, or for a courtyard or area the track is in,
        gives the width itself: it is how a designer allows a narrow piece of track.
        """
        minima, preferred, maxima = (
            self.source.choices("track_width", bound, item)
            for bound in ("minimum", "preferred", "maximum")
        )
        elsewhere = self.source.track(self.net, item.layer[0])
        widths = []
        for wanted in preferred:
            width = self._default_width
            if wanted is not None:
                width = max(wanted.preferred, 0 if wanted.selective else width)
            for least in minima:
                if least is None:
                    widths.append(max(width, self.source.minimum_width))
                elif wanted is None and (
                    least.names_net or least.matches(elsewhere) is not Truth.YES
                ):
                    widths.append(least.minimum)
                else:
                    widths.append(max(width, least.minimum))
        limits = [max(widths) if rule is None else rule.maximum for rule in maxima]
        return (
            max(self.width_floor, min(*widths, *limits)),
            max(self.width_floor, min(max(widths), max(limits))),
        )

    def _range(self, layer: str) -> tuple[int, int]:
        """The least and the greatest width, in nm, of a track anywhere on a layer."""
        if layer not in self._ranges:
            anywhere = self.source.track(
                self.net, layer, possible=self.source.selectors
            )
            self._ranges[layer] = self._width_range(anywhere)
        return self._ranges[layer]

    def minimum_width_for(self, layer: str) -> int:
        """Lower-bound any permitted width for this net and copper layer."""
        return self._range(layer)[0]

    def _default_clearance(self, other: str) -> int:
        """Clearance, in nm, to another net that no custom rule names."""
        if self.mate and other == self.mate[0]:
            return max(self.mate[1], self.clearance_floor)
        return max(
            self.clearance,
            self.source.classes[self.net_class][1],
            self.source.classes.get(
                self.source.assignments.get(other, "Default"), (0, 0)
            )[1],
            self.clearance_floor,
            self.source.minimum_clearance,
        )

    def _class_clearance(self, obstacle: Obstacle) -> int:
        """Clearance, in nm, to an obstacle that no custom rule names."""
        if obstacle.own_clearance:
            return max(self.clearance_floor, obstacle.own_clearance)
        return self._default_clearance(obstacle.net)

    @staticmethod
    def _asker(obstacle: Obstacle) -> tuple:
        """What the clearance to an obstacle depends on, apart from its place."""
        return (
            *(obstacle.net, obstacle.kind, obstacle.pad_type, obstacle.layers),
            obstacle.own_clearance,
        )

    def _clearances_to(
        self, item: RuleItem, obstacle: Obstacle, facts
    ) -> tuple[int, ...]:
        """The clearances, in nm, that the rules can ask for between new copper and an
        obstacle.

        Beside an unplated hole the rules for the clearance of holes count too. A
        clearance that a pad or its part sets itself counts in place of them all.

        Inputs:
            item: the new track or via.
            obstacle: the obstacle.
            facts: selectors of the regions it surely meets, and of those it can meet.
        """
        default = self._class_clearance(obstacle)
        if obstacle.own_clearance:
            return (default,)
        names = self.source.layer_names
        other = RuleItem(
            self.KINDS[obstacle.kind],
            item.layer,
            obstacle.net,
            *self.source.class_of(obstacle.net),
            self.source.mates.get(obstacle.net, ""),
            *facts,
            saved=True,
            layers=tuple(n for on in obstacle.layers for n in names.get(on, (on,))),
            pad_type=obstacle.pad_type,
        )
        found = tuple(
            max(self.clearance_floor, rule.minimum)
            if rule is not None and rule.minimum
            else default
            for rule in self.source.choices("clearance", "minimum", item, other)
        )
        if obstacle.pad_type != self.UNPLATED:
            return found
        return tuple(
            max(clearance, rule.minimum if rule is not None else 0)
            for clearance in found
            for rule in self.source.choices("hole_clearance", "minimum", item, other)
        )

    def clearance_beside(
        self,
        obstacle: Obstacle,
        layers: Iterable[str],
        size: int,
        *,
        via: bool = False,
    ) -> int:
        """Clearance, in nm, that is enough for a new track or via anywhere beside an
        obstacle.

        Inputs:
            obstacle: the obstacle.
            layers: copper layers of the new copper; without one that the obstacle is
                on, the clearance is 0.
            size: width of the track or diameter of the via, in nm.
            via: whether the new copper is a via instead of a track.
        """
        shared = tuple(layer for layer in obstacle.layers if layer in layers)
        if not self._ruled:
            return self._class_clearance(obstacle) if shared else 0
        facts = ((frozenset(), (frozenset(), frozenset())),) * len(shared)
        if self.anywhere is not None:
            index, every = self.source.index, self.source.layer_names
            reach = size + self.maximum_clearance
            facts = tuple(
                (
                    index.beside(obstacle, every if via else (layer,), reach),
                    self.source.of_obstacle(obstacle, layer),
                )
                for layer in shared
            )
        key = via, shared, self._asker(obstacle), facts
        if key not in self._clearances:
            clearances = [0]
            for layer, (possible, fact) in zip(shared, facts):
                item = (self.source.via if via else self.source.track)(
                    self.net, layer, possible=possible
                )
                clearances += self._clearances_to(item, obstacle, fact)
            self._clearances[key] = max(clearances)
        return self._clearances[key]

    def via_clearance(self, obstacle: Obstacle, size: int, drill: int) -> int:
        """Clearance, in nm, from the edge of a new through via to an obstacle.

        Inputs:
            obstacle: the obstacle.
            size, drill: diameters of the via and its hole in nm.
        Outputs:
            What the rules ask for, but enough for the board's clearance from the hole.
        """
        return max(
            self.clearance_beside(obstacle, obstacle.layers, size, via=True),
            self.source.hole_clearance - (size - drill) // 2,
        )

    def minimum_clearance_for(self, layer: str, obstacle: Obstacle) -> int:
        """Lower-bound the clearance to an obstacle over every place of the track."""
        facts = self.source.of_obstacle(obstacle, layer)
        key = layer, self._asker(obstacle), facts
        if key not in self._minimum_clearances:
            anywhere = self.source.track(
                self.net, layer, possible=self.source.selectors
            )
            self._minimum_clearances[key] = min(
                self._clearances_to(anywhere, obstacle, facts)
            )
        return self._minimum_clearances[key]

    def _met(
        self, segment: Segment, width: int
    ) -> tuple[frozenset[Selector], frozenset[Selector]]:
        """The selectors of the regions that a track of a width in nm surely meets, and of
        those within the distance at which ``pieces`` cuts it."""
        index = self.source.index
        if not index:
            return frozenset(), frozenset()
        certain = index.meeting(segment, max(0, width // 2 - 2), sure=True)
        reach = max(width, self.maximum_width) // 2 + self.MARGIN
        return certain, certain | index.meeting(segment, reach)

    def clearance_at(
        self, segment: Segment, obstacle: Obstacle, *, width: int | None = None
    ) -> int:
        """Clearance, in nm, a segment must keep from an obstacle.

        Inputs:
            segment: the track segment.
            obstacle: the obstacle it must clear.
            width: track width in nm; defaults to width_at(segment).
        Outputs:
            The largest clearance that any possibly matching rule or the net class
            defaults require.
        """
        track = segment, self.width_at(segment) if width is None else width
        if self._last_track is None or self._last_track[0] != track:
            certain, possible = self._met(*track)
            self._last_track = track, (certain, possible | self._elsewhere)
        certain, possible = self._last_track[1]
        facts = self.source.of_obstacle(obstacle, segment.layer)
        key = segment.layer, certain, possible, self._asker(obstacle), facts
        if key not in self._clearances:
            item = self.source.track(self.net, segment.layer, certain, possible)
            self._clearances[key] = max(self._clearances_to(item, obstacle, facts))
        return self._clearances[key]

    def pieces(self, segment: Segment) -> tuple[tuple[Segment, int], ...]:
        """Cut a track where another width begins.

        KiCad asks the rules about a whole track and its round ends. So a track is cut
        where its copper is clear of a region, and the width that it needs in the region
        is not asked of the rest.

        Outputs:
            The pieces with their widths in nm.
        """
        dx, dy = segment.end.x - segment.start.x, segment.end.y - segment.start.y
        length = max(abs(dx), abs(dy))
        if not length or (dx and dy and abs(dx) != abs(dy)):
            raise ValueError("Rule-aware tracks must be nonzero and exactly octilinear")
        reach = self.maximum_width // 2 + self.MARGIN + 2
        ordered = sorted({0, length} | self.source.index.cuts(segment, reach))
        result = []
        for first, last in zip(ordered, ordered[1:]):
            a = Point(
                segment.start.x + first * dx // length,
                segment.start.y + first * dy // length,
            )
            b = Point(
                segment.start.x + last * dx // length,
                segment.start.y + last * dy // length,
            )
            piece = Segment(a, b, segment.layer)
            width = self.width_at(piece)
            if result and result[-1][1] == width:
                result[-1] = (Segment(result[-1][0].start, b, segment.layer), width)
            else:
                result.append((piece, width))
        return tuple(result)
