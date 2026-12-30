"""board_copper.py: read the exact track and via geometry of a saved board.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from core.pcb_io import copper_width
from pcb.grid.copper import COPPER_LAYERS, Segment
from pcb.grid.points import Point


@dataclass(frozen=True, order=True)
class Trace:
    """One straight copper segment, with all lengths in nanometres.

    Inputs:
        net: Net name.
        layer: Copper layer name.
        width: Track width in nm.
        start: (x, y) of one end in nm.
        end: (x, y) of the other end in nm.
    """

    net: str
    layer: str
    width: int
    start: tuple[int, int]
    end: tuple[int, int]

    def __post_init__(self):
        """Store the endpoints in ascending order so a segment equals its reverse."""
        if self.start > self.end:
            first, last = self.end, self.start
            object.__setattr__(self, "start", first)
            object.__setattr__(self, "end", last)


@dataclass(frozen=True, order=True)
class Via:
    """One through via, with all lengths in nanometres.

    Inputs:
        net: Net name.
        at: (x, y) of the centre in nm.
        size: Pad diameter in nm.
        drill: Drill diameter in nm.
    """

    net: str
    at: tuple[int, int]
    size: int
    drill: int


@dataclass(frozen=True)
class FixedCopper:
    """Copper that routing only compares: an arc, or a via other than a plain through via.

    Inputs:
        net: Net name.
        shape: Everything that identifies the item, with all lengths in nanometres.
    """

    net: str
    shape: tuple


class TraceShape:
    """Pure geometry of single traces: direction class, routing-library segment and
    overlap.
    """

    @staticmethod
    def octilinear(trace: Trace) -> bool:
        """Whether a trace has nonzero length and runs horizontally, vertically or at 45
        degrees.
        """
        dx = abs(trace.end[0] - trace.start[0])
        dy = abs(trace.end[1] - trace.start[1])
        return bool(dx or dy) and (not dx or not dy or dx == dy)

    @staticmethod
    def segment(trace: Trace) -> Segment:
        """The routing-library segment of a trace."""
        return Segment(Point(*trace.start), Point(*trace.end), trace.layer)

    @staticmethod
    def collinear_overlap(first: Trace, second: Trace) -> bool:
        """Identify positive-length overlap, while allowing a shared endpoint."""
        if first.net != second.net or first.layer != second.layer:
            return False
        dx = first.end[0] - first.start[0]
        dy = first.end[1] - first.start[1]
        if not (dx or dy):
            return False
        for point in (second.start, second.end):
            if dx * (point[1] - first.start[1]) != dy * (point[0] - first.start[0]):
                return False
        axis = 0 if abs(dx) >= abs(dy) else 1
        low = max(
            min(first.start[axis], first.end[axis]),
            min(second.start[axis], second.end[axis]),
        )
        high = min(
            max(first.start[axis], first.end[axis]),
            max(second.start[axis], second.end[axis]),
        )
        return low < high


class CopperReader:
    """Reads exact trace and via geometry from a saved board."""

    def __call__(
        self, board_path: Path, *, compare: bool = False
    ) -> list[Trace | Via | FixedCopper]:
        """Read exact nanometre geometry.

        Inputs:
            board_path: Board file.
            compare: Whether the copper is only compared, so that arcs and special vias
                can be returned as FixedCopper.
        Outputs:
            Every track, arc and via that has a net. Raises ValueError for an arc or a
            special via unless compare is set, and when KiCad cannot read the board.
        """
        import pcbnew

        board = pcbnew.LoadBoard(str(board_path))
        if board is None:
            raise ValueError(f"KiCad could not read {board_path}")
        layer_ids = {name: board.GetLayerID(name) for name in COPPER_LAYERS}
        result = []
        for item in board.GetTracks():
            net = item.GetNetname()
            if not net:
                continue
            if isinstance(item, pcbnew.PCB_VIA):
                layers = tuple(
                    name for name, number in layer_ids.items() if item.IsOnLayer(number)
                )
                widths = {
                    int(copper_width(item, layer=layer_ids[name])) for name in layers
                }
                if (
                    item.GetViaType() != pcbnew.VIATYPE_THROUGH
                    or layers != COPPER_LAYERS
                    or len(widths) != 1
                ):
                    if not compare:
                        raise ValueError(
                            "The board contains a special via, which can only be compared"
                        )
                    result.append(CopperReader.fixed_via(item, net))
                    continue
                point = item.GetPosition()
                result.append(
                    Via(
                        net,
                        (int(point.x), int(point.y)),
                        widths.pop(),
                        int(item.GetDrillValue()),
                    )
                )
            elif isinstance(item, pcbnew.PCB_ARC):
                if not compare:
                    raise ValueError(
                        "The board contains an arc track, which can only be compared"
                    )
                points = (item.GetStart(), item.GetMid(), item.GetEnd())
                shape = (
                    item.GetLayer(),
                    int(copper_width(item)),
                    *((int(point.x), int(point.y)) for point in points),
                )
                result.append(FixedCopper(net, shape))
            else:
                a, b = item.GetStart(), item.GetEnd()
                result.append(
                    Trace(
                        net,
                        board.GetStandardLayerName(item.GetLayer()),
                        int(copper_width(item)),
                        (int(a.x), int(a.y)),
                        (int(b.x), int(b.y)),
                    )
                )
        return result

    @staticmethod
    def fixed_via(via, net: str) -> FixedCopper:
        """Identify a via by its kind, position, layers, diameters and drill."""
        layers = via.GetLayerSet().CuStack()
        point = via.GetPosition()
        shape = (
            via.GetViaType(),
            (int(point.x), int(point.y)),
            tuple((layer, int(copper_width(via, layer=layer))) for layer in layers),
            int(via.GetDrillValue()),
        )
        return FixedCopper(net, shape)


read_copper = CopperReader()
