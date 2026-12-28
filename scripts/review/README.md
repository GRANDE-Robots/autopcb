# review

Renders, packages and records the review gallery and the routing progress from saved KiCad snapshots.

## File Structure

| File | Relevance | Dependencies | Used by |
| --- | --- | --- | --- |
| [`__init__.py`](__init__.py) | The review package, which renders, records and publishes the review gallery and routing progress. | None | None |
| [`build_standalone_gallery.py`](build_standalone_gallery.py) | Embed every gallery view once in one shareable HTML; preserve the gallery. | None | `refresh_gallery`, `core` |
| [`chart_canvas.py`](chart_canvas.py) | Draw the progress chart as a PNG. The only module of the routing records that needs Pillow, which KiCad's Python lacks on macOS. | `PIL` | `routing_progress` |
| [`geometry_metrics.py`](geometry_metrics.py) | Measure routing geometry from one immutable KiCad board snapshot. | `core/pcb_io`, `pcbnew` | `routing_progress`, `pcb/net_routing`, `verification` |
| [`package_review.py`](package_review.py) | Package a generated review folder, verifying current source and every file. | `core/export_helpers`, `core/paths` | `core`, `verification` |
| [`presentation.py`](presentation.py) | Concise saved-board progress and review-gallery summaries for the terminal. | `core/console` | `refresh_gallery`, `routing_progress` |
| [`rasterize_gallery.py`](rasterize_gallery.py) | Render native plots and assemble labelled, phone-friendly view sheets. | `PIL`, `pypdfium2` | `refresh_gallery`, `core` |
| [`refresh_gallery.py`](refresh_gallery.py) | Regenerate the one active review gallery directly from one stable KiCad source pair. | `build_standalone_gallery`, `core/console`, `core/export_helpers`, `core/paths`, `core/project`, `presentation`, `rasterize_gallery`, `render_views` | `render_views`, `routing_progress`, `core`, `verification` |
| [`render_views.py`](render_views.py) | Fresh views from one unchanged native source snapshot, using the selected CLI. | `core/export_helpers`, `core/paths`, `core/toolchain`, `refresh_gallery`, `pcbnew` | `refresh_gallery`, `core` |
| [`routing_progress.py`](routing_progress.py) | Record and plot KiCad checks and routing geometry from saved snapshots. | `core/compat`, `core/console`, `core/paths`, `core/project`, `core/toolchain`, `geometry_metrics`, `pcb/net_routing/controller`, `pcb/net_routing/native`, `pcb/net_routing/protection`, and others | `core`, `pcb/net_routing`, `verification/test_routing_progress.py` |
