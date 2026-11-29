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
| KiCad board, 0.6 mm gap, one layer | Three nets must pass a wall of through-hole pads with one gap. Each net alone has a route in the single-net proof's eased model, so that proof finds nothing. The certificate proves at least 2 nets cannot be completed: 3 must cross and the gap holds 1. |
| Same board, two layers | At least 1 net: the back layer doubles the capacity to 2. |
| Same board, sealed wall | Capacity 0, and all 3 nets are certified. |
| Same board, wide gap | No certificate. |
| Generated temperature board | No certificate on one or two layers. |

These are software checks with KiCad 10.0.8 geometry.

## Compared with the router

The detailed router ran on the same walled boards, one layer, 0.2 mm tracks and clearance, up to 60 s per case.

| Board and nets | Certificate | Router |
| --- | --- | --- |
| 0.6 mm gap, 3 nets | At least 2 of 3 cannot be completed | No route found |
| 0.6 mm gap, 2 nets | At least 2 of the 3 crossing nets | No route found. It reports no path for either net alone: the gap is exactly one track and two clearances wide. |
| 2.0 mm gap, 3 nets | None | No candidate within the time limit. Its failures were route-shape rejections and time limits, not a proof. |
| 2.0 mm gap, 2 nets | None | Routed and validated |

The router never completed more nets than the certificate allows. In the third row the certificate is silent and the router fails, which shows what the bound does not cover: ordering and search limits, not room.

## Grid step

The gaps are measured on a grid, and every rounding goes toward more capacity. A finer grid rounds less. On the 0.6 mm gap, a 0.1 mm step counts room for 2 tracks and a 0.05 mm step counts 1. The default step is 0.05 mm. The search took 0.2 s at 0.05 mm and 1.1 s at 0.02 mm on this 10 x 8 mm board.

## Limits

- It is a necessary condition. No certificate does not mean the board is routable.
- It counts capacity, not crossings. Nets that must cross each other on one layer, with no shortage of room, are not detected. The one-layer temperature board stalls for that reason and gets no certificate.
- The search tries rectangles around each pad and every straight cut across the board, not every region.
- A multi-pad net counts once, however many times it must cross.
- A blocked-cell mask is kept per net. A board whose nets times grid cells exceed 50 million is not searched, and its report says so under `skipped`.

## Relief

When a board has a certificate, the report also lists `relief`: the parts whose absence would lower the bound. Each part with no pad on a crossing net is left out in turn and the same rectangle is recounted. On the walled board every wall part is listed, each lowering the bound to 0, because removing one opens the wall.

Relief shows where room could be made. It does not propose a position for the part, and it costs one recount per part.

## Where it appears

`placement-study --variants` records the certificate and relief of each packed board under `packing.cuts`, and its summary counts the boards with one as `certified_congested`.
