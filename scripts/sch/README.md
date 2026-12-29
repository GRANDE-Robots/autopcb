# sch

Small tools that tidy one saved KiCad schematic without changing its nets. Run them from the repository root as `python scripts/run.py --project PROJECT schematic ACTION`; `sch` is short for `schematic`. Without `--apply` an action only reports what it would change.

| Action | What it does |
| --- | --- |
| `format` | Indents every line by its nesting depth. Nothing but leading whitespace, trailing whitespace and line ends changes. |
| `labels-deduplicate` | Removes a label when another one of the same kind and name is on the same wire. |
| `labels-orient` | Turns a left-facing global label on the wire at the right end of a horizontal two-pin part `R…` or `C…` to face right, so that its text does not lie over the part. A label at the left end of its wire stays, unless it is on the pin of the part. |
| `no-connects` | Moves a no-connect marker that is exactly 1.27 mm off a pin onto that pin. |
| `sync-one LIBRARY --embedded-name NAME --library-name NAME` | Copies one symbol, as it is embedded in the schematic, over the same symbol in a `.kicad_sym` file. |

## Limits

- An action works on one file, the project's top sheet. For another sheet, pass that file: `--project path/to/sheet.kicad_sch`. Save and close it in KiCad first; the tools do not check that. Run KiCad's electrical rules check afterwards.
- `labels-deduplicate` keeps more than one label where each does more than name the wire: it joins wires that cross without a junction, sits on a pin that lies inside the wire, holds a wire end that is bare without it, or assigns a net class. It also leaves every label on a wire that has a global label with 0.01 mm text. Where wires are drawn on top of each other, KiCad can report one more bare wire end afterwards; the nets stay the same.
- `labels-orient` does not move the intersheet references of a label. Local and hierarchical labels stay as they are.
- `no-connects` stops with one message, exit status 2 and an untouched file at the first marker that it cannot place: one that is not on a pin, a wire end or a sheet pin and has 1.27 mm away either no pin, several pins, or a pin that is connected to another pin. Move such a marker in KiCad. The tool does not check whether the pin it moves a marker to has a label, so read the list first.
- `sync-one` takes an absolute library path. It compares text, so a symbol that differs only in its indentation is reported as changed. A symbol name that does not exist ends in a Python traceback, and the library stays untouched.

## File Structure

| File | Relevance | Dependencies | Used by |
| --- | --- | --- | --- |
| [`__init__.py`](__init__.py) | The schematic tools, run as ``python -m sch.<name>``. | None | None |
| [`deduplicate_labels.py`](deduplicate_labels.py) | Remove redundant same-net labels, keeping connectivity. | `schematic_io`, `schematic_reader` | `orient_passive_labels`, `repair_no_connects`, `core`, `verification/test_schematic_tools.py` |
| [`normalize_indentation.py`](normalize_indentation.py) | Re-indent KiCad S-expression files by nesting depth. | `schematic_io` | `core`, `verification/test_schematic_tools.py` |
| [`orient_passive_labels.py`](orient_passive_labels.py) | Point labels outward on the right of horizontal R/C parts. | `deduplicate_labels`, `schematic_io`, `schematic_reader` | `core`, `verification/test_schematic_tools.py` |
| [`repair_no_connects.py`](repair_no_connects.py) | Repair no-connect markers displaced one grid cell from a pin. | `deduplicate_labels`, `schematic_io`, `schematic_reader` | `core`, `verification/test_schematic_tools.py` |
| [`schematic_io.py`](schematic_io.py) | Exact reads, atomic writes and digests of KiCad text files. | `core/replace_file` | other modules here |
| [`schematic_reader.py`](schematic_reader.py) | Read objects, placed symbols and pins from schematic text. | None | `deduplicate_labels`, `orient_passive_labels`, `repair_no_connects` |
| [`sync_single_symbol.py`](sync_single_symbol.py) | Copy one embedded symbol back to its library. | `schematic_io` | `core`, `verification/test_schematic_tools.py` |
