# core

The helpers the other packages share: finding a native KiCad project and its support files, guarded and atomic board writes, bounded native-command execution, console output, source-bound edit campaigns for schematics and libraries, and the `launcher` that dispatches the `run.py` commands.

## File Structure

| File | Relevance | Dependencies | Used by |
| --- | --- | --- | --- |
| [`__init__.py`](__init__.py) | The helpers every other package shares. | None | None |
| [`campaign_cli.py`](campaign_cli.py) | Create, preview, and apply source-bound KiCad edit campaigns. | `kicad_campaign`, `paths`, `pcb/route_validation`, `pcb_io`, `project`, `replace_file`, `toolchain`, `pcbnew` | `launcher`, `verification` |
| [`compat.py`](compat.py) | Stand-ins for Python 3.10+ features, since KiCad's macOS bundle ships Python 3.9. | None | `launcher`, `library_campaign_cli`, `library_edits`, `pcb_io`, `autopcb`, `pcb`, `pcb/net_routing`, `utils`, `verification` |
| [`console.py`](console.py) | Readable, bounded terminal output; raw records are an explicit opt-in. Ends a command that refuses with one message. | None | `launcher`, `pcb`, `pcb/net_routing`, `utils`, `verification` |
| [`export_helpers.py`](export_helpers.py) | Small helpers for exports: file hashes, JSON records and input checks. | None | `project`, `autopcb`, `review`, `verification` |
| [`kicad_campaign.py`](kicad_campaign.py) | Plan precise, source-preserving edits described by JSON campaigns. | `kicad_sexpr`, `paths`, `project`, `replace_file` | `campaign_cli`, `library_campaign_cli`, `library_edits`, `library_validation`, `pcb`, `pcb/net_routing`, `verification` |
| [`kicad_editor.py`](kicad_editor.py) | Find a board that is open in KiCad's PCB editor, read it and let KiCad load it again. | `kicad_ipc`, `paths` | `pcb`, `verification`, `autopcb`, `pcb/net_routing` |
| [`kicad_ipc.py`](kicad_ipc.py) | Exchange messages with a running KiCad through its API socket. | None | `kicad_editor`, `verification` |
| [`kicad_sexpr.py`](kicad_sexpr.py) | Read KiCad S-expressions while preserving the original source text, and keep the forms of the texts read last. | None | `kicad_campaign`, `library_edits`, `library_validation`, `project`, `autopcb`, `demo`, `pcb`, `pcb/net_routing`, `verification` |
| [`launcher.py`](launcher.py) | Dispatch AutoPCB checks, review tools, and guarded editing utilities. Splits the tests into shards by the recorded times of the slow modules. | `campaign_cli`, `compat`, `console`, `library_campaign_cli`, `paths`, `pcb`, `pcb/branch_widths`, `pcb/drag_routed_footprints`, and others | `autopcb`, `run`, `verification/test_launcher.py` |
| [`library_campaign_cli.py`](library_campaign_cli.py) | Preview and explicitly apply source-bound local KiCad library campaigns. | `compat`, `kicad_campaign`, `library_edits`, `library_validation`, `replace_file`, `toolchain` | `launcher`, `verification` |
| [`library_edits.py`](library_edits.py) | Plan library edits and fingerprint their design dependencies. | `compat`, `kicad_campaign`, `kicad_sexpr`, `paths` | `library_campaign_cli`, `verification` |
| [`library_validation.py`](library_validation.py) | Validate a planned library file using the installed KiCad CLI. | `kicad_campaign`, `kicad_sexpr`, `toolchain` | `library_campaign_cli`, `verification` |
| [`native_command.py`](native_command.py) | Run headless native tools with complete, bounded failure diagnostics. | None | `autopcb`, `pcb`, `pcb/net_routing`, `verification/test_native_command.py` |
| [`paths.py`](paths.py) | Locate AutoPCB support files beside a native KiCad project. | None | other modules here, `autopcb`, `pcb`, `pcb/net_routing`, `review`, `utils`, `verification` |
| [`pcb_io.py`](pcb_io.py) | Guarded, atomic PCB writes without overwriting unrelated files. | `compat`, `replace_file`, `pcbnew`, `wx` | `campaign_cli`, `autopcb`, `pcb`, `pcb/net_routing`, `review`, `verification`, `verification/test_pcb_io.py` |
| [`project.py`](project.py) | Resolve related KiCad documents and fingerprint the native project tree. | `export_helpers`, `kicad_sexpr`, `paths` | `campaign_cli`, `kicad_campaign`, `launcher`, `autopcb`, `demo`, `pcb`, `pcb/net_routing`, `verification` |
| [`replace_file.py`](replace_file.py) | Put a finished temporary file in the place of a user's file and keep its permissions. | None | `campaign_cli`, `kicad_campaign`, `library_campaign_cli`, `pcb_io`, `autopcb`, `pcb`, `pcb/net_routing`, `sch`, `verification/test_replace_file.py` |
| [`toolchain.py`](toolchain.py) | Discover installed KiCad-related capabilities without opening a design. | None | `campaign_cli`, `launcher`, `library_campaign_cli`, `library_validation`, `autopcb`, `pcb`, `pcb/net_routing`, `review`, `verification`, `verification/test_toolchain.py` |
