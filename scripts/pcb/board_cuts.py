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

    MAX_NET_CELLS = 50_000_000

    def __init__(
        self, board, *, policy=None, critical_nets=(), step=mm(0.05), footprints=None
    ):
        """Read the board into a grid model.

        Inputs:
            board: Loaded KiCad board.
            policy: Routing policy, or None. Its route layers, widths, clearances
                and exclude_nets apply.
            critical_nets: Nets whose reference corridors count as obstacles.
            step: Smallest grid pitch in nanometres. A finer grid rounds the gaps
                less and so gives a tighter bound, at more cost.
            footprints: Footprint UUID to None to leave that part's pads out.
        """
        self.board, self.policy = board, policy or {}
        self.critical_nets, self.step = critical_nets, step
        self.model = GridModel(
            board,
            policy=policy,
            critical_nets=critical_nets,
            step=step,
            footprints=footprints,
        )

    def nets(self) -> list[str]:
        """Sorted nets the count can judge.

        A net is judged when it has more than one pad and a net class, owns no zone
        and is not in the policy's exclude_nets.
        """
        zoned = {str(zone.GetNetname()) for zone in self.board.Zones()}
        skipped = zoned | set(self.policy.get("exclude_nets", []))
        counts = {}
        for pad in (pad for part in self.model.parts() for pad in part.Pads()):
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
        rules = [model.rules(net) for net in nets]
        masks = {}
        for net in nets:
            # Keep only the blocked cells and the frame: a whole router per net does not scale.
            router = model.router(net)
            masks[net] = (
                router.lower.x,
                router.lower.y,
                router.nx,
                router.ny,
                {name: frozenset(router.blocked[name]) for name in model.layers},
            )

        def free(net: str, layer: int, x: int, y: int) -> bool:
            """Whether the net may centre a track within a step of the cell."""
            x0, y0, columns, rows, blocked = masks[net]
            column, row = (left + x * step - x0) // step, (top + y * step - y0) // step
            taken = blocked[model.layers[layer]]
            return any(
                0 <= cx < columns and 0 <= cy < rows and (cx, cy) not in taken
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
            # The spacing is physical: it must not grow with a coarser grid.
            max(1, min(r[0] for r in rules) + min(r[1] for r in rules)) if rules else 1,
            free,
            {net: tuple(box(pad) for pad in model.pads(net)) for net in nets},
        )

    def report(self) -> dict:
        """Search the board for a cut certificate.

        Outputs:
            The grid step and track spacing in millimetres, the judged nets, the
            best certificate or None, its region in board millimetres, whether the
            recount confirmed it, and the parts whose absence would lower the bound. No certificate does not show the board is
            routable. A board whose nets times grid cells exceed MAX_NET_CELLS is not
            searched: the report then has no certificate and says why in ``skipped``.
        """
        cells = (
            len(self.nets())
            * len(self.model.layers)
            * ((self.model.outline[2] - self.model.outline[0]) // self.model.step + 1)
            * ((self.model.outline[3] - self.model.outline[1]) // self.model.step + 1)
        )
        if cells > self.MAX_NET_CELLS:
            return {
                "step_mm": self.model.step / 1e6,
                "certificate": None,
                "verified": False,
                "skipped": f"{cells} net cells exceed the limit of {self.MAX_NET_CELLS}",
            }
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
            "relief": self.relief(found) if found else [],
        }

    def relief(self, certificate: dict) -> list[dict]:
        """The parts whose absence would lower a certificate's bound.

        Each part with no pad on a crossing net is left out in turn and the same
        region is recounted. This shows what moving the part clear of the region
        could gain, not what a given move does.

        Inputs:
            certificate: A certificate of this board.
        Outputs:
            For each part that lowers the bound, its reference and the recounted
            ``unroutable_at_least``, lowest bound first, then by reference.
        """
        region, found, crossing = (
            Box(*certificate["region"]),
            [],
            set(certificate["crossing"]),
        )
        for footprint in self.board.GetFootprints():
            uuid = footprint.m_Uuid.AsString()
            # A part already left out cannot be left out again.
            if self.model.footprints.get(uuid, footprint) is None:
                continue
            # A part on a crossing net lowers the count by removing the net, not the congestion.
            if any(str(pad.GetNetname()) in crossing for pad in footprint.Pads()):
                continue
            without = BoardCuts(
                self.board,
                policy=self.policy,
                critical_nets=self.critical_nets,
                step=self.step,
                footprints={**self.model.footprints, uuid: None},
            )
            bound = CutCertificate(without.problem()).certificate(region)[
                "unroutable_at_least"
            ]
            if bound < certificate["unroutable_at_least"]:
                found.append(
                    {
                        "part": str(footprint.GetReference()),
                        "unroutable_at_least": bound,
                    }
                )
        return sorted(
            found, key=lambda item: (item["unroutable_at_least"], item["part"])
        )
