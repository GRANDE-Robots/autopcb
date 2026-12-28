# AutoPCB algorithm

<style>
body{font-size:10.3pt;line-height:1.26}
table{font-size:9.2pt;margin:0.06in 0 0.10in}
th,td{padding:4pt 5pt}
th:first-child{width:19%}
tbody tr:last-child td{background:#e4f1ee}
.math-display{margin:0.07in auto 0.09in}
.priority{margin:0.04in 0 0.13in;padding:9px 12px;border-left:4px solid #207268;background:#e4f1ee;color:#143d3a;font:10.2pt Arial,sans-serif;line-height:1.4}
.priority strong{display:block;margin-bottom:3px;font-size:11.8pt}
.workflow{display:flex;gap:7px;align-items:center;margin:0.07in 0 0.1in;break-inside:avoid;font:9pt Arial,sans-serif;color:#173f59}
.workflow div{flex:1;border:1px solid #b8cbd6;background:#eef5f6;padding:8px 3px;text-align:center}
.workflow div:last-child{border-color:#7ba8a1;background:#e4f1ee}
</style>

<div class="priority">
<strong>Open connections → Channel symmetry → Layout cost</strong>
Board-level ranking follows feasibility. Connectivity previews use measured open counts and native checks.
</div>

## Board score

$U$ counts opens, $S$ measures channel asymmetry, and $C$ is layout cost. $L$ and $L_{45}$ are total and diagonal trace length in mm. $V$ counts vias and $J$ counts bends after collinear merging. $D$ is the layer penalty, $M$ placement movement, $R$ copper rework, and $C_{\mathrm{silk}}$ silkscreen cost. Each $w$ weights its term.

$$
\operatorname{lex\,min}(U,S,C),\qquad
C=w_L L+w_{45}L_{45}+w_V V+w_J J+D+w_M M+R+w_I C_{\mathrm{silk}}.
$$

**Symmetry.** Match equivalent circuit roles and connections. Compare geometry, vias, bends, and topology in translated, rotated, or mirrored frames. Positional tolerance defaults to 0.05 mm. Record differences forced by fixed endpoints.

## Placement

Component $i$ has pose $x_i$, with position $p_i$, rotation $\theta_i$, and side $b_i$. For net $n$, its pin bounding box has width $W_n$, height $H_n$, and weight $w_n$. A joint placement model can combine these spans with estimated congestion $C_{\mathrm{cong}}$, spacing $C_{\mathrm{prox}}$, and movement. The current catalog fitter uses the area objective below.

$$
x_i=(p_i,\theta_i,b_i),\qquad
\widehat C_{\mathrm{place}}
=\sum_n w_n(W_n+H_n)+w_C C_{\mathrm{cong}}+w_P C_{\mathrm{prox}}+w_M M.
$$

**Recovery.** Route a blocked net with the pads of movable parts and the copper a repair may replace both relaxed. By default every part is movable, locked ones included; the placement policy can keep locked parts, one side or through-hole parts fixed. The parts that relaxed route crosses are the candidates: the parts near the net's ends, or any part on the board when pads and saved copper leave the net no way through. The nearest parts follow. When pads and keepouts alone cut the net off, no track removal can help, so only moves are tried. A first search that fails on such a net goes straight to these repairs. For each part, try first the shortest move along each axis that takes its pads off the route, and if none does, the same moves with the part turned. Then try relocations, to open spots where its pads sit nearest the pads they connect to, taking turns with small nudges and quarter and half turns in place. A move carries the copper that relaxed route crosses, so the part and the tracks it crowds are rerouted in one transaction, with at least two net orders tried. A pose is not tried when it would add or deepen an overlap, take a pad further beyond the outline, put silkscreen over the outline, take a capacitor further from the supply pins of the chip it serves, or bring another chip on that supply nearer to it than that one. Each other move is tried on a copy, affected nets are rerouted, and native checks decide.

**Routability proof.** For each net, search the router's grid from each pad on every copper layer, with vias, every part in place and the policy's widths and clearances. Other nets' routes, bends and route order are ignored, and every distance to other copper, holes and the outline is eased by one grid step. So a legal path between grid points still counts, and the search reaches every cell the router can. Pads it cannot join cannot be joined by any route while the parts stay put. The report names each part whose removal alone would join them.

**Cut certificate.** The routability proof misses nets that each have a path but cannot all fit. For a rectangle of grid cells, the nets with a pad wholly inside and one wholly outside must cross its border. On each layer, a free run of $k$ border cells admits at most $\lfloor (k+1)s/p \rfloor + 1$ tracks, for grid step $s$ and the track pitch $p$ of the crossing nets: their narrowest width plus their smallest clearance. When the crossing nets outnumber the slots, at least the difference cannot be routed as placed, whatever the order or the shapes. Separate bottlenecks add up: for a family of regions the bound is the number of nets crossing any of them minus the sum of their slots. Where regions share nets, weights do better: for weights $w_r \ge 0$, at least $\lceil \sum_n \min(1, W_n) - \sum_r w_r c_r \rceil$ nets cannot be routed, where $W_n$ sums the weights of the regions net $n$ crosses and $c_r$ is region $r$'s slots; three pockets of one slot each, each holding two of three nets, give 1 as a family and 2 with weights of one half. Every certificate is rechecked by recounting its regions alone. The parts whose absence lowers a bound are the relief the move search tries first. No certificate does not mean a board is routable. The [cut certificate notes](cut-certificate.md) give the evidence and the limits.

**Flexible outline.** For new catalog boards, minimize rectangular area $A=WH$ within the approved width and height limits. Fit the original poses and try sliding authorized groups in both axis orders. Keep each group's geometry, the edge margin and corridor spacing. Equal areas favor less movement. Measure the finished outline on the native edge centerlines. Routing and verification then establish connectivity. Recovery on an existing board reroutes eligible moves within its fixed outline.

## Checkpoints and search

<div class="workflow">
<div>Saved board</div><span>→</span>
<div>Copper islands</div><span>→</span>
<div>Route or repair</div><span>→</span>
<div>Refill and check</div><span>→</span>
<div>Keep checkpoint</div>
</div>

$B_{\mathrm{saved}}$ is the source board. Checkpoint $q_t$ on board $B_t$ selects pin set $P_t$ and optional same-net copper. $k$ limits pins per checkpoint. Acceptance $A$ applies a validated route $r_t$.

$$
B_0=B_{\mathrm{saved}},\qquad |P_t|\le k,\qquad B_{t+1}=A(B_t,q_t,r_t).
$$

**Order.** For order $s$, $\widehat C(s)$ estimates final cost, $\widehat T(s)$ estimates runtime, and $\lambda_T$ weights time. The model ranks $\widehat C(s)+\lambda_T\widehat T(s)$. The scheduler uses net priority, islands, compatible windows, and bounded backtracking.

**Joint plan.** The nets of a request are first planned together on grid cells. A step of base cost $c$ into place $x$ costs $c\,(1+H_x)(1+\pi n_x)$, where $n_x$ counts other nets too close to share $x$ and $H_x$ grows each round $x$ is contested. The price $\pi$ starts at 0 and rises every round until no nets conflict. The islands of a net are joined one by one, each time by the cheapest way to one of the others. One A* search serves the whole net: the copper of each new connection becomes another place to start from, and the costs found so far stay. Its estimate is the unblocked way to the nearest box around an island, which never costs more than the way itself. With more than 12 islands left, the nearest is close by and no estimate is made. Pads walled in on the grid, such as fine-pitch pads between two grid lines, are found first; they are planned from the places that the short off-grid escapes of the search below lead to. The plan may use a quarter of the request's time. No connection is planned to the middle of a track that is locked or in a group.

**Following the plan.** The plan sets net order and connections; the grid search below routes each one. In a round that plans the whole board, the planned connections of a net and a second try share its time equally. Each is first searched between its nearest pair of access points; the second try and the time that is left go to the other pairs of those that failed. Neither may use the places planned for nets still to come. A connection may start from any part of the net that holds a pad the plan joins before it, so one that fails does not stop those after it. Where its path meets the new tracks or the access points of the same part of the net twice, the copper in between is left out, unless the track rules refuse what is left, such as a staircase or a right-angled corner. The net keeps the connections that find a route, in as many parts as they leave. Once every net had its turn, a last pass tries the connections still open again, beside the tracks that are there by then. It gets at least a third of the time that the plan left. A net without any connection is skipped.

**Rejected rounds.** The new tracks of a net divide into branches at forks, pads and other saved copper. If native checks reject a round that plans the whole board, the branches they point at are left out: the one routed last at a finding, the nearest at a pad short of thermal spokes (or the pad's own, if the pad stands alone on its piece of the pour and the track ends over that pour), and those that part a pour or a net that connects through it when tracks cannot join it again. Then the branches that lead nowhere without them go too, and the two pieces beside a fork that is gone become one track if they are in line, or have their right-angled corner cut off. If the checks point at no branch, or a net replaces a saved track other than by dividing it, groups of whole nets are checked by halves. What passes together is kept, and the open connections get their own rounds.

**Opening.** A run opens with rounds that plan the whole board. Such a round gets the time and path searches of one batch for every 15 nets, and its plan may use half of it. The first uses a grid of two steps to the track pitch, the second the finest grid allowed for the nets still open. A board too large for two steps gets a single round with one step to the pitch, on up to four times the cells of an ordinary grid. These plans leave out what does not fit: a pad without a path, and, when eight rounds bring no new low, the contested connections of the net that contested the most places. That net keeps the larger part on either side of them. The connections that fit are routed, those of a net with gaps after the others, and kept. A round that helped is planned again for the nets still open. The rounds below follow for the rest: a net that an accepted round connects leaves the queue.

**Coupled pairs.** The tracks of a differential pair come before the opening, while they still have room. Each pair gets a round of its own. With the pair width $w$ and gap $g$ of the net class or of a custom rule, the centres of the two tracks are $p=w+g$ apart. The search moves one track of width $w+p/\cos(\pi/8)$ over the grid, which covers both tracks also in a 45-degree bend. The two tracks then run at $\pm p/2$ from the path that it found, and where the path changes its layer, each gets a via, side by side. Short leads join them to the pads. Between pads that face each other a direct way is tried first. The nearest parts are joined first; two parts with one net each, such as series resistors, count as one when they are at most 3 mm apart. The exact distances of all this copper are checked before KiCad checks it. Then a round for the same two nets joins the pads that are left, with single tracks of the pair's width. It leaves out a part that the pair does not reach and that is more than 3 mm away, since single tracks that long would not be a pair. No later round takes the tracks of a pair back.

**Taking copper back.** The copper that connected the first nets can shut the last ones in. Once the rounds that plan the whole board no longer help, ordinary rounds and rounds that take copper back change turns: each kind goes on while it helps and gives way to the other when it does not, or when its searches were all tried before. The ordinary ones begin, since they take less time. A round that takes copper back tries several open connections at the same time, each on a copy of its own: as many as the run has workers and as its memory budget holds at 2 GiB each. It picks those that the run may route, the ones tried least first and of those the shortest, and removes from each copy the branches this run drew within 2 mm of the box around the two ends of its connection. The distance doubles with each try of the same connection, and until there is such copper. An end that is a pour has no place of its own, so the box is that of the other end. Branches that lead nowhere without them go too, except tracks that still join the pieces of a cut pour or that meet on a piece of a pour, and a saved track that they divided is whole again. A copy that then has more native errors than the saved board or the preview gives way to the next choice before anything is planned on it, up to five times for each copy. Up to two rounds then plan the nets that lost copper, over the whole board and together with those that have an open end within that distance or between two pours. The other open connections have a turn of their own, since planning them all each time takes longer and joined no more on the boards measured. The preview changes only if a copy ends with fewer open connections than it has and passes the checks of a resumed run against the saved board. The copy with the fewest is kept, and the connection of another that would have helped too comes first in a later round. The nets that are open then are queued anew. The same copper is not taken back twice from one preview to plan the same nets. After three such rounds in a row without gain, only ordinary rounds go on; an accepted preview or a new sweep of the open nets allows three more. A run ends only when the open nets have no search left and no copper can be taken back. None is taken back with `rip_up_candidates` at 0, for a connection between two pours, once the preview moved a part or replaced a saved track, from the preview of another router, or with `--single-net-search`.

**Pads alone on a pour.** KiCad counts no thermal spokes to a piece of a pour that touches nothing but the pad, once the first straight piece of a track from the pad ends above or below the same pour. A new track therefore reaches such a pad only on the layer of that piece, which the track then joins, provided the middle of a via has a place there, clear of other copper on every layer. Pads that a pour joins without spokes by their own setting or that of their part or the zone are reached on every layer. Custom rules for this are not read.

**Cut pours.** New tracks can part a pour that joined its pads before. When that is all that is wrong with a round, or with what is left of it without the faulty branches, the net of the pour is planned over the whole board beside the new tracks. Tracks and vias of its own then join the pieces, and the native checks run again on all of it. In a round that plans the whole board, such tracks only get the room that the others left. If the checks still fail there, the round is planned once more, and the nets of the parted pours take part: what the first plan left of a pour counts as separate pieces of the net, which are reached at their pads, vias and tracks. What the native checks reject is then left out of both plans, and the one with fewer open connections stays. A plan whose pours are whole can only lose connections that way, so it is given up as soon as it leaves as many open as the other. The branches to leave out are found by refilling the pours without some of them; tracks that join pieces are put back before the tracks that cut them. When no second plan can be made, for example because the pours need too large a grid, the first one stays. An ordinary round that cannot be joined is rejected, and its nets are tried on their own.

**Look-ahead.** In legal route set $\mathcal R_t$, route $r$ changes cost by $\Delta C_t(r)$ and leaves estimated work $\widehat C_{\mathrm{remain}}(r)$. The model favors $r_t^\star$.

$$
r_t^\star\approx \arg\min_{r\in\mathcal R_t}
\big[\Delta C_t(r)+\widehat C_{\mathrm{remain}}(r)\big].
$$

**Grid step.** Parallel tracks on a grid lie a whole number of steps apart. With width $w$ and clearance $c$, the step is the finest $(w+c)/m$, $m$ whole, that is not below the configured step and fits the cell limit. At $w=c=0.25$ mm and a configured step of 0.15 mm, tracks are 0.5 mm apart on a step of 0.167 mm. On a step of 0.15 mm they would be 0.6 mm apart.

**Grid search.** State $v$ stores position, layer, and heading. A* ranks $g(v)+\eta h(v)$ using accumulated cost $g$, estimated remaining cost $h$, and heuristic weight $\eta$ (default 1). The topology bound raises $h$ to a relaxed cost, vias included, to the nearest grid access of the endpoint. One map serves every access of an off-grid pad. Cells it did not reach take the last cost it settled. The free cells of a grid are first divided into islands that steps and vias join. Only accesses on the same island are searched; without one, this grid has no route.

<!-- pagebreak -->

# Copper checks and acceptance

## Geometry and rework

**Route rules.** Use headings in 45° increments and odd multiples of 45° at bends. Inside same-net pad copper any turn but a reversal is allowed. Check branches as junctions. Enforce clearance, width, via access, keepouts, and the project's clearance to the outline and cut-outs. Widths and clearances come from the net classes and from the custom rules for track width, clearance and pair gap. A condition of such a rule is judged for a track that does not exist yet, so its answer is yes, no, open or unread. An open answer, such as the kind of a saved pad, counts only when the rule then asks for more. An unread one, such as a fact about the finished track, leaves the rule to KiCad's check. A rule for a courtyard or an area holds for the whole straight track that touches it, but the search looks at one grid step at a time. When a straight run needs more clearance than its steps had, the search is repeated with every region counted for every step. A track changes its width where its round end is clear of the region. A via keeps the larger of its rules' clearance and what its hole needs. A pad blocks other nets along its copper, or along the convex hull of a pad with notches. A drilled pad of special shape blocks its whole bounds. Copper keeps the hole clearance from holes and slots, and from an unplated slot the clearance to the outline, as KiCad asks. A clearance that a part or a pad sets for itself takes the place of the rules' clearance, but not of the board's minimum. A gap that is exactly as wide as the clearance is enough. A track may end at the centre of a pad, and at up to two sampled places on the copper of a pad of custom shape. A thin shape may have no such place. An opening drawn in the solder mask admits only the net whose pads lie in it. A rule area blocks along its outline, and only what it forbids: tracks, vias or both. Reject shorts and broken connections.

**Cost.** Default local cost is $L+L_{45}+10V+J$ plus configured layer and guide costs. For trace $e$, $d_e$ is the length removed or changed in position, layer, or width. For via $v$, $m_v$ is 1 when the via is removed or changes position, span, drill, or diameter, and 0 otherwise.

$$
R=\sum_e\mathbf 1[d_e>0]+\sum_e d_e+10\sum_v m_v .
$$

**Staircases.** After collinear merging, $\phi_i$ is heading $i$ along an unbranched same-layer chain. A chain runs through crossings and ends at a joint on same-net pad or via copper. $N_{\mathrm{stair}}$ counts repeated diagonals separated by one cardinal run. $E_i$ is 1 inside a complete dogleg such as $0^\circ,45^\circ,90^\circ,45^\circ,0^\circ$ and 0 otherwise. The first and the last run of a dogleg may lie behind a fork, where the chain ends: a track that forks off a dogleg does not make a staircase of it.

$$
N_{\mathrm{stair}}=\sum_i\mathbf 1[\phi_i\text{ diagonal},\ \phi_{i+1}\text{ cardinal},\
\phi_{i+2}=\phi_i](1-E_i).
$$

## Electrical limits

In a radial load case, $I_j$ is load current, $I_e$ branch current, and $\Delta V_p$ the DC drop along supply path $p$. Branch $e$ has length $L_e$, width $w_e$, thickness $t_e$, and copper resistivity $\rho$.

$$
I_e=\sum_{j\ \mathrm{downstream\ of}\ e}I_j,\qquad
\Delta V_p=\sum_{e\in p}I_e\,\frac{\rho L_e}{w_et_e}.
$$

**Power.** Size traces and vias for the load cases. Check clearance for voltage and fabrication limits.

**Pairs.** New catalog designs can seed two parallel lanes with 45° launches. Check separation, length difference, and reference coverage along the coupled run. Verify launch gaps, impedance, and stackup through the electrical review.

## Silkscreen

Label $i$ has anchor $a_i$ and footprint region $K_i$. Its distance $d_i$ is the shortest distance to any point $u$ in $K_i$. Ink areas $A_{c,i}$, $A_{h,i}$, and $A_{o,i}$ measure clipping, hiding, and overlap. The review cost $C_{\mathrm{silk}}$ uses weights $\alpha_i,\beta_i,\gamma_i,\delta_i$ in that order.

$$
d_i=\inf_{u\in K_i}\|a_i-u\|_2,\qquad
C_{\mathrm{silk}}=\sum_i(\alpha_i d_i+\beta_i A_{c,i}+\gamma_i A_{h,i}+\delta_i A_{o,i}).
$$

## Acceptance

| Step | Required evidence |
| --- | --- |
| Preview | Refill zones. Check native rules, protected geometry, and retained connectivity. At budget exhaustion, keep the best checked preview and report opens. |
| Apply | Connectivity runs require fewer opens. Dedicated cleanup modes can prove an equal-open improvement. Match saved inputs and policy, check that no KiCad window holds other content, and keep a recoverable board copy. A window that has the board open loads the new one. |
| **Checked export** | **Zero opens and clean DRC, ERC, and schematic parity.** Bind electrical review and reference findings to the exact sources. Track hardware and production approval separately. |

Resume with matching inputs. Renew after tool changes. Start a fresh preview after a source or policy change.
