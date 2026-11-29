"""board_cuts.py: build the cut count of a KiCad board and report its certificate.

Every approximation errs toward a weaker bound: a cell counts as free for a net when the
net could put a track centre within a step of it, pad boxes are grown by a cell, the
track spacing is the smallest any pair of nets could need, and nets that own a
zone are left out because a zone can join their pads without a track.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from pcb.cut_certificate import Box, CutCertificate, CutProblem
from pcb.route_optimizer import mm
from pcb.routability import GridModel


class BoardCuts:
    """The cut certificate of a board with its parts in place."""

    def __init__(self, board, *, policy=None, critical_nets=(), step=mm(0.1)):
        """Read the board into a grid model.

        Inputs:
            board: Loaded KiCad board.
            policy: Routing policy, or None. Its route layers, widths, clearances
                and exclude_nets apply.
            critical_nets: Nets whose reference corridors count as obstacles.
            step: Smallest grid pitch in nanometres.
        """
        self.board, self.policy = board, policy or {}
        self.model = GridModel(
            board, policy=policy, critical_nets=critical_nets, step=step
        )

    def nets(self) -> list[str]:
        """Sorted nets the count can judge.

        A net is judged when it has more than one pad and a net class, owns no zone
        and is not in the policy's exclude_nets.
        """
        zoned = {str(zone.GetNetname()) for zone in self.board.Zones()}
        skipped = zoned | set(self.policy.get("exclude_nets", []))
        counts = {}
        for pad in self.board.GetPads():
            name = str(pad.GetNetname())
            if name and not name.startswith("unconnected-") and name not in skipped:
                counts[name] = counts.get(name, 0) + 1
        judged = []
        for name in sorted(n for n, count in counts.items() if count > 1):
            try:
                self.model.rules(name)
            except ValueError:
                continue
            judged.append(name)
        return judged

    def problem(self) -> CutProblem:
        """The board as a cut problem on a grid anchored at the outline's corner."""
        model, nets = self.model, self.nets()
        step, (left, top, right, bottom) = model.step, model.outline
        nx, ny = (right - left) // step + 1, (bottom - top) // step + 1
        routers = {net: model.router(net) for net in nets}
        rules = [model.rules(net) for net in nets]

        def free(net: str, layer: int, x: int, y: int) -> bool:
            """Whether the net may centre a track within a step of the cell."""
            router, name = routers[net], model.layers[layer]
            column = (left + x * step - router.lower.x) // step
            row = (top + y * step - router.lower.y) // step
            return any(
                0 <= cx < router.nx
                and 0 <= cy < router.ny
                and (cx, cy) not in router.blocked[name]
                for cx in (column, column + 1)
                for cy in (row, row + 1)
            )

        def box(pad) -> Box:
            """The pad's bounding box in cells, rounded outward and grown by a cell."""
            bounds = pad.GetBoundingBox()
            return Box(
                max(0, (bounds.GetX() - left) // step - 1),
                max(0, (bounds.GetY() - top) // step - 1),
                min(nx - 1, -(-(bounds.GetRight() - left) // step) + 1),
                min(ny - 1, -(-(bounds.GetBottom() - top) // step) + 1),
            )

        return CutProblem(
            nx,
            ny,
            len(model.layers),
            step,
            # Two tracks of nets a and b sit at least wa/2 + wb/2 + max(ca, cb) apart.
            max(step, min(r[0] for r in rules) + min(r[1] for r in rules))
            if rules
            else step,
            free,
            {net: tuple(box(pad) for pad in model.pads(net)) for net in nets},
        )

    def report(self) -> dict:
        """Search the board for a cut certificate.

        Outputs:
            The grid step and track spacing in millimetres, the judged nets, the
            best certificate or None, its region in board millimetres, and whether
            the recount confirmed it. No certificate does not show the board is
            routable.
        """
        problem = self.problem()
        search = CutCertificate(problem)
        found = search.best()
        left, top = self.model.outline[:2]
        return {
            "step_mm": problem.step_nm / 1e6,
            "pitch_mm": problem.pitch_nm / 1e6,
            "nets": sorted(problem.pads),
            "certificate": found,
            "region_mm": found
            and [
                (origin + cell * problem.step_nm) / 1e6
                for origin, cell in zip((left, top, left, top), found["region"])
            ],
            "verified": bool(found) and search.verify(found),
        }
