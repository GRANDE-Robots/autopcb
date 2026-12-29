# review

Renders the views of a saved KiCad project with `python scripts/run.py --project . review render --out FOLDER`, and measures the routing geometry of a board for the autorouter. `FOLDER` is the absolute path of a new or empty folder outside the project; the views go into its `gallery` subfolder.

## File Structure

| File | Relevance | Dependencies | Used by |
| --- | --- | --- | --- |
| [`__init__.py`](__init__.py) | The review package, with no code of its own. | None | None |
| [`geometry_metrics.py`](geometry_metrics.py) | Measure routing geometry from one immutable KiCad board snapshot. | `core/pcb_io`, `pcbnew` | `pcb/net_routing`, `verification` |
| [`render_views.py`](render_views.py) | Fresh views from one unchanged native source snapshot, using the selected CLI. | `core/export_helpers`, `core/paths`, `core/toolchain`, `pcbnew` | `run.py review render`, `core`, `verification` |
