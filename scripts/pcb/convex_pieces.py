"""convex_pieces.py: split a polygon into convex ones for the obstacle tests.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from pcb.route_optimizer import convex_hull

Corner = tuple[int, int]


class ConvexPieces:
    """Splits a polygon into convex pieces that cover the same area.

    Triangles are cut off corner by corner, then joined again across the cuts while the
    result stays convex.
    """

    def __call__(self, corners: list[Corner]) -> list[list[Corner]]:
        """Split a polygon.

        Inputs:
            corners: its corners in order, either way round. The outline must not cross
                itself, but its corners may touch. Slits may join its holes to the
                outside.
        Outputs:
            The pieces, each with its corners in order and no straight ones.
        """
        area = sum(
            a[0] * b[1] - b[0] * a[1]
            for a, b in zip(corners, (*corners[1:], corners[0]))
        )
        ring = list(corners if area > 0 else reversed(corners))
        return self._joined(self._triangles(self._bent(ring)))

    def _bent(self, ring: list[Corner]) -> list[Corner]:
        """A ring without the corners at which it goes straight on or back."""
        place = 0
        while len(ring) > 2 and place < len(ring):
            if self._turn(ring[place - 1], ring[place], ring[(place + 1) % len(ring)]):
                place += 1
            else:
                del ring[place]
                place = max(0, place - 1)
        return ring

    def _triangles(self, ring: list[Corner]) -> list[list[Corner]]:
        """Cut triangles off a ring that runs around its area with positive turns."""
        pieces, place, passed = [], 0, 0
        while len(ring) > 2:
            if passed > len(ring):
                # Only an outline that crosses itself has no corner to cut off.
                return [*pieces, convex_hull(ring)]
            place %= len(ring)
            ear = [ring[place - 1], ring[place], ring[(place + 1) % len(ring)]]
            if not self._free(ear, ring):
                place, passed = place + 1, passed + 1
                continue
            pieces.append(ear)
            del ring[place]
            self._bent(ring)
            passed = 0
        return pieces

    def _free(self, ear: list[Corner], ring: list[Corner]) -> bool:
        """Whether a triangle at a corner of a ring holds only area of the ring."""
        a, b, c = ear
        if self._turn(a, b, c) < 0:
            return False
        for place, point in enumerate(ring):
            if (
                self._turn(a, b, point) < 0
                or self._turn(b, c, point) < 0
                or self._turn(c, a, point) < 0
            ):
                continue
            if point not in ear:
                return False
            # The ring may touch itself here and go on inside the triangle.
            at = ear.index(point)
            before, after = ear[at - 1], ear[(at + 1) % 3]
            for other in (ring[place - 1], ring[(place + 1) % len(ring)]):
                if (
                    self._turn(before, point, other) > 0
                    and self._turn(point, after, other) > 0
                ):
                    return False
        return True

    def _joined(self, pieces: list[list[Corner]]) -> list[list[Corner]]:
        """Join pieces across their shared sides while the result is convex."""
        owner = {
            side: index
            for index, piece in enumerate(pieces)
            for side in zip(piece, (*piece[1:], piece[0]))
        }
        for a, b in tuple(owner):
            first, second = owner[a, b], owner.get((b, a))
            if second is None or first == second:
                continue
            whole = self._union(pieces[first], pieces[second], a, b)
            if whole:
                for side in zip(
                    pieces[second], (*pieces[second][1:], pieces[second][0])
                ):
                    owner[side] = first
                pieces[first], pieces[second] = whole, []
        return [self._bent(piece) for piece in pieces if piece]

    def _union(
        self, first: list[Corner], second: list[Corner], a: Corner, b: Corner
    ) -> list[Corner] | None:
        """Both pieces as one, or None when it is not convex.

        Inputs:
            a, b: the ends of a side of the first piece, which the second one has the
                other way round.
        """
        start, end = first.index(b), second.index(a)
        near = first[start:] + first[:start]
        far = second[end:] + second[:end]
        if self._goes_on(near[-2], a, far[1]) and self._goes_on(far[-2], b, near[1]):
            return near + far[1:-1]
        return None

    def _goes_on(self, a: Corner, b: Corner, c: Corner) -> bool:
        """Whether a way through three corners turns to the inside or goes straight."""
        turn = self._turn(a, b, c)
        ahead = (b[0] - a[0]) * (c[0] - b[0]) + (b[1] - a[1]) * (c[1] - b[1])
        return turn > 0 or (turn == 0 and ahead > 0)

    @staticmethod
    def _turn(a: Corner, b: Corner, c: Corner) -> int:
        """Twice the signed area of a triangle; positive for the direction of a ring."""
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


convex_pieces = ConvexPieces()
