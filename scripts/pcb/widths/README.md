# widths

The parts of the track-width repair behind `run.py pcb repair-widths`. `repair.py` runs one checked repair and takes its inputs, trials and checks from the classes of `inputs.py`, `detours.py` and `trials.py`; the other modules hold one kind of edit or proof each. The command line is `pcb/width_repair.py`.

## File Structure

| File | Relevance | Dependencies | Used by |
| --- | --- | --- | --- |
| [`__init__.py`](__init__.py) | The parts of the track-width repair, with no code of their own. | None | other modules here |
| [`batches.py`](batches.py) | Choose which widenings to keep when trial checks conflict. | `proofs` | `repair`, `verification/test_width_repair.py` |
| [`coupled.py`](coupled.py) | Widen a trace together with the obstructing neighbours that must move. | `core/project`, `edit`, `pcb/route_validation`, `reroute`, `pcbnew` | `detours`, `inputs`, `verification/test_width_repair.py` |
| [`covered.py`](covered.py) | Find copper that retained copper already covers. | `core/pcb_io`, `pcb/branch_widths`, `pcbnew` | `inputs`, `trials`, `verification/test_width_repair.py` |
| [`detours.py`](detours.py) | Try detours, shifts and coordinated widenings one at a time. | `coupled`, `edit`, `findings`, `pcb/net_routing`, `pcb/route_native`, `pcb/route_validation`, `proofs`, `reroute`, `series`, `shift`, `pcbnew` | `repair` |
| [`edit.py`](edit.py) | Edit the width fields of ordinary segments in a board source. | `core/kicad_campaign`, `core/kicad_sexpr` | `coupled`, `detours`, `inputs`, `trials`, `verification/test_width_repair.py` |
| [`findings.py`](findings.py) | Read the width findings of native DRC and compare its reports. | `proofs` | `detours`, `inputs`, `repair`, `trials`, `pcb`, `verification` |
| [`inputs.py`](inputs.py) | Measure the saved board and choose what a width repair targets. | `core/compat`, `core/paths`, `core/pcb_io`, `core/project`, `coupled`, `covered`, `edit`, `findings`, `pcb/branch_widths`, `pcb/net_routing`, and others | `repair` |
| [`necks.py`](necks.py) | Group the unchanged copper that an edit cannot have affected. | `core/pcb_io`, `pcbnew` | `trials`, `verification/test_width_repair.py` |
| [`proofs.py`](proofs.py) | Prove that an edit changed only what it was meant to change. | `core/kicad_sexpr`, `pcb/net_routing/controller`, `pcb/route_validation` | `batches`, `detours`, `findings`, `reroute`, `trials`, `pcb`, `verification` |
| [`repair.py`](repair.py) | Run one checked width repair of a project and save it on request. | `batches`, `core/compat`, `core/paths`, `core/project`, `core/toolchain`, `detours`, `findings`, `inputs`, `pcb/net_routing`, `trials`, `pcbnew` | `pcb/width_repair.py` |
| [`reroute.py`](reroute.py) | Search a rule-aware detour that replaces a thin series run. | `core/kicad_campaign`, `pcb/grid`, `pcb/net_routing`, `pcb/route_junctions`, `pcb/route_native`, `proofs`, `route_ends`, `series`, `pcbnew` | `coupled`, `detours`, `verification/test_width_repair.py` |
| [`route_ends.py`](route_ends.py) | Constrain and offer the end points of a rerouted run. | `core/pcb_io`, `pcb/branch_widths`, `pcb/grid`, `pcbnew` | `reroute`, `pcb/drc_cleanup`, `verification/test_width_repair.py` |
| [`series.py`](series.py) | Find the runs of series tracks between two fixed end points. | `core/pcb_io`, `pcb/branch_widths`, `pcbnew` | `detours`, `reroute`, `pcb/drc_cleanup`, `verification/test_width_repair.py` |
| [`shift.py`](shift.py) | Widen straight traces by moving them sideways. | `core/kicad_campaign`, `core/pcb_io`, `core/project`, `pcb/board_copper`, `pcb/copper_clearance`, `pcb/net_routing/rules`, `pcbnew` | `detours`, `verification/test_width_repair.py` |
| [`trials.py`](trials.py) | Check each width-repair proposal and the retained batch natively. | `core/kicad_campaign`, `covered`, `edit`, `findings`, `necks`, `pcb/branch_widths`, `pcb/net_routing`, `pcb/route_validation`, `proofs`, `pcbnew` | `repair` |
