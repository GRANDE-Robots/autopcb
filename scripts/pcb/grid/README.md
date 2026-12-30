# grid

The grid route planner: it searches one net over a bounded octilinear grid, with exact paths tried first and a geometric check of every edge. It is not an electrical or manufacturing verifier; native KiCad DRC and connectivity checks judge its results. `router.py` holds `GridRouter`, which takes its behaviour from one class per job in the other modules.

## File Structure

| File | Relevance | Dependencies | Used by |
| --- | --- | --- | --- |
| [`__init__.py`](__init__.py) | The grid route planner, with no code of its own. | None | other modules here |
| [`astar.py`](astar.py) | The A* search of a grid router between two of its cells. | `copper`, `headings`, `points`, `route`, `units`, `pcb/topology_bound` | `search` |
| [`chains.py`](chains.py) | Judge the turns of whole track chains, as the saved-board style check does. | `copper`, `headings` | `router` |
| [`clearance.py`](clearance.py) | Check the copper of a track against the obstacles near it. | `copper`, `headings`, `obstacle`, `points` | `router` |
| [`copper.py`](copper.py) | The copper layers, and the tracks, vias and pads of a net on them. | `points` | other modules here, `autopcb`, `pcb`, `pcb/net_routing`, `verification` |
| [`direct.py`](direct.py) | Try short exact paths before searching the grid. | `copper`, `core/compat`, `points`, `route`, `units` | `router` |
| [`escapes.py`](escapes.py) | Find the clear ways from an off-grid endpoint to the grid. | `points`, `route` | `off_grid`, `router` |
| [`headings.py`](headings.py) | The eight octilinear headings and the turn sequences a track may take. | None | other modules here, `pcb`, `pcb/net_routing`, `verification` |
| [`joins.py`](joins.py) | Join endpoint stubs to a grid path and refuse illegal joins. | `copper`, `points`, `route`, `units` | `router` |
| [`obstacle.py`](obstacle.py) | The copper and keepouts that a search keeps away from. | `copper`, `points` | `clearance`, `raster`, `router`, `pcb`, `pcb/net_routing`, `verification` |
| [`off_grid.py`](off_grid.py) | Route between endpoints that are not both on the grid. | `copper`, `escapes`, `pair_paths`, `points`, `route`, `units` | `router` |
| [`pair_paths.py`](pair_paths.py) | Search the grid between the grid ends of two escapes and join the result with them. | `route` | `off_grid` |
| [`points.py`](points.py) | Board positions in nanometres and the distances and tests between them. | `units` | other modules here, `autopcb`, `pcb`, `pcb/net_routing`, `verification` |
| [`raster.py`](raster.py) | Mark the grid cells that obstacles cover. | `obstacle`, `points`, `pcb/topology_bound` | `router`, `pcb/net_routing`, `verification` |
| [`route.py`](route.py) | What a search is weighted by, what it finds and why it stops. | `copper` | other modules here, `pcb`, `pcb/net_routing`, `verification` |
| [`router.py`](router.py) | Plan octilinear track and via candidates on a conservative grid. | the other modules here but `astar` and `pair_paths`, `pcb/topology_bound` | `autopcb`, `pcb`, `pcb/net_routing`, `verification`, `two_via` |
| [`search.py`](search.py) | Choose how to find the cheapest path between two points. | `astar`, `copper`, `points`, `route`, `units` | `router` |
| [`two_via.py`](two_via.py) | Try pad escapes through two vias and a path on another layer. | `copper`, `core/compat`, `headings`, `points`, `route`, `router`, `units` | `router` |
| [`units.py`](units.py) | Exact conversion between millimetres and integer nanometres. | None | other modules here, `autopcb`, `pcb`, `pcb/net_routing`, `verification` |
