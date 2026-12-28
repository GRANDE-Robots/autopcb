# Cut certificate: proving that nets cannot all be routed

The routability proof in `scripts/pcb/routability.py` judges one net at a time. It cannot see the case where every net has a route alone but the nets cannot all fit together. The cut certificate in [`cut_certificate.py`](../scripts/pcb/cut_certificate.py) covers part of that case, and [`board_cuts.py`](../scripts/pcb/board_cuts.py) applies it to a KiCad board.

## The claim

Take a rectangle of the board, with the parts in place.

- **Demand.** A net with one pad wholly inside the rectangle, one wholly outside, and no pad that straddles the boundary must cross it with a track at least once. A straddling pad's own copper can carry its net across, so such a net is not counted.
- **Capacity.** A crossing track passes through a border cell of the rectangle that is free for its net, on some layer. Along one side on one layer, the free cells form runs. Tracks of different nets keep a centre spacing of at least the pitch, so a run of k cells at grid step s holds at most floor((k + 1) s / pitch) + 1 tracks.
- **Bound.** If the demand exceeds the summed capacity, at least `demand - capacity` nets cannot be completed by any router while the parts stay in place.
- **Families.** Several rectangles add up. Every routed net that must cross at least one of them takes a track slot on the boundary of one. So at least the number of nets that cross any of them, minus the sum of their capacities, cannot be completed. A net that crosses two rectangles counts once and uses room in both, so overlap only weakens the bound.

The certificate is the rectangle, the crossing nets, the capacity and the bound. `CutCertificate.verify` recounts it from the rectangle alone, so a certificate does not depend on trusting the search that found it. It does depend on the grid model. A family is the list of rectangles, the union of their crossing nets, the summed capacity and the bound, and `CutFamily.verify` recounts every rectangle the same way.

## Why the bound is safe

Every approximation makes the bound weaker, never stronger:

- A cell counts as free for a net when the net could centre a track within one grid step of it: every distance to pads, holes, keepouts and the outline is eased by one step.
- Pad boxes are rounded outward and grown by a cell, so fewer nets count as crossing.
- A rectangle's pitch is the smallest track width plus the smallest clearance among its crossing nets. Two tracks of nets a and b sit at least (wa + wb) / 2 + max(ca, cb) apart, which is never less. Tracks of other nets only take room, so a narrow net elsewhere on the board does not loosen the count. The pitch is a physical distance and does not grow when the grid is coarse.
- Corner cells count on two sides.
- Nets that own a zone, and nets in the policy's `exclude_nets`, are left out, because a zone can join pads without a track.

The tests compare the bound with every possible routing of small random grids ([`test_cut_certificate.py`](../scripts/verification/test_cut_certificate.py)). Neither the best rectangle nor the family ever exceeded the true number of nets that cannot be routed. On 32 generated boards with one wall of pin headers, routed with KiCad 10.0.9 in December 2026 with every part fixed, the router left exactly as many nets open as the certificate proved.

## Grid step

The gaps are measured on a grid, and every rounding goes toward more capacity. A finer grid rounds less. For a gap of 0.6 mm between two pads of the test board, a 0.1 mm step counts room for 2 tracks and a 0.05 mm step counts 1. The default step is 0.05 mm.

## Limits

- It is a necessary condition. No certificate does not mean the board is routable. This is inherent to a lower bound: proving a board routable takes a routing, which the router supplies.
- It counts capacity, not crossings. Nets that must cross each other on one layer, with no shortage of room, are not detected. A sound crossing count needs the nets' pads on the boundary of the routable area, which real boards rarely have, so it is not implemented.
- The search tries rectangles around each pad, around each part's pads, and every straight cut across the board, not every region. A part's box finds the escape bottleneck around a dense part. With at most 20 rectangles of distinct crossing nets, the family is the best subset of them, found by branch and bound from a greedy start. With more, the greedy family is kept and a better one may exist.
- A multi-pad net counts once, however many times it must cross.
- Widths and clearances come from each net's class and the policy. Custom DRC rules are not read. A custom rule that lowers clearance, such as one between the two nets of a differential pair, can make the bound too strong, so leave such nets out with `exclude_nets`. Catalog boards already leave their pairs out.
- One blocked-cell mask is kept per set of routing rules, not per net, with every pad an obstacle. A net's own pads are reopened over each pad obstacle's box grown by half the track width plus the larger of the net's clearance and the pad's own clearance, such as a hole clearance. This can only add capacity. When rule sets times layers times grid cells exceed 50 million, the board is searched on the finest coarser grid, in 0.01 mm steps, that fits. The report gives that `step_mm` with the step asked for as `coarsened_from_mm`, and says so in its explanation. A coarser grid rounds more gaps open, so it can only prove less.

## Relief

When a board has a certificate, the report also lists `relief`: the parts whose absence would lower the bound. Only parts with a pad at the rectangle's border are tried, and never a part on a crossing net. Each is left out in turn and only a window around its pads is recomputed. When no single part helps and at most 12 parts are at the border, every pair is tried, so a bottleneck two parts form together is found.

Relief shows where room could be made. It does not propose a position for a part. On a walled test board, pushing a relief part across the region's border only moved the bottleneck into the neighbouring region, while the move that routed the board pulled two wall parts apart along the border. Finding such a pose is the router's move search.

## Use in the router

When a net fails and its pads still have a way through, the router's move diagnosis relaxes the parts near the net's ends and the relief parts of every rectangle of the family that names the net as crossing, so a net held by a second bottleneck is helped too. The certificate is searched once per placement on a 0.05 mm grid when its masks fit 4 million cells, and otherwise on the finest coarser grid, in 0.01 mm steps, that fits, which rounds narrow pockets between pads open. The router runs each recovery in a fresh process, so the result is kept in a small JSON file in the system temporary folder, named by a digest of the pads, their net classes, the classes' track widths and clearances, the outline, policy, grid steps and cell limit. Tracks are not in the digest because they do not change the certificate. At most 512 files are kept, and the least recently used are deleted.

The move generator also tries the three nearest eligible relief parts outside the nearby radius individually. A certificate measures competition among nets, so a single-net corridor search can miss those parts or run out of time. Moves supported by a corridor take priority. Each additional proposal goes through the usual placement and routing checks.

## Where it appears

`placement-study` reports the certificate, family and relief of your board as placed under `limits.cuts`, before it routes the board with and without moves. The router uses the relief as described above.
