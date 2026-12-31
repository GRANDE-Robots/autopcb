# AutoPCB results layout

This page lists the folders and files AutoPCB writes under a workspace's `results/` directory, which command writes each, and where the output folders you choose end up.

## Workspace

A workspace is one folder with `config/`, `data/` and `results/` beneath it. It is the folder given with `--workspace`, or the current folder. The desktop and `serve` of an installed AutoPCB use the per-user workspace instead of the current folder. Commands keep their results inside it, except for the paths you pass with `--output` ([`workspace.py`](../scripts/autopcb/workspace.py), [`paths.py`](../scripts/core/paths.py)). Two other places are used. Private working copies go in folders named `autopcb-*` in the system's temporary directory and are removed afterwards. The per-user AutoPCB folder holds the certificate and access token of `serve`, and in `Modules` the compiled Python modules of the workers that run in KiCad's Python ([`worker_modules.py`](../scripts/autopcb/worker_modules.py)); AutoPCB makes these again when they are missing.

In this repository `.gitignore` lists `/results/` and `/config/campaigns/`. The patterns are anchored to the repository root, so they cover a workspace only when the workspace is the repository root. `config/projects/`, where the routing policies live, is not ignored.

Several folders are named by a project key. The key is the board file name without its suffix when the board sits at `results/projects/<name>/`. For a board anywhere else it is the sanitized name, a hyphen and 16 hexadecimal digits of a hash of the board path, for example `My-Board-v2-2edcae959b804711`. The same key names `config/projects/<key>/`, `data/projects/<key>/` and `config/campaigns/<key>/`.

```
results/
  proposals/<proposal_id>.json
  sources/<proposal_id>/source-NN.<pdf|html|bin>, sources.json
  projects/<name>/<name>.kicad_pro and the rest of the native project
  jobs/<project>/
    verification.json
    autoroute/<run_id>.json, active.lock, preimages/
  exports/<project>-draft/ and <project>-checked/
  serve/pairing-link-<port>.txt
```

## What each command writes

| Command | Writes | Location |
| --- | --- | --- |
| `propose` | The proposal | `results/proposals/<proposal_id>.json`, or the file given with `--output` |
| `lookup-sources` | Downloaded source documents | `results/sources/<proposal_id>/`, or the folder given with `--output` |
| `create` | A native project and its routing policy | `results/projects/<name>/` or the folder given with `--output`, and `config/projects/<key>/autopcb.json` |
| `configure-layout` | The routing policy | `config/projects/<key>/autopcb.json` |
| `verify` | The verification report | `results/jobs/<project>/verification.json` |
| `review draft` | An unfilled electrical review report | `data/projects/<project>/electrical-review.json`; an existing file is never replaced |
| `review attach` | The review pointer, with the report's SHA-256 | `results/projects/<name>/autopcb.project.json` |
| `route` | A run record and a lock file; the routing policy when the project has none | `results/jobs/<project>/autoroute/`, and `config/projects/<key>/autopcb.json` |
| `apply` | The board, a recovery copy and the run record | `results/projects/<name>/` board file, and `results/jobs/<project>/autoroute/` |
| `undo` | The same three as `apply` | The same places |
| `export` | A package folder | `results/exports/<project>-draft/` or `-checked/`, or the folder given with `--output` |
| `qualify` | A complete workspace of its own | The new folder given with `--output` |
| `placement-study` | Nothing in the workspace. The report goes to standard output and, with `--output`, to a file. | The file given with `--output` |
| `benchmark` | Nothing. The command has no `--output`. The report goes to standard output. | None |
| `doctor` | Nothing in the workspace. With `--output`, a JSON report. | The file given with `--output` |
| `discover`, `inspect`, `compare` | Nothing | None |

`serve` and `desktop` run these same commands, so their output lands in the same places. When the output of `serve` is not a terminal, it also writes its pairing link, which holds the access token, to `results/serve/pairing-link-<port>.txt`, readable by its owner only, and deletes the file when it stops. The desktop's Save requirements button also writes `data/requirements.txt`. While its field holds a text that this file lacks, the desktop keeps that text in `data/requirements.draft.txt`, which no command reads. `campaign` writes edit campaigns to `config/campaigns/<key>/`, outside `results/`.

Every command prints one JSON report to standard output. While `verify` or `export` runs, it also prints a `stage` record to standard error for each step, with a message such as `Step 2 of 3: board check`. While `route` runs, it also prints its progress to standard error, one JSON record per line: a `stage` with a message, a `search` or `round` with the open connections of the saved board and of the best preview so far, and a `step` when the round begins another part of its work: `plan`, `draw`, `search` (a `total` of searches at the same time), `again` (open connections once more) or `check`, and `pair` and `pads` for a differential pair. A `search` record has the number of its round in `round` and the highest number that this run can reach in `last_round`; that of a differential pair has neither. `plan`, `draw` and `again` are repeated from net to net, at most once a second: `done` is the number of the net that is worked on, out of `total`, and `turn` is the pass of `plan`. It exits with 0 for a finished action, 2 for a blocked, stalled, interrupted, failed or incomplete one, and 130 for a cancelled one ([`cli.py`](../scripts/autopcb/cli.py)). When a `route` that had started a run record is cancelled or fails, its report names the record in `resume_run_id`.

The report of `inspect` tells in `schematic` whether the project has a saved schematic, which `route` needs. Its `geometry` has the number of `open_connections`, counted with the copper fills as saved, and `older_format`, which is `true` when an older KiCad saved the board. `kept_preview` is `null`, or the newest routing preview of an earlier run that has fewer open connections than the saved board and that `compare` and `apply` still accept: its `run_id`, `status`, `saved_board_opens`, `best_preview_opens`, `keep_placement` and the UTC time `ended_at`. A run that still goes on is left out. `undo` is `null`, or the `apply` that wrote the saved board: the time `applied_at` and the copy of the board before in `preimage`.

## results/proposals/

`propose` writes `results/proposals/<proposal_id>.json`. The proposal ID is the SHA-256, as 64 hexadecimal digits, of the proposal's canonical JSON text ([`design.py`](../scripts/autopcb/design.py)). Running `propose` again with the same requirements finds the same file and leaves it. If a file with that name holds a different proposal, the command fails with "Stored proposal differs from the current result".

With `--output FILE` the proposal goes to that file instead and nothing is written under `results/proposals/`. The file must not exist and its folder must. `--schematic-draft FILE` also writes a draft schematic to a new file, only when the proposal status is `proposed`.

## results/sources/

`lookup-sources PROPOSAL` downloads the public source URL of each part in a proposal. It writes `results/sources/<proposal_id>/` (or the folder given with `--output`, which must be new under an existing folder) with:

- `source-01.pdf`, `source-02.html` and so on, numbered over the sorted source URLs. The suffix is `.pdf` for a PDF, `.html` for text that starts with `<`, and `.bin` otherwise.
- `sources.json`, the `source_lookup` report with each file name, URL, final URL and SHA-256.

A proposal needs between 1 and 24 distinct sources. If anything fails, the folder is not created ([`research.py`](../scripts/autopcb/research.py)).

## results/projects/\<name\>/

`create` writes the native project here, with `--name NAME` choosing the folder name. The default name is the proposal's design name. A name has 1 to 64 characters, starts with a letter or digit, and uses letters, digits, spaces, dots, hyphens and underscores. It may not end in a space or a dot. The folder must not exist. It is built in a hidden staging folder (`.autopcb-stage-*`) and renamed on success, so a failed build leaves nothing behind and removes the policy it wrote ([`jobs.py`](../scripts/autopcb/jobs.py)).

Observed files, with `<name>` the folder name:

| File | What it is |
| --- | --- |
| `<name>.kicad_pro`, `<name>.kicad_pcb`, `<name>.kicad_sch`, `<name>.kicad_dru` | The native project, board, schematic and design rules. |
| `<name>.kicad_prl` | KiCad's local state file for the project. AutoPCB code does not mention it, and `.gitignore` ignores it. |
| `autopcb.project.json` | The project profile: proposal ID, requirements, supply voltage, copper layer count, differential pairs, assumptions and `high_speed_reviewed`, plus the `electrical_review` pointer once `review attach` has run. |
| `design-proposal.json` | A copy of the approved proposal. |
| `fp-lib-table`, `sym-lib-table` | Library tables. |
| `libraries/AutoPCB.kicad_sym` | The generated symbols. |

`apply` later replaces the `.kicad_pcb` file here after its checks pass. `create` writes the policy outside this folder, to `config/projects/<key>/autopcb.json`.

## results/jobs/\<project\>/

This folder holds the records of jobs run on one project. It is `ProjectStorage.results` in [`paths.py`](../scripts/core/paths.py).

### verification.json

`verify` writes `results/jobs/<project>/verification.json` and replaces it in one step on every run. It holds the source hashes, the native ERC and DRC findings, the reference screen, the blockers and the toolchain. Its `status` is `native_passed` or `blocked`. `hardware_validation` is `pending` and `production_approved` is `false`. The command's own output adds a `report` field with the path. `qualify` also writes `initial-verification.json` here, the report taken before routing.

### autoroute/

`route` writes `results/jobs/<project>/autoroute/`. The folder holds:

| Entry | What it is |
| --- | --- |
| `<run_id>.json` | The run record. The ID is 32 lowercase hexadecimal digits. The `route` report names the file in `record`. |
| `active.lock` | A lock file. A run holds it while it writes. A second run, or a repair tool, that still finds it held when its wait time ends stops with "Another AutoPCB run is active". |
| `preimages/<UTC time>-<name>.kicad_pcb` | The board as it was before an `apply` or an `undo`, one file for each. |
| `preimages/<UTC time>-<name>.json` | What `undo` needs to know about the copy of the same name: the `action`, its `time`, the `run_id`, the SHA-256 of the board before and after in `before_sha256` and `after_sha256`, and for an `apply` the `run` record as it was before, with the time that it was written, in `run_written_s`. It is written before the board is replaced. |
| `preimages/net-alias-<32 hex digits>.json` | The recovery copy of a net-alias reconciliation, written by `run.py pcb sync-net-aliases`. |

`route --resume RUN_ID` continues the same record. `route --renew RUN_ID` rechecks the preview and rebuilds its queue in a new record with a new ID and leaves the old one. The record is replaced atomically through a temporary file named `.autoroute-*.tmp` in the same folder ([`runner.py`](../scripts/pcb/net_routing/runner.py)).

#### Run record

The record is one JSON file. Its top-level keys include `schema` (1), `run_id`, `status`, `keep_placement`, `saved_board_opens`, `best_preview_opens`, `open_items`, `accepted_preview_batches`, `attempted_rounds`, `blocked_nets`, `baseline_blockers`, `queue`, `last_result`, `reference`, `elapsed_seconds`, `checkpoint`, `moved_parts`, `coupled_pairs`, `pairs_as_tracks`, `rules_left_to_kicad`, `policy_notes`, `resource_limits`, `search_limits`, `progress_samples`, `target_attempts` and `take_back`. `status` is one of:

| Status | Meaning |
| --- | --- |
| `running` | A run holds the lock, or was stopped before it could write another status. |
| `paused` | The round limit was reached and work remains in `queue`. |
| `preview_zero_opens` | The best preview has no open connections and no work is queued. |
| `stalled` | The queue is empty and opens remain. `route` exits with 2. |
| `interrupted` | The run was stopped, on Linux and macOS also by its memory budget. The last saved checkpoint is kept. |
| `resource_blocked` | A step ran out of memory. The last saved checkpoint is kept. |
| `failed` | An error ended the run. The last saved checkpoint is kept. |

`open_items` lists what the best preview still leaves open. Each entry has the two ends that a missing connection would join, with the `uuid`, the `description` and the position `pos` in mm that KiCad reports for each. KiCad lists at most 499 of them; `saved_board_opens` and `best_preview_opens` count all. The report of `compare` gives them under `after.open` as lines with `start`, `end` and `label`. A connection between two zones, or between two pieces of one zone, has no place of its own and no line there. `measured` in that report has the number of `open_connections` of the preview and the search time of the run so far in `seconds`, also while the run goes on. Once a round has ended it also has the `errors` and `warnings` of KiCad's board check, apart from open connections, each as the number before and after.

`moved_parts` lists the parts whose place in the best preview differs from the saved board. A run writes it when it ends, so the record of a stopped run can lack it. Each has its `ref`, the distance `shift_mm` in mm, the turn `turn_deg` in degrees and `locked`, which tells whether it is locked in KiCad. The reports of `compare`, `apply` and `placement-study` use the same list.

`coupled_pairs` lists the differential pairs with an open net when the run began: those that the project's `autopcb.project.json` declares, and those that KiCad knows by their names when `working_scope` leaves out both nets. Each has its two `nets` and the dimensions that their net classes and custom rules give a pair: the track width `width_nm`, the gap between the tracks `gap_nm`, the clearance `between_nm` the two tracks, the clearances `mate_nm` between the two nets and `clearance_nm` to other nets before custom rules, and in `vias_nm` the `size` and `drill` of a via, its `clearance` to other nets, the least `pitch` between the centres of two vias and the least distance `to_mate` from a via's centre to the other net's track, all in nm. Before the other rounds, each pair in turn gets a round of its own that joins its parts with two tracks side by side. `legs` lists what was drawn: the parts that a leg runs `from` and `to`, the number of `vias` in each net and the length of both tracks in `lengths_mm`. `unreached` names the parts that no leg reaches and that are more than 3 mm from the legs, also those with a pad of only one of the two nets, each with the reason; the run leaves them to you, because single tracks that long would not be a pair. More rounds then join the other pads that the legs leave open, each net with tracks of its own that are as wide as those of the pair. `pending` is `true` while the pair waits for such a round. The rounds of the pairs count neither toward `--rounds` nor in `attempted_rounds`. When there is no leg, `reason` says why, as `blocked_nets` does for each net of the pair. `retry_above_s` is the time limit in s above which a resumed run tries the pair again: the limit of the last try when its time was up, 0 when it stopped with an error, and otherwise null. With legs, `blocked_nets` names a net that still has an open pad, and the `unreached` parts if there are any.

`pairs_as_tracks` lists the pairs of nets, by their names, that the run drew as ordinary tracks, each as its two names. The names of a pair differ only in + and -, P and N, or P and M near their end, such as `USB_D+` and `USB_D-`. To have such a pair drawn side by side, declare it in `autopcb.project.json`, together with `"high_speed_reviewed": true`, and start a new run. For names in + and -, or in upper-case P and N, a net class of its own is enough. The names cannot tell a pair from nets like `BAT+` and `BAT-`. The report of `compare` has the same list, and in `pairs_side_by_side` the two nets of each pair with `legs`.

`rules_left_to_kicad` lists the names of the custom rules for track width, clearance, hole clearance and pair gap that ask what a search cannot know. KiCad's check applies them, so a run can lose connections to them. The report of `compare` has the same list.

`policy_notes` lists, in plain words, the keys of the routing policy that this run ignores.

`last_result` holds the last round's `nets`, `outcome` and `attempts`. In an attempt, `joint_plan` reports the plan made for all nets of the request together ([`joint_plan.py`](../scripts/pcb/net_routing/joint_plan.py)): its `status` (`converged`, `partial`, `not_converged` or `skipped`), the net `order`, the `left_out` nets of a partial plan and the `left_open` nets that it joins in part, `routed_all_nets`, which tells whether the detailed search connected all of them, and the contested nets and area when it did not settle. It is null when no plan was made. The first rounds after those of the pairs plan the whole board of a new or renewed run this way, on a coarse grid and then on a finer one, and keep the connections that fit. Each is repeated until it no longer helps. Rounds follow that take new copper back around an open connection and plan it again, in turn with ordinary ones. For these, `nets` lists the nets that lost copper. `take_back` in the record is null when the run has no such rounds. Otherwise `next` tells whether such a round has the turn, `tries` counts the tries of each connection by the `uuid` of its two ends, without one that would have helped but gave way to a better one of the same round, `seen` lists digests of the copper left by the tries on the present preview, and `failed` counts the failures in a row, or is 3 when nothing new can be taken back. The first rounds are left out when one net or fewer can be scheduled, when even one grid step per track over the whole board exceeds both `route.max_cells` and `recovery.max_cells`, and with `--single-net-search`. When native checks reject the tracks of such a round, the tracks that pass together are kept and the last entry of `rejected_candidates` lists the `nets` left out in whole or in part. `cut_off` names the nets a first search failed on that parts, keepouts and their own copper leave no way through; they go straight to repairs.

The `route` command exits with 0 for `paused` and `preview_zero_opens` and with 2 otherwise ([`autoroute_cli.py`](../scripts/pcb/net_routing/autoroute_cli.py)).

#### Checkpoints

The `checkpoint` object inside the record is the retained candidate board. It holds `candidate_sha256`, `candidate_zlib_base64` (the whole candidate board, zlib-compressed and base64 encoded, at most 128 MiB before compression), `inputs` (the SHA-256 of every source file), `tools` (the SHA-256 of the tool files) and `policy` (the SHA-256 of the routing policy). A resume refuses a checkpoint whose inputs or policy differ from the files on disk. A renew accepts changed tool hashes and revalidates the board ([`controller.py`](../scripts/pcb/net_routing/controller.py)).

`apply` and `undo` are the only steps that change the board. `apply` rechecks the files, the protected geometry and that KiCad does not hold the board with other content, copies the board to `preimages/<UTC time>-<name>.kicad_pcb`, for example `20261225T100603Z-board.kicad_pcb`, then saves. The report names the copy in `preimage`, and `shown_in_kicad` tells whether the KiCad window that has the board open loaded the new file (`null` without one). After `false`, choose File > Revert in KiCad: its window still shows the old board, and saving there would put it back. `record_error` is `null`, or says why the run record could not be updated after the board was saved, for example on a full disk. The routing is in the board then, but this run cannot be resumed; start a new preview to route further.

`undo` puts the board from before the last `apply` back, and called again the one before that, as long as each copy leads to the next. It saves with the same steps as `apply`: it takes `active.lock`, stops when KiCad holds the board with other content, copies the board that it replaces to `preimages/`, replaces the file in one step, and lets an open KiCad window load it. It changes only the `.kicad_pcb` file. It works only while the saved board is, byte for byte, the one that `apply` wrote. After any later change it says so, names the copy and changes nothing. `undo COPY` undoes only the apply that kept this copy. The report has the `status` `undone`, the `run_id` and the time `applied_at` of the apply, the copy that was put back in `restored`, and `preimage`, `shown_in_kicad` and `record_error` as after an apply. The run gets its record from before the apply back, so its preview can be applied again; a run that has found another board since keeps its record.

A copy without a `.json` file of the same name is from an older AutoPCB, and `undo` does not know it. `undo` still works when the whole workspace was moved. A project that was renamed, or moved in any other way, gets another key, so its copies stay in the folder of the old one. In both cases close KiCad and copy the file over the board yourself.

A full disk, or a write-protected folder or board file, stops `apply` and `undo` with an `error` that says which it is, whether the board was changed and what to do. After freeing space or making the folder or file writable, the same command works when the board was not changed. When it was changed, load and check it first: a second `undo` goes back one Apply further. A copy of the project is another project to AutoPCB, without the earlier boards, so `undo` cannot work in it. For a folder that cannot be made writable, copy the project folder to one of your own, then copy the kept board, which `inspect` names in `undo.preimage`, over the board in that copy.

## results/exports/

`export` writes a package folder. The default is `results/exports/<project>-draft` with `--draft` and `results/exports/<project>-checked` without it. A later package gets a number after its name, for example `<project>-draft-2`. `--output FOLDER` chooses another folder, which must not exist. The package is built in a hidden staging folder and renamed on success. Without `--draft` the export stops at any blocker with "Manufacturing export blocked" and creates no folder ([`jobs.py`](../scripts/autopcb/jobs.py)).

Observed contents:

| Entry | What it is |
| --- | --- |
| `gerbers/<board>-<layer>.<ext>` | One KiCad plot per copper layer, mask, paste and silkscreen side, and the board edge, plus `<board>-job.gbrjob`. |
| `drills/<board>-PTH.drl`, `drills/<board>-NPTH.drl` | The Excellon drill files of the plated and the unplated holes. A board with blind or buried vias has one more for each pair of layers, for example `<board>-front-in1.drl`. |
| `bom.csv` | The bill of materials with the fields Reference, Value, Footprint, Manufacturer, MPN and DNP. |
| `placements.csv` | Part positions in mm, without parts marked DNP. |
| `schematic.pdf`, `assembly.pdf` | The schematic, and an assembly drawing in black and white that fills the page. |
| `evidence/erc.json`, `evidence/drc.json`, `evidence/reference.json` | The native check reports and the reference screen. |
| `evidence/rules.json` | Present when the project has custom rules. Its `blocker` says why KiCad cannot read them, or is `null`. |
| `evidence/electrical.json` | Present only when the project's electrical review report is accepted. |
| `manifest.json` | The manifest. |

`manifest.json` has `kind` `manufacturing_package`, `status` of `draft` or `design_checked`, the `blockers`, the `inputs` hashes, `manufacturing_board_sha256`, the `toolchain` and an `artifacts` map from each file's path to its SHA-256. `hardware_validation` is `pending` and `production_approved` is `false`. The manifest does not list itself. KiCad refills the copper zones of a private copy before it plots, so the copper can differ from old fills in the saved board; `manufacturing_board_sha256` is the hash of that copy.

## Output folders you choose

### qualify

`qualify --output FOLDER` creates `FOLDER` and fails if it exists. The folder is a complete workspace, and the command runs both reference designs, `Temperature Sensor` and `USB Breakout`, inside it ([`qualification.py`](../scripts/autopcb/qualification.py)).

```
FOLDER/
  qualification.json
  data/<name>.txt
  config/projects/<name>/autopcb.json
  results/projects/<name>/              as above
  results/jobs/<name>/initial-verification.json, verification.json
  results/jobs/<name>/autoroute/        run records, lock, preimages
  results/exports/<name>-draft/         as above
```

`qualification.json` is written when the run starts with `status` `running` and replaced after every stage. The final `status` is `reference_checks_passed`, `qualification_incomplete`, `blocked` or `cancelled`. It records the host, the toolchain, the search budget, each case and its outcome. `hardware_validation` is `pending` and `production_approved` is `false`. A case passes when its saved board has no open connection, KiCad's checks find nothing and only the electrical review is missing, which a person has to make. The command exits with 0 when every case passed, with 2 for `qualification_incomplete` and `blocked`, and 130 for `cancelled`.

### placement-study

The study routes private copies of the board in a temporary folder and removes them afterwards. The report goes to standard output. `--output FILE` also writes it to a new JSON file and fails if the file exists or its folder does not. The report `kind` is `placement_study`.

`limits` says what no route can do while every part stays where it is saved:

| Key | Meaning |
| --- | --- |
| `routability` | Grid step in mm, the nets with no path as placed, and for each such net its groups of reachable pads and the blockers. |
| `cuts` | The bottlenecks too narrow for the nets that must cross them, described below. |

`cuts` has the grid `step_mm` and track `pitch_mm` in mm and the judged `nets`. `certificate` is the rectangle with the largest bound, or null: its `region` in grid cells (left, top, right, bottom), the `crossing` nets, the `capacity` in tracks and `unroutable_at_least`, the number of nets that cannot all be routed. `region_mm` is the same rectangle in board mm and `verified` says the recount from the region alone agreed. `family` holds the `regions` whose bounds add up, the union of their `crossing` nets, the summed `capacity` and its own `unroutable_at_least`, never below the single certificate's; `family_verified` says every region recounted. `relief` lists the `parts` (one reference or a pair) whose absence lowers the single bound, with the recounted `unroutable_at_least`. A board whose masks would exceed the cell limit is searched on a coarser grid: `step_mm` is that grid and `coarsened_from_mm` the step asked for. `explanation` restates the result in plain sentences: any coarser grid, the crowded area in mm, the nets that cannot all fit, the family's total when larger, and the parts to move.

No certificate does not mean a board is routable.

### benchmark

`benchmark` has no `--output`. Each arm runs on a private copy in a temporary folder that is removed afterwards. The `routing_benchmark` report with wall time, sampled peak memory in bytes and open counts goes to standard output only.

### Other explicit paths

`propose --output FILE`, `doctor --output FILE` and `placement-study --output FILE` write one new JSON file each. `create --output FOLDER` and `export --output FOLDER` create a new folder. `lookup-sources --output FOLDER` creates a new folder under an existing one. A file or folder that already exists is never overwritten.

## Temporary files

While a command runs you may see these. They are removed or replaced when it finishes.

| Name | Where | Written by |
| --- | --- | --- |
| `.autopcb-stage-*` | Beside the target folder | `create`, `export`, `lookup-sources` |
| `.autopcb-report-*` | Beside the target report | `verify`, `qualify` |
| `.autoroute-*.tmp` | `results/jobs/<project>/autoroute/` | `route` |
| `autopcb-route-*` | The system temporary folder | `route`, `placement-study` and `qualify`, for the search and its private copies of the project |
| Other `autopcb-*` folders, such as `autopcb-net-plan-*` | The system temporary folder | Every command, for its private copies of the project and its results |
| `autopcb-desktop-*` | The system temporary folder | The desktop, for its jobs, until it closes |
| `autopcb-serve-*` | The system temporary folder | `serve`, one folder for each job, until the job ends. A server that is stopped waits for that |

One folder outlives the run. `autopcb-cut-relief/` in the system temporary folder holds the router's cut relief, one JSON file per placement, so later recovery processes skip the search. It keeps the 512 most recently used files, and deleting it is always safe.

## Tools that write beside the project

The tools run through `scripts/run.py` do not use the workspace folders. When no workspace is bound to the process they use the legacy layout, which is `autopcb/` beside the KiCad files if that folder exists, otherwise the project folder itself, followed by `results/`. They write, for example:

- `results/autoroute/<run_id>.json` and `results/autoroute/preimages/` from the autoroute, cleanup and repair tools.
- `results/width_repair.json` from `run.py pcb repair-widths`.

Reading an earlier result checks the workspace folder first and uses the legacy folder only when it alone has the file.
