# Cut certificate: proving that nets cannot all be routed

The routability proof in `scripts/pcb/routability.py` judges one net at a time. It cannot see the case where every net has a route alone but the nets cannot all fit together. The cut certificate in [`cut_certificate.py`](../scripts/pcb/cut_certificate.py) covers part of that case, and [`board_cuts.py`](../scripts/pcb/board_cuts.py) applies it to a KiCad board.

## The claim

Take a rectangle of the board, with the parts in place.

- **Demand.** A net with one pad wholly inside the rectangle, one wholly outside, and no pad that straddles the boundary must cross it with a track at least once. A straddling pad's own copper can carry its net across, so such a net is not counted.
- **Capacity.** A crossing track passes through a border cell of the rectangle that is free for its net, on some layer. Along one side on one layer, the free cells form runs. Tracks of different nets keep a centre spacing of at least the pitch, so a run of k cells at grid step s holds at most floor((k + 1) s / pitch) + 1 tracks.
- **Bound.** If the demand exceeds the summed capacity, at least `demand - capacity` nets cannot be completed by any router while the parts stay in place.
- **Families.** Several rectangles add up. Every routed net that must cross at least one of them takes a track slot on the boundary of one. So at least the number of nets that cross any of them, minus the sum of their capacities, cannot be completed. A net that crosses two rectangles counts once and uses room in both, so overlap only weakens the bound.
- **Weights.** Overlap can be counted instead. Give each rectangle a weight w of at least 0, and let a net's load be the summed weight of the rectangles it crosses. A routed net puts at least min(1, load) of weighted tracks across the borders, and the borders hold at most the sum of w times capacity, so at least the sum over nets of min(1, load), less that weighted capacity, rounded up, cannot be completed. Weights of 0 or 1 give the families. Three pockets that each hold one track, with nets A and B in the first, B and C in the second and C and A in the third, give 1 as any family and 2 with weights of one half: each net must leave two pockets, and the three gaps let out one net.

The certificate is the rectangle, the crossing nets, the capacity and the bound. `CutCertificate.verify` recounts it from the rectangle alone, so a certificate does not depend on trusting the search that found it. It does depend on the grid model. A family is the list of rectangles, the union of their crossing nets, the summed capacity and the bound, and `CutFamily.verify` recounts every rectangle the same way. A weighted certificate adds the weights as exact fractions, and `CutWeights.verify` recounts its rectangles and recomputes the bound in exact arithmetic.

## Why the bound is safe

Every approximation makes the bound weaker, never stronger:

- A cell counts as free for a net when the net could centre a track within one grid step of it.
- Pad boxes are rounded outward and grown by a cell, so fewer nets count as crossing.
- A rectangle's pitch is the smallest track width plus the smallest clearance among its crossing nets. Two tracks of nets a and b sit at least (wa + wb) / 2 + max(ca, cb) apart, which is never less. Tracks of other nets only take room, so a narrow net elsewhere on the board does not loosen the count. The pitch is a physical distance and does not grow when the grid is coarse.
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
| Same walled board, 1.4 mm copper gap, crossing nets at 0.4 mm, one layer | With the board-wide pitch of the narrow wall net, no certificate. With the crossing nets' own 0.6 mm pitch, track centres fit between 3.7 and 4.3 mm, so the gap holds 2 of the 3 nets and at least 1 is certified. |
| Same walled board with a sealed ring of pads around a fourth net's pad, one layer | The best rectangle proves 2, the family of the wall and the ring proves 3. |
| Brute force, families | On the same 3000 random grids, the family bound never exceeded the true count and never fell below the best rectangle. |
| Synthetic 45 x 30 mm board, two walls with a 3 mm gap each, 40 nets across each, two layers | The best rectangle proves at least 20 of 80. The family of both walls proves at least 40. Both verified, 9.5 s. |
| Brute force, three nets | On 800 random grids of 5 to 6 by 3 to 4 cells with three nets, 44 certified, the family bound never exceeded the true count, and on one the family proved more than the best rectangle. |
| Exact family against greedy | On 1500 random grids with four nets (186 certified), branch and bound never found a better family than the greedy. A hand-built case of three rectangles shows the greedy can lose: it proves 5 where the best family proves 6. |
| KiCad board, three pockets of through-hole pads, one track gap each, nets A, B, C paired across them, one layer | The best rectangle and the best family prove 1. Weights of one half on the three pockets prove 2, verified, 0.8 s. |
| Brute force, weights | On the same 800 three-net grids, 1500 more three-net grids and 600 four-net grids, weights never proved more than the family, so these grids do not test the weighted bound. Its soundness rests on the argument above and the exact recomputation, and the pocket board is its only positive case. |
| 44 crowded variants of the catalog boards, one and two layers | No certificate and no family on any of the 88 cases. Their 3 or 4 nets do not run out of room, so the catalog evidence for the certificate is still the hand-built boards. |

These are software checks with KiCad 10.0.8 geometry. The generated temperature board is routable on one layer: the router connects it there with no vias, and KiCad 10.0.9 accepts the result.

## Compared with the router

The detailed router ran on the same walled boards with KiCad 10.0.9: one layer, 0.2 mm tracks and clearance, grid steps of 0.25, 0.1 and 0.05 mm, up to 60 s per case. The result was the same at every step.

| Board and nets | Certificate | Router |
| --- | --- | --- |
| 0.6 mm gap, 3 nets | At least 2 of 3 cannot be completed | No route found, in at most 0.8 s |
| 0.6 mm gap, 2 nets | At least 2 of the 3 crossing nets | No route found. It reports no path for either net alone: the gap is exactly one track and two clearances wide. |
| 2.0 mm gap, 3 nets | None | Routed and validated in 1.6 to 3.3 s, with 3 path searches and at most 2424 search states |
| 2.0 mm gap, 2 nets | None | Routed and validated |

The router never completed more nets than the certificate allows. The third row shows why a silent certificate says nothing about how hard a board is to route. The gap holds exactly three tracks. A router that places one net at a time tends to block it: without the joint plan (see [the algorithm](algorithm.md#checkpoints-and-search)) the 0.25 mm step took 205 path searches and 15.9 s, and the 0.1 mm step found nothing in 60 s.

## Grid step

The gaps are measured on a grid, and every rounding goes toward more capacity. A finer grid rounds less. On the 0.6 mm gap, a 0.1 mm step counts room for 2 tracks and a 0.05 mm step counts 1. The default step is 0.05 mm. The search took 0.2 s at 0.05 mm and 1.1 s at 0.02 mm on this 10 x 8 mm board.

## Limits

- It is a necessary condition. No certificate does not mean the board is routable. This is inherent to a lower bound: proving a board routable takes a routing, which the router supplies.
- It counts capacity, not crossings. Nets that must cross each other on one layer, with no shortage of room, are not detected. A sound crossing count needs the nets' pads on the boundary of the routable area, which real boards rarely have, so it is not implemented.
- The search tries rectangles around each pad, around each part's pads, and every straight cut across the board, not every region. A part's box finds the escape bottleneck around a dense part: on a 9 x 9 grid with three nets enclosed by a ring of obstacles with a one-cell gap, no pad's box gives a certificate and the part's box proves 1. With at most 20 rectangles of distinct crossing nets, the family is the best subset of them, found by branch and bound from a greedy start. With more, the greedy family is kept and a better one may exist.
- The weights are found for at most 30 rectangles of distinct crossing nets, ranked by how far their nets exceed their room, and at most 120 nets. A floating-point simplex gives the weights, which are rounded to fractions with denominators up to 12; the bound is then recomputed exactly, so rounding can only cost strength, not soundness. At those limits the weights took 0.04 s. They are reported only when they prove more than the family.
- A multi-pad net counts once, however many times it must cross.
- Widths and clearances come from each net's class and the policy. Custom DRC rules are not read. A custom rule that lowers clearance, such as one between the two nets of a differential pair, can make the bound too strong, so leave such nets out with `exclude_nets`. Catalog boards already leave their pairs out.
- One blocked-cell mask is kept per set of routing rules, not per net, with every pad an obstacle. A net's own pads are reopened over each pad obstacle's box grown by half the track width plus the larger of the net's clearance and the pad's own clearance, such as a hole clearance. This can only add capacity. When rule sets times layers times grid cells exceed 50 million, the board is searched on the finest coarser grid, in 0.01 mm steps, that fits. The report gives that `step_mm` with the step asked for as `coarsened_from_mm`, and says so in its explanation. A coarser grid rounds more gaps open, so it can only prove less. On the walled board with a limit of 20 000 cells, the search ran at 0.1 mm instead of 0.05 mm and still proved all 3 nets.

## Cost

Synthetic boards with a wall of through-hole pads and one 3 mm gap, two layers, nets crossing the wall, KiCad 10.0.8 on this container:

| Board | Parts | Nets | Grid step | Time | Memory growth | Bound |
| --- | --- | --- | --- | --- | --- | --- |
| 40 x 30 mm | 146 | 60 | 0.05 mm | 6.7 s | 33 MiB | at least 40 of 60 |
| 80 x 60 mm | 656 | 300 | 0.07 mm | 125 s | 71 MiB | at least 280 of 300 |

Both certificates verified. Before masks were shared and relief recounts limited to a window, the same boards took 27 s and 392 s. Most of the remaining time is the relief recounts. The grid grows past 0.05 mm on the larger board to stay within the router's cell limit.

A net's routing rules are now read once per board rather than once per relief recount. For the router's relief search on two-wall boards, this took a 45 x 30 mm board with 212 parts from 13.5 s to 2.3 s, and a 90 x 60 mm board with 512 parts from 135 s to 9.8 s, both at 0.1 mm and with the same relief parts.

## Relief

When a board has a certificate, the report also lists `relief`: the parts whose absence would lower the bound. Only parts with a pad at the rectangle's border are tried, and never a part on a crossing net. Each is left out in turn and only a window around its pads is recomputed. When no single part helps and at most 12 parts are at the border, every pair is tried, so a bottleneck two parts form together is found. On the walled board every wall part is listed, each lowering the bound to 0.

Relief shows where room could be made. It does not propose a position for a part. Pushing each relief part just past its region's border was tried and dropped. On the bottleneck board below, the region is the left half of the board, and a 0.25 mm push of a wall part across its border moves the bottleneck into the matching right-hand region instead of freeing slots. The move that routes the board pulls W1 and W2 apart along the border, widening the gap, and no push across the border produces it. With or without the pushes, the same move routed SIGNAL, third of six candidates, in about 3.7 s. A position search would need to rank poses by recounting the family with the part moved, which this version does not do.

## Use in the router

When a net fails and its pads still have a way through, the router's move diagnosis normally relaxes only the parts near the net's ends. It now also relaxes the relief parts of every rectangle of the family that names the net as crossing, so a net held by a second bottleneck is helped too. The certificate is searched once per placement on a 0.05 mm grid when its masks fit 4 million cells, and otherwise on the finest coarser grid, in 0.01 mm steps, that fits, which rounds narrow pockets between pads open. Before, a board too large at 0.1 mm got no relief at all. On the one-layer walled board, a limit just below the 0.1 mm masks now runs at 0.11 mm and still names all 8 wall parts; at a quarter of those cells it runs at 0.21 mm and the gap rounds open, so no part is named. The finer grid took 6.1 s instead of 2.3 s on the 212-part board above. The router runs each recovery in a fresh process, so the result is kept in a small JSON file in the system temporary folder, named by a digest of the pads, their net classes, the classes' track widths and clearances, the outline, policy, grid steps and cell limit. Tracks are not in the digest because they do not change the certificate. At most 512 files are kept, and the least recently used are deleted.

The move generator also tries the three nearest eligible relief parts outside the nearby radius individually. A certificate measures competition among nets, so a single-net corridor search can miss those parts or run out of time. Moves supported by a corridor take priority. Each additional proposal goes through the usual placement and routing checks.

On a one-layer board where two wall parts more than 3 mm from every pad leave a one-track gap that three nets need, fixed placement fails and the old move generator proposes no candidate, because no part is near enough. With relief it proposes six, and one moves both wall parts and routes SIGNAL. The other two nets were not requested, so they stay open.

## Where it appears

`placement-study --variants` records the certificate, family and relief of each packed board under `packing.cuts`. Its summary counts the boards with a certificate as `certified_congested` and adds up the family bounds as `certified_unroutable_nets`.
