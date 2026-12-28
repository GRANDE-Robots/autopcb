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

- A cell counts as free for a net when the net could centre a track within one grid step of it: every distance to pads, holes, keepouts and the outline is eased by one step.
- Pad boxes are rounded outward and grown by a cell, so fewer nets count as crossing.
- A rectangle's pitch is the smallest track width plus the smallest clearance among its crossing nets. Two tracks of nets a and b sit at least (wa + wb) / 2 + max(ca, cb) apart, which is never less. Tracks of other nets only take room, so a narrow net elsewhere on the board does not loosen the count. The pitch is a physical distance and does not grow when the grid is coarse.
- Corner cells count on two sides.
- Nets that own a zone, and nets in the policy's `exclude_nets`, are left out, because a zone can join pads without a track.

## Evidence

| Check | Result |
| --- | --- |
| Brute force, 3000 random one-layer grids with two nets, every routing enumerated under the spacing rule | Neither the best rectangle nor the family ever exceeded the true number of unroutable nets. |
| Brute force, 800 random grids with three nets, 44 certified | The family never exceeded the true count, and on one grid it proved more than the best rectangle. |
| Exact family against the greedy one, 1500 random grids with four nets, 186 certified | Branch and bound never found a better family. A hand-built case of three rectangles shows the greedy one can lose, 5 against 6. |
| KiCad board, wall of through-hole pads with a 0.6 mm gap, three nets | At least 2 cannot be completed on one layer and at least 1 on two. The single-net proof finds nothing, because each net alone has a route in its eased model. |
| Same board, sealed wall, and same board, wide gap | All 3 nets certified, and no certificate. |
| Same walled board with a sealed ring of pads around a fourth net's pad | The best rectangle proves 2, the family of wall and ring proves 3. |
| KiCad board, three pockets with one track gap each, nets A, B and C paired across them | The best rectangle and family prove 1, weights of one half prove 2. |

Weights never proved more than the family on 2900 random grids, so the pocket board is the weighted bound's only positive case. Its soundness rests on the argument above and the exact recomputation.

### Against the router

A certificate says what no router can do. To see how close AutoPCB's router comes, 32 boards were generated in which one to six nets must pass a wall of pin headers on two layers. The wall is closed or has one gap that holds four tracks, so the number of nets that cannot be routed as placed was known beforehand, and the certificate proved exactly that number on every board. Each board was routed with KiCad 10.0.9 for at most 12 rounds of 8 s with `early_rework` on, once with every part fixed and once with moves allowed.

| Boards | Nets proved unroutable | Parts fixed | Moves allowed |
| --- | --- | --- | --- |
| 12 with a closed wall, one to three nets | all of them, 1 to 3 | 1 to 3 open, exactly the proven number, 15 to 37 s | 0 open, 38 to 81 s |
| 6 with five nets for four tracks | 1 | 1 open, 46 to 49 s | 0 open, 50 to 54 s |
| 6 with six nets for four tracks | 2 | 2 open, 83 to 86 s | 0 open, 85 to 91 s |
| 8 with three or four nets for four tracks | none | 0 open, 11 to 13 s | 0 open, 11 to 13 s |

With parts fixed the router reached the proven limit on every board, so no router could have connected more nets there. With moves allowed it completed every board, the 24 blocked ones by shifting one wall part 0.25 mm, and KiCad's checks passed on all 32. Two of the blocked boards, one with five nets and one with six, were routed again at the default settings and also reached 0 open connections in as many rounds. The boards share one shape, a single straight wall between two connectors, so this says nothing about boards with other bottlenecks.

These are software checks with KiCad. No board was made or measured.

## Grid step

The gaps are measured on a grid, and every rounding goes toward more capacity. A finer grid rounds less. On the 0.6 mm gap, a 0.1 mm step counts room for 2 tracks and a 0.05 mm step counts 1. The default step is 0.05 mm.

## Limits

- It is a necessary condition. No certificate does not mean the board is routable. This is inherent to a lower bound: proving a board routable takes a routing, which the router supplies.
- It counts capacity, not crossings. Nets that must cross each other on one layer, with no shortage of room, are not detected. A sound crossing count needs the nets' pads on the boundary of the routable area, which real boards rarely have, so it is not implemented.
- The search tries rectangles around each pad, around each part's pads, and every straight cut across the board, not every region. A part's box finds the escape bottleneck around a dense part. With at most 20 rectangles of distinct crossing nets, the family is the best subset of them, found by branch and bound from a greedy start. With more, the greedy family is kept and a better one may exist.
- The weights are found for at most 30 rectangles of distinct crossing nets, ranked by how far their nets exceed their room, and at most 120 nets. A floating-point simplex gives the weights, which are rounded to fractions with denominators up to 12; the bound is then recomputed exactly, so rounding can only cost strength, not soundness. They are reported only when they prove more than the family.
- A multi-pad net counts once, however many times it must cross.
- Widths and clearances come from each net's class and the policy. Custom DRC rules are not read. A custom rule that lowers clearance, such as one between the two nets of a differential pair, can make the bound too strong, so leave such nets out with `exclude_nets`. Catalog boards already leave their pairs out.
- One blocked-cell mask is kept per set of routing rules, not per net, with every pad an obstacle. A net's own pads are reopened over each pad obstacle's box grown by half the track width plus the larger of the net's clearance and the pad's own clearance, such as a hole clearance. This can only add capacity. When rule sets times layers times grid cells exceed 50 million, the board is searched on the finest coarser grid, in 0.01 mm steps, that fits. The report gives that `step_mm` with the step asked for as `coarsened_from_mm`, and says so in its explanation. A coarser grid rounds more gaps open, so it can only prove less.

## Cost

Synthetic boards with a wall of through-hole pads and one gap of about 3 mm, two layers, every net crossing the wall, 0.15 mm tracks and clearance, KiCad 10.0.9 on a 2.1 GHz Xeon. Three runs each:

| Board | Parts | Nets | Grid step | Time | Memory growth | Bound |
| --- | --- | --- | --- | --- | --- | --- |
| 40 x 30 mm | 146 | 60 | 0.05 mm | 4.4 to 4.5 s | 16 MiB | at least 34 of 60 |
| 80 x 60 mm | 656 | 300 | 0.07 mm | 19 to 20 s | 33 MiB | at least 274 of 300 |

Both certificates verified. The grid grows past 0.05 mm on the larger board to stay within the cell limit.

## Relief

When a board has a certificate, the report also lists `relief`: the parts whose absence would lower the bound. Only parts with a pad at the rectangle's border are tried, and never a part on a crossing net. Each is left out in turn and only a window around its pads is recomputed. When no single part helps and at most 12 parts are at the border, every pair is tried, so a bottleneck two parts form together is found.

Relief shows where room could be made. It does not propose a position for a part. On a walled test board, pushing a relief part across the region's border only moved the bottleneck into the neighbouring region, while the move that routed the board pulled two wall parts apart along the border. Finding such a pose is the router's move search.

## Use in the router

When a net fails and its pads still have a way through, the router's move diagnosis relaxes the parts near the net's ends and the relief parts of every rectangle of the family that names the net as crossing, so a net held by a second bottleneck is helped too. The certificate is searched once per placement on a 0.05 mm grid when its masks fit 4 million cells, and otherwise on the finest coarser grid, in 0.01 mm steps, that fits, which rounds narrow pockets between pads open. The router runs each recovery in a fresh process, so the result is kept in a small JSON file in the system temporary folder, named by a digest of the pads, their net classes, the classes' track widths and clearances, the outline, policy, grid steps and cell limit. Tracks are not in the digest because they do not change the certificate. At most 512 files are kept, and the least recently used are deleted.

The move generator also tries the three nearest eligible relief parts outside the nearby radius individually. A certificate measures competition among nets, so a single-net corridor search can miss those parts or run out of time. Moves supported by a corridor take priority. Each additional proposal goes through the usual placement and routing checks.

## Where it appears

`placement-study` reports the certificate, family, weights and relief of your board as placed under `limits.cuts`, before it routes the board with and without moves. The router uses the relief as described above.
