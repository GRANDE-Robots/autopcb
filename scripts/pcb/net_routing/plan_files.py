"""plan_files.py: write and read a planning problem and its answer as text.

Planners in other languages work on these files. ``native/README.md`` in the source
tree describes both formats.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from dataclasses import astuple, dataclass

from pcb.net_routing.congestion import GridShape
from pcb.net_routing.negotiation import Negotiation
from pcb.net_routing.tree_growth import Connection, PlanningNet


@dataclass(frozen=True)
class PlanningProblem:
    """What ``NegotiatedPlan`` plans.

    Inputs:
        shape: size and spacing of the grid.
        nets: the nets to plan.
        leave_out: whether connections that do not fit may be left out.
    """

    shape: GridShape
    nets: tuple[PlanningNet, ...]
    leave_out: bool

    # Translations between the bytes of a mask and the marks "." for free and "#".
    DRAWN = b"." + b"#" * 255
    MASK = bytes.maketrans(b".#", b"\0\1")

    def encode(self) -> bytes:
        """Write the problem.

        A number is written with as many digits as it takes to read the same one back.
        """
        columns, rows, layers, *reaches = astuple(self.shape)
        lines = [
            "problem 1",
            f"grid {columns} {rows} {layers}",
            self._line("reach", map(float, reaches)),
            f"leave_out {int(self.leave_out)}",
            f"nets {len(self.nets)}",
        ]
        parts = ["\n".join(lines).encode()]
        for net in self.nets:
            lines = [
                "",
                f"net {net.name}",
                f"via_cost {float(net.via_cost)}",
                self._line("layer_cost", map(float, net.layer_cost)),
                f"islands {len(net.islands)}",
                *(self._line("island", sorted(states)) for states in net.islands),
                "blocked ",
            ]
            parts += (
                "\n".join(lines).encode(),
                net.blocked.translate(self.DRAWN),
                b"\nvia_blocked ",
                net.via_blocked.translate(self.DRAWN),
            )
        return b"".join((*parts, b"\n"))

    @staticmethod
    def _line(word: str, values) -> str:
        """A line of a word and the values that belong to it."""
        return " ".join((word, *map(str, values)))

    @classmethod
    def decode(cls, data: bytes) -> PlanningProblem:
        """Read a problem that ``encode`` wrote."""
        lines = iter(data.split(b"\n"))

        def value() -> bytes:
            """What follows the first word of the next line."""
            return next(lines).partition(b" ")[2]

        value()
        size = map(int, value().split())
        shape = GridShape(*size, *map(float, value().split()))
        leave_out, count = value() == b"1", int(value())
        nets = []
        for _ in range(count):
            name, via_cost = value().decode(), float(value())
            layer_cost = tuple(map(float, value().split()))
            islands = tuple(
                frozenset(map(int, value().split())) for _ in range(int(value()))
            )
            blocked, via_blocked = (
                bytearray(value().translate(cls.MASK)) for _ in range(2)
            )
            nets.append(
                PlanningNet(name, blocked, via_blocked, islands, layer_cost, via_cost)
            )
        return cls(shape, tuple(nets), leave_out)


class PlanningAnswer:
    """The text of a negotiation, in which a net is its place in the problem."""

    def __init__(self, nets: tuple[PlanningNet, ...]):
        """Write or read answers to one problem.

        Inputs:
            nets: the nets of the problem.
        """
        self.names = [net.name for net in nets]

    def encode(self, result: Negotiation) -> bytes:
        """Write a negotiation. The same plan always gives the same text."""
        place = {name: index for index, name in enumerate(self.names)}
        alone = () if result.unreachable is None else (result.unreachable,)
        lines = [
            ("answer", 1),
            ("converged", int(result.converged)),
            ("out_of_time", int(result.out_of_time)),
            ("rounds", *result.shared_states),
            ("unreachable", *(place[name] for name in alone)),
            ("order", *(place[name] for name in result.order)),
            ("left_out", *(place[name] for name in result.left_out)),
            ("left_open", *(place[name] for name in result.left_open)),
        ]
        for name, links in result.connections.items():
            lines.append(("net", place[name]))
            lines += (("connection", link.island, *link.states) for link in links)
        lines += (
            ("contested", place[name], *sorted(states))
            for name, states in result.contested.items()
        )
        return "".join(" ".join(map(str, line)) + "\n" for line in lines).encode()

    def decode(self, data: bytes) -> Negotiation:
        """Read an answer."""
        found: dict[str, list[int]] = {}
        connections: dict[str, tuple[Connection, ...]] = {}
        contested = {}
        for line in data.decode().splitlines():
            word, *values = line.split()
            values = list(map(int, values))
            if word == "net":
                name = self.names[values[0]]
                connections[name] = ()
            elif word == "connection":
                island, *states = values
                connections[name] += (Connection(island, tuple(states)),)
            elif word == "contested":
                net, *states = values
                contested[self.names[net]] = frozenset(states)
            else:
                found[word] = values
        order, left_out, left_open, unreachable = (
            tuple(self.names[net] for net in found[word])
            for word in ("order", "left_out", "left_open", "unreachable")
        )
        return Negotiation(
            found["converged"] == [1],
            tuple(found["rounds"]),
            connections,
            order,
            contested,
            unreachable[0] if unreachable else None,
            left_out,
            left_open,
            found["out_of_time"] == [1],
        )
