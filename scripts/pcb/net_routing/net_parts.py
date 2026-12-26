"""net_parts.py: the parts of a net that its new connections have joined so far.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from collections.abc import Iterable, Set
from dataclasses import dataclass, replace

from pcb.net_routing.geometry import meet, touches
from pcb.net_routing.model import Net, NetPlan
from pcb.net_routing.topology import EMPTY_ROUTE, Tree
from pcb.route_optimizer import Route


@dataclass(frozen=True)
class NetParts:
    """Trees that each join some islands of a net, and all of their copper.

    Inputs:
        net: the net.
        trees: one tree for each part. Their routes have no cost.
        route: the new copper of all parts, measured together.
    """

    net: Net
    trees: tuple[Tree, ...]
    route: Route = EMPTY_ROUTE

    @classmethod
    def apart(cls, net: Net) -> NetParts:
        """A net before its first connection."""
        islands = range(len(net.islands))
        return cls(net, tuple(Tree(frozenset({i}), EMPTY_ROUTE) for i in islands))

    @classmethod
    def planned(cls, net: Net, plan: NetPlan) -> NetParts:
        """The parts that a plan of the net joins."""
        pieces = [
            *(replace(EMPTY_ROUTE, segments=(s,)) for s in plan.route.segments),
            *(replace(EMPTY_ROUTE, vias=(v,)) for v in plan.route.vias),
        ]
        trees = []
        for group in plan.parts:
            sites = [site for index in group for site in net.islands[index].sites]
            copper, met = [], [p for p in pieces if any(touches(s, p) for s in sites)]
            while met:
                pieces = [piece for piece in pieces if piece not in met]
                copper += met
                met = [p for p in pieces if any(meet(p, other) for other in met)]
            trees.append(Tree(frozenset(group), cls._together(copper)))
        return cls(net, tuple(trees), plan.route)

    @staticmethod
    def _together(routes: Iterable[Route]) -> Route:
        """The tracks and new vias of some routes, without measures."""
        routes = tuple(routes)
        return replace(
            EMPTY_ROUTE,
            segments=tuple(s for route in routes for s in route.segments),
            vias=tuple(v for route in routes for v in route.vias),
        )

    @property
    def islands(self) -> tuple[Set[int], ...]:
        """The groups of joined islands; empty when they are all joined."""
        groups = tuple(tree.connected for tree in self.trees)
        return groups if len(groups) > 1 else ()

    def of(self, island: int) -> Tree:
        """The part that an island belongs to."""
        return next(tree for tree in self.trees if island in tree.connected)

    def joined(self, start: Tree, island: int, path: Route, route: Route) -> NetParts:
        """The parts after a new connection.

        Inputs:
            start: the part it starts from.
            island: the island it leads to.
            path: its copper. Every part whose copper or access site it meets is joined
                as well.
            route: the copper of the whole net with it.
        Outputs:
            The parts. Raises RouteGeometryError when tracks cross between native
            integer coordinates.
        """
        met = [
            tree
            for tree in self.trees
            if tree is start
            or island in tree.connected
            or meet(path, tree.route)
            or any(
                touches(site, path)
                for index in tree.connected
                for site in self.net.islands[index].sites
            )
        ]
        whole = Tree(
            frozenset().union(*(tree.connected for tree in met)),
            self._together((path, *(tree.route for tree in met))),
        )
        others = tuple(tree for tree in self.trees if tree not in met)
        return NetParts(self.net, (whole, *others), route)
