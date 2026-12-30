# autopcb

The product: the installed `autopcb` command, the Qt desktop app, and a small server that lets a phone or browser drive the same jobs. Requirements become a reviewable proposal and a native KiCad project; layout preview, apply, undo, verification and export then run as source-bound jobs on private copies of the project.

## File Structure

| File | Relevance | Dependencies | Used by |
| --- | --- | --- | --- |
| [`__init__.py`](__init__.py) | The AutoPCB package, shared desktop and command-line workflows. | None | other modules here |
| [`__main__.py`](__main__.py) | Run the AutoPCB command with ``python -m autopcb``. | `cli` | None |
| [`about.py`](about.py) | The copyright, license and source code of this AutoPCB, and where its license texts are. | `version` | `cli`, `desktop`, `verification` |
| [`autopcb.svg`](autopcb.svg) | The application icon: a gold octilinear trace with three pads on a green board. | None | `desktop`, `demo` (1), `packaging/build_desktop.py` |
| [`benchmark.py`](benchmark.py) | Measure routing arms on isolated copies of one design. | `core/paths`, `core/project`, `layout`, `native`, `pcb/net_routing/autoroute_cli`, `private_copy`, `run`, `psutil` | `cli`, `verification` |
| [`board_claim.py`](board_claim.py) | Which desktop window shows a board, so that the button in KiCad calls that window instead of opening a second one. | `PySide6` | `desktop`, `verification/test_board_claim.py` |
| [`board_picture.py`](board_picture.py) | A board drawn as an SVG image for the phone page, and the colors of every drawn board. | None | `board_view`, `desktop`, `serve`, `verification` |
| [`board_view.py`](board_view.py) | A zoomable drawing of a board for the desktop window. | `board_picture`, `PySide6` | `desktop`, `demo`, `verification/test_desktop.py` |
| [`catalog.json`](catalog.json) | The offline engineering component catalog that `design.py` reads when a workspace has no `data/catalog.json`. | None | `design` |
| [`cli.py`](cli.py) | The installed AutoPCB command and its machine-readable job interface. | `about`, `benchmark`, `core/launcher`, `core/project`, `design`, `desktop`, `jobs`, `layout`, `native`, `placement_study`, and others | `__main__`, `verification` |
| [`design.py`](design.py) | Turn requirements and a local engineering catalog into a reviewable proposal. | `core/compat`, `core/kicad_sexpr` | `cli`, `jobs`, `qualification`, `verification` |
| [`desktop.py`](desktop.py) | Local desktop surface for the jobs that the AutoPCB command runs. | `about`, `board_claim`, `board_picture`, `board_view`, `core/kicad_editor`, `core/paths`, `core/project`, `findings`, `jobs`, `kicad_button`, `native`, `places`, `private_copy`, `reflow`, `requirements_file`, `run_outcome`, `saved_files`, `version`, `window_widgets`, `workspace`, `PySide6` | `cli`, `demo`, `verification/test_desktop.py` |
| [`findings.py`](findings.py) | Turn a verification report into the rows and counts that AutoPCB shows, and tell how old the last check is. | None | `desktop`, `phone_problems`, `serve`, `demo`, `verification/test_findings.py` |
| [`jobs.py`](jobs.py) | Source-bound jobs shared by the desktop app and the terminal. | `core/compat`, `core/export_helpers`, `core/kicad_sexpr`, `core/paths`, `core/project`, `core/replace_file`, `design`, `native`, `pcb/net_routing/apply_history`, `policy`, and others | other modules here, `demo`, `verification` |
| [`kept_preview.py`](kept_preview.py) | Find the routing preview that an earlier run left for a board and that still fits the saved files. | `core/export_helpers`, `core/paths`, `core/project`, `pcb/net_routing/runner` | `native_worker`, `serve`, `verification/test_kept_preview.py` |
| [`kicad_button.py`](kicad_button.py) | Add an AutoPCB button to KiCad's PCB editor and take it out again. | `native`, `PySide6` | `desktop`, `verification/test_desktop.py` |
| [`layout.py`](layout.py) | Preview, compare and apply routing for one native project, and undo an apply. | `core/export_helpers`, `core/paths`, `core/project`, `jobs`, `native`, `pcb/net_routing/apply_history`, `pcb/net_routing/autoroute_cli`, `policy`, `run`, `worker_modules` | `benchmark`, `cli`, `native_worker`, `placement_study`, `qualification`, `serve`, `demo`, `verification` |
| [`native.py`](native.py) | Capability-checked, process-isolated adapter to KiCad. | `core/native_command`, `core/paths`, `core/toolchain`, `worker_modules` | other modules here, `demo`, `core`, `verification` |
| [`native_worker.py`](native_worker.py) | Run one native KiCad operation on files a product job selected. | `core/compat`, `core/kicad_sexpr`, `core/paths`, `core/pcb_io`, `core/project`, `layout`, `pair_seed`, `pcb/board_cuts`, `pcb/move_scope`, `pcb/policy_reader`, and others | Command line, `verification` |
| [`phone_sentences.json`](phone_sentences.json) | The sentences that the program writes to the phone, each with its Spanish, Hindi and Simplified Chinese translation. | None | `serve`, `verification/test_serve.py`, `verification/test_serve_texts.py` |
| [`phone_problems.py`](phone_problems.py) | List the findings of the last published check of a project for the phone page. | `core/project`, `findings` | `serve` |
| [`pair_seed.py`](pair_seed.py) | Seed a short, unbranched differential pair while creating a catalog design. | `core/compat`, `core/project`, `native`, `pcb`, `pcb/net_routing/pair_geometry`, `pcb/net_routing/protection`, `pcb/net_routing/reference`, `pcb/net_routing/style`, `pcb/route_native`, `pcb/route_optimizer`, and others | `native_worker`, `verification/test_pair_seed` |
| [`placement.py`](placement.py) | Fit a rectangular outline around placed parts. | `core/compat` | `native_worker`, `verification/test_placement_outline.py` |
| [`placement_study.py`](placement_study.py) | Compare fixed placement with permitted moves under one search budget, and report what no route can do as placed. | `core/paths`, `core/project`, `jobs`, `layout`, `native`, `private_copy` | `cli`, `verification/test_placement_study.py` |
| [`policy.py`](policy.py) | Compile the routing defaults and native board limits into a project policy. | None | `jobs`, `layout`, `verification` |
| [`places.py`](places.py) | The main places of the desktop window, an icon and a word each, in a column at the left or a row at the bottom, and their pages. | `reflow`, `PySide6` | `desktop`, `verification/test_desktop.py` |
| [`private_copy.py`](private_copy.py) | A private copy of a native project with its reviewed routing inputs. | `core/export_helpers`, `core/paths`, `core/project`, `jobs` | `benchmark`, `desktop`, `placement_study`, `verification/test_private_copy.py` |
| [`qualification.py`](qualification.py) | Exercise the reference projects on the installed native toolchain. | `core/export_helpers`, `core/paths`, `core/project`, `design`, `jobs`, `layout`, `native`, `workspace` | `cli`, `verification` |
| [`reflow.py`](reflow.py) | A layout that puts the widgets that do not fit a row into further rows. | `PySide6` | `desktop`, `places` |
| [`requirements_file.py`](requirements_file.py) | The text files that keep the requirements of a workspace, the saved one and the desktop's draft. | `core/replace_file` | `desktop`, `verification/test_requirements_file.py` |
| [`research.py`](research.py) | Fetch source documents only through an explicit local job. | `jobs` | `cli`, `verification` |
| [`saved_files.py`](saved_files.py) | Notice that saved files no longer hold what they held, so that an old preview is not applied. | `core/compat` | `desktop`, `verification/test_saved_files.py` |
| [`serve.html`](serve.html) | The page that `serve.py` serves to a phone or browser, with its places Board, Jobs and Problems and its texts in English, Spanish, Hindi and Simplified Chinese. | None | `serve` |
| [`run_outcome.py`](run_outcome.py) | Say what a routing run reached and what its user can do next. | None | `desktop`, `verification/test_run_outcome.py` |
| [`serve.py`](serve.py) | Serve AutoPCB to a phone or any browser that can reach this computer, over TLS with a kept self-signed certificate beyond this computer, and with an access token kept between runs. | `board_picture`, `core/paths`, `core/project`, `findings`, `kept_preview`, `layout`, `native`, `pcb/net_routing/apply_history`, `phone_problems`, `version`, `workspace`, optional `cryptography` and `segno` | `cli`, `verification/test_serve.py` |
| [`version.py`](version.py) | The version of AutoPCB, the same as in `pyproject.toml`. | None | `about`, `desktop`, `serve`, `demo`, `verification/test_cli.py`, `verification/test_serve.py` |
| [`window_widgets.py`](window_widgets.py) | The parts of the desktop window that Qt does not give as they are: buttons and a check box that wrap their words, a status line that wraps anywhere and list rows that are high enough to press and to read. | `PySide6` | `desktop` |
| [`worker_modules.py`](worker_modules.py) | Let the workers in KiCad's Python compile AutoPCB's modules once, in the per-user AutoPCB folder. | `workspace` | `layout`, `native`, `verification/test_worker_modules.py` |
| [`workspace.py`](workspace.py) | Standard locations for AutoPCB inputs, policy and generated projects, and the per-user AutoPCB folder. | `core/paths`, `core/project` | `cli`, `desktop`, `qualification`, `serve`, `worker_modules`, `demo`, `verification` |
