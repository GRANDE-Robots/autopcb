# Cut certificate: proving that nets cannot all be routed

The routability proof in `scripts/pcb/routability.py` judges one net at a time. It cannot see the case where every net has a route alone but the nets cannot all fit together. The cut certificate in [`cut_certificate.py`](../scripts/pcb/cut_certificate.py) covers part of that case, and [`board_cuts.py`](../scripts/pcb/board_cuts.py) applies it to a KiCad board.

## The claim

Take a rectangle of the board, with the parts in place.

- **Demand.** A net with one pad wholly inside the rectangle, one wholly outside, and no pad that straddles the boundary must cross it with a track at least once. A straddling pad's own copper can carry its net across, so such a net is not counted.
- **Capacity.** A crossing track passes through a border cell of the rectangle that is free for its net, on some layer. Along one side on one layer, the free cells form runs. Tracks of different nets keep a centre spacing of at least the pitch, so a run of k cells at grid step s holds at most floor((k + 1) s / pitch) + 1 tracks.
- **Bound.** If the demand exceeds the summed capacity, at least `demand - capacity` nets cannot be completed by any router while the parts stay in place.

The certificate is the rectangle, the crossing nets, the capacity and the bound. `CutCertificate.verify` recounts it from the rectangle alone, so a certificate does not depend on trusting the search that found it. It does depend on the grid model.

## Why the bound is safe

Every approximation makes the bound weaker, never stronger:

- A cell counts as free for a net when the net could centre a track within one grid step of it.
- Pad boxes are rounded outward and grown by a cell, so fewer nets count as crossing.
- The pitch is the smallest track width plus the smallest clearance among the judged nets, which no pair of nets can beat. It is a physical distance and does not grow when the grid is coarse.
- Corner cells count on two sides.
- Nets that own a zone, and nets in the policy's `exclude_nets`, are left out, because a zone can join pads without a track.

## Evidence

| Check | Result |
| --- | --- |
| Brute force | On 3000 random one-layer grids with two nets, every routing was enumerated under the spacing rule. The certified bound never exceeded the true number of unroutable nets. |
| KiCad board, narrow gap, one layer | Three nets must pass a wall of through-hole pads with one gap. Each net alone has a route, so the single-net proof finds nothing. The certificate proves at least 1 net cannot be completed: 3 must cross and the gap holds 2. |
| Same board, two layers | No certificate: the back layer doubles the capacity. |
| Same board, sealed wall | Capacity 0, and all 3 nets are certified. |
| Same board, wide gap | No certificate. |
| Generated temperature board | No certificate on one or two layers. |

These are software checks with KiCad 10.0.8 geometry. The bound has not been compared with a run of the detailed router on the walled board.

## Limits

- It is a necessary condition. No certificate does not mean the board is routable.
- It counts capacity, not crossings. Nets that must cross each other on one layer, with no shortage of room, are not detected. The one-layer temperature board stalls for that reason and gets no certificate.
- The search tries rectangles around each pad and every straight cut across the board, not every region.
- A multi-pad net counts once, however many times it must cross.
- A blocked-cell mask is kept per net. A board whose nets times grid cells exceed 50 million is not searched, and its report says so under `skipped`.

## Where it appears

`placement-study --variants` records the certificate of each packed board under `packing.cuts`, and its summary counts the boards with one as `certified_congested`.
