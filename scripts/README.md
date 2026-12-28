# scripts

The AutoPCB code, one package per job, and `run.py`, the entry point for the original project tools. The folder is the import root: packages import each other as `core.paths`, `pcb.route_cli` and so on.

Run a tool from the repository root with `python scripts/run.py --project . <command>`; `--help` lists the commands. The installed `autopcb` command and the desktop app come from the `autopcb` package.

## File Structure

| File | Relevance | Dependencies | Used by |
| --- | --- | --- | --- |
| [`autopcb/`](autopcb/README.md) | The installed `autopcb` command, the desktop app and the phone server: proposals, layout preview and apply, placement study, qualification. | `core`, `pcb`, `run`, `PySide6`, `pcbnew`, `psutil`, `cryptography`, `segno` | `core`, `demo`, `verification` |
| [`core/`](core/README.md) | Shared helpers: project and path discovery, guarded writes, native command execution, console output, edit campaigns and the command dispatcher. | `autopcb`, `demo`, `pcb`, `release`, `review`, `sch`, `utils`, `verification`, `pcbnew`, `wx` | `autopcb`, `demo`, `pcb`, `release`, `review`, `run`, `utils`, `verification`, `sch` |
| [`demo/`](demo/README.md) | Films and pictures of AutoPCB made from real routing runs. | `autopcb`, `core`, `PySide6`, `ffmpeg` | `core`, `verification` |
| [`pcb/`](pcb/README.md) | PCB routing and board-editing tools; `net_routing/` is the autoroute engine. | `core`, `review`, `run`, `bga_fanout`, `pcbnew`, `rust_alloc` | `autopcb`, `core`, `review`, `verification` |
| [`release/`](release/README.md) | Factory review set, factory documents and the technical attachment. | `core`, `pcbnew` | `core`, `verification` |
| [`review/`](review/README.md) | Review gallery rendering, packaging and routing-progress records. | `core`, `pcb`, `PIL`, `pcbnew`, `pypdfium2` | `core`, `pcb`, `verification` |
| [`run.py`](run.py) | Run AutoPCB project tools without leaving Python caches in the project. | `core/launcher` | Command line, `autopcb`, `pcb`, `demo`, `pcb/net_routing`, `verification` |
| [`sch/`](sch/README.md) | Schematic presentation tools. | `core` | `core` |
| [`utils/`](utils/README.md) | Documentation build tools: Markdown to PDF. | `core`, `PySide6`, `fitz`, `markdown_it` | `core`, `verification` |
| [`verification/`](verification/README.md) | Unit tests and audit tools, including the code-rules audit and its baseline. | `autopcb`, `core`, `demo`, `pcb`, `release`, `review`, `run`, `utils`, `PIL`, `PySide6`, `pcbnew`, `wx` | `core` |
