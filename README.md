# AutoPCB

## Overview

AutoPCB for KiCad® routes the open connections of a board on a private copy, lets KiCad's own rule check judge every step, and changes your board only when you press Apply.

**Install:** see [Installation](#installation). **Start:** AutoPCB in the Start menu, in Applications or in the application menu; from the source tree, `autopcb desktop`. **Test:** `python scripts/run.py --project . test` in the source tree; see [Software tests](#software-tests).

[![KiCad with an unrouted board, AutoPCB routing a copy of it, and KiCad showing the routed board](docs/media/kicad-session.gif)](docs/media/kicad-session.mp4)

<sub>Board: KiCad demo pic_programmer by J-P Charras and the KiCad developers, routing changed. Board and film: [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/), see the [credits](docs/media/README.md).</sub>

1. Place the parts in KiCad. Draw the tracks that matter to you, lock them, and save.
2. Press the AutoPCB button in KiCad, or open the project in AutoPCB, and choose **Preview routing**.
3. Compare the result with your board. **Apply preview** saves it, and the open KiCad window loads it.

The button needs a setup, once: choose Tools > Show an AutoPCB button in KiCad in AutoPCB, turn on Preferences > Plugins > Enable KiCad API in KiCad, and open the PCB editor again. The reload needs the same KiCad setting; without it, close the board in KiCad before you apply.

It runs on your own computer under Windows, macOS or Linux, needs no account and uploads nothing. It is free software under the GPL, version 3 or later.

### Results on KiCad's demo boards

Each board was stripped of its tracks and vias, kept its ground pour, and was routed from there with default settings on a 4-core computer (Intel Xeon, 2.1 GHz). All have two copper layers.

| Board | Parts | Pads | Open connections before | after | Search time |
| --- | ---: | ---: | ---: | ---: | ---: |
| ecc83 | 15 | 33 | 14 | 0 | 6 to 7 s |
| sonde xilinx | 25 | 108 | 48 | 0 | 10 to 12 s |
| complex_hierarchy | 68 | 165 | 87 | 0 | 27 to 66 s |
| pic_programmer, with VCC and VPP kept and locked | 63 | 247 | 70 | 0 | 37 to 50 s |
| interf_u | 25 | 379 | 164 | 7, 8 and 11 | 25, 28 and 31 min |

Every run of the first four ended at 0: four runs each of ecc83 and sonde xilinx, eleven of complex_hierarchy and ten of pic_programmer. The runs of complex_hierarchy, interf_u and some others shared the computer with other work. Apart from the connections left open on interf_u, KiCad's rule check, with each project's own settings, finds no more problems of any kind on the routed boards than on the original ones. The search time leaves out reading the board and the checks before and after the search. In the film, made while the screen was being recorded, the search took 66 s and the whole preview 79 s. `python scripts/run.py --project . demo record BOARD.kicad_pro FOLDER` repeats a row; add `--keep VCC --keep VPP` for pic_programmer ([demo tools](scripts/demo/README.md)).

### What it does not do

- It does not calculate the impedance of a differential pair or make its two tracks equally long. It draws them side by side with the pair width and gap of their net class or custom rule, which you set in KiCad, and reports both lengths.
- It does not know every differential pair. Give the two nets a net class of their own. KiCad knows them as a pair when their names end in + and -, or in upper-case P and N; [declare](#evidence-for-a-checked-export) a pair with other names, such as CANH and CANL. A pair in the Default class becomes ordinary tracks unless you declare it. The preview names such a pair only when its names end in + and -, P and N, or P and M; it cannot recognise names such as CANH and CANL. A pair that already has tracks or a pour when a run begins stays as it is.
- It starts no pair tracks at fine-pitch pads that are turned by an angle other than a multiple of 45 degrees. The report of `route` says why a pair stays open.
- It does not finish every crowded board: on interf_u, three default runs of ten rounds left 7, 8 and 11 connections open. A round has a time limit, so two runs on a board that uses it up end differently. AutoPCB marks the connections that stay open, and you can apply what it has or resume the search.
- It does not follow every custom rule of KiCad while it searches. It follows those for track width, clearance and pair gap, and around unplated holes those for hole clearance. The others, such as rules for plated holes, board edges and forbidden items, are applied by KiCad's check, which refuses tracks that break them. Connections near them can stay open. A run stops when KiCad cannot read the rules file.
- It does not know your analog, power or antenna layout rules. Draw such tracks yourself and lock them.
- No board routed with it has been built and measured yet. Review the result as you would review your own.

AutoPCB can also draft a KiCad project from written requirements, but only for two reference circuits, an I²C temperature sensor and a USB Type-B breakout. It exports fabrication packages with a list of what still blocks production. The desktop and the command line do all of this. A phone page checks a board, previews and applies routing, and exports drafts.

The [algorithm guide](docs/algorithm.pdf) explains the search and its limits, and its [editable source](docs/algorithm.md) stays beside it.

## Responsibilities

- Turn requirements and an offline component catalog into a reviewable proposal and a native KiCad project (`propose`, `create`).
- Preview routing and placement on a private copy of an existing KiCad project, and save only a validated improvement (`route`, `compare`, `apply`, `undo`, `placement-study`).
- Check the saved board independently with KiCad: ERC, DRC, schematic agreement and sampled reference copper (`verify`).
- Export checked fabrication packages, and draft packages that list their blockers (`export`).
- Qualify an installation on the reference designs and benchmark routing arms under equal budgets (`qualify`, `benchmark`).
- Run the same jobs from the terminal, the desktop app, and a phone or browser (`autopcb serve`).

AutoPCB does not replace editing in KiCad or engineering review. Production approval and hardware bring-up remain separate.

## Requirements

With an installer you need only KiCad 10. From the source tree:

- Python 3.9 or newer. The parts that read and change boards run in the Python that can import KiCad's `pcbnew`. KiCad's `wx` bindings are needed only to quiet a log notice; a Python that imports `pcbnew` but not `wx` still works.
- KiCad 10 with a Python that can import `pcbnew`. Set `KICAD_CLI` and `KICAD_PYTHON` if the executables need to be selected explicitly. The KiCad version each check used:

  | Check | KiCad |
  | --- | --- |
  | CI on Linux, macOS and Windows | The current KiCad 10 release at the time of the run, not pinned. Each job logs `kicad-cli version` in its install step. |
  | Local Linux runs behind this README | 10.0.9 |
  | Manual Windows installer check (`packaging/check_windows_release.ps1`) | Any KiCad 10 release; the check records the version it found. |

  On Linux, set `KICAD10_FOOTPRINT_DIR` if the footprint libraries are not in KiCad's standard location.
- Optional extras in `pyproject.toml`: `desktop` (PySide6), `phone` (segno, cryptography), `benchmark` (psutil), `docs` (markdown-it-py) and `desktop-build` (PySide6-Essentials, PyInstaller, segno, cryptography).
- Building an installer needs Python 3.14, and Inno Setup 6 on Windows.

## Installation

Install KiCad 10. Then take the file for your system from the [releases](https://github.com/GRANDE-Robots/autopcb/releases). If none is listed there yet, install from the source tree as described below.

- Windows: run the `.exe`. It is not signed; if Windows shows "Windows protected your PC", choose More info, then Run anyway. Start AutoPCB from the Start menu.
- macOS 14.4 or later: open the `arm64` disk image on Apple silicon or the `x86_64` one on Intel, and drag AutoPCB to Applications. If macOS blocks the first start because the app is not notarized, allow it under System Settings > Privacy & Security > Open Anyway.
- Ubuntu 24.04: install the `.deb` with the commands below and start AutoPCB from the application menu. The package takes KiCad 10 from KiCad's archive:

```bash
sudo add-apt-repository ppa:kicad/kicad-10.0-releases && sudo apt update
sudo apt install ./autopcb_*_amd64.deb
```

The installers contain the command line of the [Usage](#usage) section too. On Linux it is `autopcb`. On Windows and macOS, use the program's full path in place of `autopcb`:

```powershell
& "$env:LOCALAPPDATA\Programs\AutoPCB\AutoPCB.exe" --help
```

```bash
/Applications/AutoPCB.app/Contents/Resources/AutoPCB/AutoPCB --help
```

To remove AutoPCB, first switch off Tools > "Show an AutoPCB button in KiCad" if you use it, because the button would stay there without a program to open. Then uninstall it as usual; on Ubuntu that is `sudo apt remove autopcb`. Your KiCad projects stay as they are. The per-user folder stays too, with the boards made from requirements, the kept copies of your boards, the previews, the certificate and token of the phone page, and in `Modules` AutoPCB's compiled Python modules, which it makes again when they are missing: `%LOCALAPPDATA%\AutoPCB`, `~/Library/Application Support/AutoPCB` or `~/.local/share/AutoPCB`. Delete it when you need none of them.

To run from this source tree, install it in a virtual environment, because the wheel also installs top-level packages named `core`, `utils` and `review`:

```bash
python -m pip install ".[desktop,benchmark]"
autopcb doctor
autopcb-desktop
```

`autopcb doctor` checks that a matched KiCad CLI and native worker are available, and reports in `pairing_qr` whether `autopcb serve` can draw its pairing QR code, which needs the `phone` extra. The installers include it.

### Build the desktop installer

```bash
python -m pip install ".[desktop-build]"
python packaging/build_desktop.py --output results/distribution --bundle-only
```

Build on Windows with x64 Python, the `desktop-build` dependencies, and Inno Setup 6. The installer is per-user and adds a Start menu shortcut, which opens the desktop without a console window. On Linux the build also needs `dpkg-dev` and the system libraries of Qt's X11 plugin, such as `libxcb-cursor0`; it names the ones that are missing. On an Intel Mac add `--only-binary cryptography` to the `pip` command, because the newest `cryptography` has no build for it. Every installer carries the license texts of the software in it in a `licenses` folder. The installed desktop loads `%LOCALAPPDATA%\AutoPCB\Workspace` by default; an installed Linux build uses `~/.local/share/AutoPCB/Workspace` (or `$XDG_DATA_HOME`) and macOS uses `~/Library/Application Support/AutoPCB/Workspace`. Use `--workspace` before `desktop` to select an existing workspace.

```powershell
New-Item -ItemType Directory -Path results/windows-release -Force | Out-Null
python packaging/build_desktop.py --output results/windows-release/installer --iscc 'C:\Program Files (x86)\Inno Setup 6\ISCC.exe' 2>&1 |
    Tee-Object -FilePath results/windows-release/build.log
```

Omit `--iscc` to search for the compiler on PATH and in the standard Inno Setup 6 install locations. The output directory must be new. Compiling the installer leaves the Windows runtime checks pending.

## Usage

### Route your first board

1. Take a project with a schematic and a board of the same name, in a folder that you may write to; copy a demo of KiCad first. Place its parts inside the board's outline and save both in KiCad 10.
2. Open the project in AutoPCB. The Route tab shows the board and says how many connections are open, or what is missing.
3. Press **Preview routing**. A small board takes seconds, a dense one many minutes. **Cancel job** keeps the best board so far.
4. The window then says what was routed and what you can do next. **Apply preview** saves the result to KiCad and names the copy of your board that it keeps. **Undo apply** puts that board back.
5. Look the result over in KiCad, and draw the connections that are still open.

### Workspace

| Folder | What goes there |
| --- | --- |
| `config/` | Routing defaults and policies in `config/projects/<project>/`. Edit campaigns live in `config/campaigns/<project>/`. |
| `data/` | Requirements, a component catalog, and project evidence such as stackup and load budgets in `data/projects/<project>/`. |
| `results/` | Proposals, native files in `results/projects/`, downloaded sources in `results/sources/`, run records in `results/jobs/`, and export packages in `results/exports/`. See [results layout](docs/results-layout.md). |
| `docs/` | Product documentation. |
| `scripts/` | Shared jobs, KiCad adapters, and verification tools. |

Requirements default to `data/requirements.txt`. Use [the example requirements](data/requirements.example.txt) or supply a text file; the installers do not contain the example. A custom catalog can go in `data/catalog.json`; a catalog part placed with `"side": "bottom"` is generated on the bottom layer. See [project inputs](data/README.md) for the expected engineering files and migration from `design/`. Generated results and local campaigns are Git-ignored.

### Start from requirements

```bash
autopcb propose data/requirements.example.txt
autopcb create results/proposals/PROPOSAL_ID.json --approve PROPOSAL_ID --name "Control Board"
autopcb verify
```

The [worked example](docs/worked-example.md) follows the temperature sensor through every command with measured results. Review the proposal before choosing its ID. The generated `.kicad_pro`, `.kicad_pcb`, `.kicad_sch`, design rules, and local library references go in `results/projects/Control Board/`. The offline catalog covers an I²C temperature sensor and a full-speed USB Type-B breakout. The USB layout tries a single-layer differential pair and an adjacent ground plane when creating the draft. Its nominal geometry and the limits of the review appear in the proposal. Missing ratings or requirements stay visible. `lookup-sources` retrieves public manufacturer sources named by an approved proposal.

For a new reference design, omit board dimensions to minimize rectangular board area during placement. The catalog sets the minimum and nominal dimensions. Use `at most 32 x 22 mm` for a tighter ceiling or `35 x 25 mm` for an exact size. The fitter includes footprint bodies, courtyards, pads, drills and printed markings. It can slide catalog-authorized groups together with their orientations intact. The create result gives the outline measured from KiCad and lists any moved parts. Imported boards and previously approved proposals keep their specified outlines. Run Route and Verify to measure connectivity on the resulting board.

### Open, preview, and verify a KiCad design

```bash
autopcb discover
autopcb --project "path/to/board.kicad_pro" route --rounds 10
autopcb --project "path/to/board.kicad_pro" apply RUN_ID
autopcb --project "path/to/board.kicad_pro" undo
autopcb --project "path/to/board.kicad_pro" placement-study --rounds 20 --seconds 20
autopcb --project "path/to/board.kicad_pro" verify
autopcb --project "path/to/board.kicad_pro" export --draft
```

Two more commands are for programs that draw a board: `inspect` prints the full geometry of the saved board as JSON, and `compare RUN_ID` that of the saved board and the preview. To look at a preview yourself, open the project in the desktop app. It offers the newest preview of an earlier run again, with Resume and Apply, as long as the project files, the routing policy and AutoPCB itself are the same.

The first `route` of a project without a routing policy writes one to `config/projects/<project>/autopcb.json`, and the report names it in `created_policy`. An older policy beside the KiCad files is used where it is. Use `configure-layout` to write the policy, or to copy the older one, without routing, for example to review it first. A new policy leaves track widths, clearances and vias to the board's KiCad net classes and lists the classes that routing may change. It leaves out a class with a differential pair, so that `route` draws the two tracks of the pair side by side and leaves the other nets of that class alone. To keep `route` off such a pair, list its nets in `exclude_nets`. Use `autopcb campaign new --name "Layout review"` to start an edit campaign, a file that lists exact changes to the KiCad files. Add part positions to it with `campaign add-move` or `campaign add-grid`, look at the changes with `campaign preview FILE --diff`, and save them with `campaign apply FILE --document pcb`, which needs the two hashes that the preview prints: `source_sha256` as `--expected-sha256` and `campaign_sha256` as `--expected-campaign-sha256`. Use `--resume RUN_ID` for matching sources or `--renew RUN_ID` to recheck after tool changes. Preview runs against a private copy. Apply checks the files, protected geometry, and editor state before saving a validated improvement. For runs that allow placement, Apply checks each moved footprint against the rigid translation and rotation produced by KiCad and the project’s placement policy.

`route` takes any KiCad project with a saved schematic and board, including boards with renamed copper layers. Place the parts first: a net with a part outside the board's outline is listed under `blocked_nets` and waits. So is a net on which the board contradicts the schematic: update the board from the schematic in KiCad first. The desktop window and the phone page show the first three reasons, and those for differential pairs last; the report of `route` has them all. Open and save a board of an older KiCad once in the PCB editor first.

`route` keeps every part where it is. With `--allow-placement`, or the desktop's box "Let routing move parts, also locked ones", the `placement` policy decides which parts may move; by default that is any footprint, on either side, with any pad type and even if it is locked in KiCad. A moved part takes its silkscreen with it. No move takes a pad further off the board or into a cutout than it is, or a part further onto the space of another; a part without a courtyard keeps the space of its pads and drawings. A capacitor across the supply of a chip stays as near to the chip's pins as it is, and no other chip on that supply may end up nearer to it; AutoPCB finds it by the pin types that KiCad takes from the schematic, so a board without them has no such protection. It knows no other reason for a part's place, such as a short crystal or antenna connection, so check each moved part. The reports of `route`, `compare` and `apply` list every moved part in `moved_parts`, and the desktop names them before it saves. Board silkscreen, the outline, the stackup and the schematic stay fixed. Narrow the [policy](docs/configuration.md) to keep parts in place: `"placement": {"locked": false}` leaves KiCad-locked parts where they are, and `"placement": {"sides": ["bottom"], "through_hole": false}` moves only bottom-side SMD parts and leaves the front silkscreen unchanged. `placement-study` routes two private copies of the saved design under the same rounds, time and memory, one with fixed placement and one with permitted moves. It applies each result to its copy, verifies it with KiCad, keeps the smallest verified board and reports opens, trace length, vias and moved parts. To decide whether fixed placement stalled, the study uses the saved board’s verified open count when available and the preview count otherwise. It also reports which nets no route can complete with the parts as placed, and which parts are in the way; the [cut certificate](docs/cut-certificate.md) explains the proof. A net proved to have no way through goes straight to repairs. For any other net the wider searches come first and can spend the whole budget; `"recovery": {"early_rework": true}` in the policy tries copper and placement repairs after its first failure.

`route` begins with the differential pairs that have no track or pour yet: those that `autopcb.project.json` declares, and those that KiCad knows by their names when their class is not in `working_scope`. It joins the parts of each with two tracks side by side on the outer layers, with one via in each track where the pair changes its layer, and then the pads that are left. The report lists every such leg with the length of both tracks. A pair that stays open is listed under `blocked_nets` with the reason, and the rest of the board is routed all the same. The copper of a pair that is on the saved board stays as it is. `create` draws the pair of the USB breakout in a way of its own, which needs two parallel rows of pads.

On a machine with 2 cores, add `--budget low` to `route`: the search runs one worker process instead of two and gives each batch twice the `--seconds`. The automatic memory budget is half of the available memory and at least 2 GiB; routing does not start with less than 2.25 GiB available. On a machine with 4 GB of memory, `--budget low --memory-gib 2` starts it as long as physical memory and swap together have that much left. A machine with only 4 GB of memory has not been tested.

A preview with zero measured opens and no queued work has the status `preview_zero_opens`. Pending work can be resumed while the project files are unchanged, also after Ctrl-C or an error: the report then names the run in `resume_run_id`. An exhausted search with opens reports `stalled` and exits with code 2. Apply saves a validated improvement, also on a board whose parts differ from the schematic, and Verify independently checks the saved board. Before it saves, Apply copies the board to `results/jobs/<project>/autoroute/preimages/`. Its report names the copy in `preimage`, and the desktop names it too.

To go back, press **Undo apply** in the desktop or run `autopcb undo`. The board from before the last Apply comes back, parts that were moved included, and the board that it replaces is kept as a copy too. Undo again to go back one Apply further. The preview is offered again as long as AutoPCB, the policy and the other project files are the same, so Apply takes an Undo back. Undo works only while the saved board is exactly the one that Apply wrote: after a change in KiCad it leaves the board alone and names the copy. With the board open in KiCad, the same rules hold as for Apply. A full disk, or a write-protected folder or board file, stops Apply and Undo: the message says whether the board was changed. If it was not, free some space or make the folder or file writable, then try again. If it was, load the board again and check it first. The phone page has **Undo apply** too, below the board and on the apply's job, and it does the same as the command. For a copy that Undo does not know, [close KiCad and copy it over the board](docs/results-layout.md#checkpoints).

The board can stay open in KiCad's PCB editor when Preferences > Plugins > Enable KiCad API is on there. Apply then saves the file only while the editor holds the same board as the file, without changes that are not saved, and lets the editor load the new board. KiCad's undo list starts anew, as after File > Revert. Without the API, close the board before Apply. Close KiCad's dialogs before Apply, and do not edit there until Apply has finished. Unsaved changes in Board Setup are not seen; save them first. KiCad stores a newly chosen drawing sheet, layer presets and viewports only when its editor closes, so close and open the board once before Apply to keep them. On Windows only the KiCad that was started first has the API; open the board in a single one. Routing does not start while KiCad shows changes that the file lacks, because no preview of that file could be applied. When KiCad has the board open but does not answer, the desktop asks first, because it cannot see such changes.

The desktop draws the saved board over the whole width, and puts the preview beside it once there is one. Zoom one with the wheel or the plus and minus keys, or drag it, and the other follows; a double-click or the Home key shows the whole board again. Five tabs stand at the left, each with an icon and a word: Describe, Proposal, Route, Verify and Export. Ctrl+O opens a project and Ctrl+1 to Ctrl+5 show those tabs; the arrow keys move between them. The window can be as narrow as 320 pixels: under 600, or more with large text, the tabs move to the bottom, one drawing shows at a time, chosen with Saved and Preview, and each finding is written in one column. What does not fit the height scrolls, and buttons break their words over lines. On the Route tab, F5 loads the saved board and Ctrl+R starts a preview. On a Mac press Cmd instead of Ctrl.

In the desktop, Tools > "Show an AutoPCB button in KiCad" adds a button to the toolbar of the PCB editor. It opens the board of that window in AutoPCB, or brings the AutoPCB window that already shows it to the front, and needs the same KiCad API setting. The button starts the AutoPCB and the workspace that added it, so switch the entry off and on again after moving either.

Checked manufacturing export also requires that a person has reviewed the circuit. [Evidence for a checked export](#evidence-for-a-checked-export) says how to start and finish the report.

The desktop opens a project on its Route tab and says how large the board is and how many connections are open, or why the board cannot be routed yet: it has no schematic, or an older KiCad saved it. While Preview routing runs, the desktop counts the open connections and draws the best board found so far. Cancel job keeps that board for review, and Apply or Resume work on it as after a full run. When a project file or the routing policy changes or appears while a preview waits, for example after a save in KiCad, the desktop takes Apply and Resume away, says which file changed and loads the board again; press Preview routing for a new preview. The end of a run tells how many connections are routed, whether another search can go on, and what KiCad's board check found before and after, apart from open connections. In the Route tab, the saved and preview boards show native pad outlines, drill holes, curved tracks, and front footprint markings. Dashed pink lines mark the connections that are still open on the preview and those that were open on the saved board when the preview started; point at one to read what it would join. A board that was only opened shows none. One between two copper fills has no line; the route summary lists it. Copper fills are hidden in this view. In Verify, each row begins with how serious it is. Click one to see its place on the saved board, for a reference gap an uncovered sample; a place on the schematic is only named, so open it in KiCad. Findings with the same description share a row that says how many there are and leads to the first; open it for a row of each place. The line above the list tells when the board was checked, and after a changed board is loaded, that the files have changed since. While Verify and Export run, the window names the step they are at, and Cancel job ends them. What you type on the Describe tab is kept by itself in `data/requirements.draft.txt` and is there again at the next start; Undo then gives the saved text. **Save requirements** writes `data/requirements.txt`, which the command line reads. A pin label identifies a plated through-hole pad touched at a trace endpoint. The JSON report records the first and last uncovered sampling stations in millimetres measured along the trace from its start. Each gap still requires electrical review.

`--workspace PATH` selects the location of shared inputs and outputs. Without it a command in the terminal uses the current folder, also that of an installed AutoPCB, so start it in a folder that you keep for this. The installed desktop and `serve` use the [per-user workspace](#build-the-desktop-installer) instead; to go on in the terminal with a preview that was made there, name that folder with `--workspace`. If several native projects are available, pass a file with `--project`. The desktop lets you open that file directly. For an imported board, the config and report paths include a project key so same-named boards stay separate. Verification and recovery records go in `results/jobs/<project>/`. Exports default to `results/exports/`. Use `--output` to choose an explicit new destination for an export or project.

### Use AutoPCB from a phone

KiCad runs on Windows, macOS and Linux, so phones drive a computer that has it. On that computer run `autopcb serve --host ADDRESS`, using its LAN or Tailscale address, or `0.0.0.0` for every address it has. With the `phone` extra installed (`python -m pip install ".[phone]"`) it serves HTTPS, prints a pairing link `https://ADDRESS:8765/#token=...&pin=...` and draws the same link as a QR code. It does that in a terminal only: the link holds the access token, so when the output goes to a file or another program, `serve` writes the link to a private file instead and prints where that is. Scan the QR code or open the link on an Android phone or iPhone. The page has three places, at the bottom of a phone and at the left of a wide or sideways screen: **Board**, with the workspace's projects, the chosen board and its actions, **Jobs**, with what ran, and **Problems**. Back closes what is on top and then returns to the place before. The page runs verify, route preview, apply and draft export, and shows every job's time and result, what a check found, and how many connections a running preview still has open. **Problems** lists the findings of the chosen project's last check, the worst first, and says when the files have changed since. Tap a place to see it on the board with a ring around it; a finding of the schematic is opened in KiCad instead. **Cancel** ends a running check or preview without a result; the design stays as it is. A finished preview is drawn like the board, with its open connections, before it can be applied. A server that starts again lists the preview that an earlier run left for each board. After an apply the page names the copy of the board before, which is in `results/jobs/<project>/autoroute/preimages/`, and offers **Undo apply** as long as the saved board is the one that the apply wrote. Tap a board to see it on the whole screen, zoom with two fingers and move it with one. The pictures leave out copper fills, as the desktop does. Without `--host` the page is reachable only from the same computer.

If the phone cannot reach the computer, check its firewall first. Allow AutoPCB when Windows or macOS asks; after a No, allow it in Windows Security > Firewall & network protection > "Allow an app through firewall", or in macOS System Settings > Network > Firewall > Options. On Linux with `ufw` run `sudo ufw allow 8765/tcp`. Guest Wi-Fi networks often keep devices apart. The [phone test](docs/phone-test.md) leads through a whole session on a real phone.

`serve` shows the projects of one workspace: the folder given with `--workspace` before `serve`, else the per-user workspace of an installed AutoPCB, or the current folder in a source tree. Copy a project folder into the workspace's `results/projects/`, or name one board where it is: `autopcb --project PATH/board.kicad_pro serve --host ADDRESS`.

The token travels in the link's fragment, which a browser never sends to the server, and in the `Authorization` header of every API call. The server rejects a token in the URL. `GET /api/info` needs no token and reports the product, version, API level and whether the request's token is right, so an app can check a server before it stores anything. Anyone holding the link can run jobs, so show it only on your own screen.

The server signs its own TLS certificate (EC P-256) on first use and keeps it, with a key only you can read, in the per-user AutoPCB folder (`%LOCALAPPDATA%\AutoPCB\serve`, `~/Library/Application Support/AutoPCB/serve` or `~/.local/share/AutoPCB/serve`), so a paired phone keeps trusting it across restarts. `pin` is the certificate's SHA-256 fingerprint. The Android and iOS apps trust that certificate and no other; a server that presents a different one is reported as untrusted, not opened. A browser warns about the self-signed certificate; compare the fingerprint `autopcb serve` prints before accepting it. Without the `phone` extra an address beyond this computer is served over plain HTTP with a warning, and the token crosses the network unencrypted. Addresses of this computer (`127.0.0.1`, `localhost`) always stay on plain HTTP, since the traffic never leaves it.

The access token is 128 random bits, kept in the file `token` beside the certificate, so paired phones stay paired when the server restarts. One token opens every `autopcb serve` you run. The file is readable only by you; on Windows that rests on the permissions of your per-user folder. `autopcb serve --new-token` replaces the token and leaves the certificate alone: every phone must then pair again, and a server that is already running keeps its old token until it is restarted. The link and the QR code stay valid until then, so use `--new-token` if someone else may have seen them. Output that is not a terminal never gets them: the link is then in `results/serve/pairing-link-PORT.txt` in the workspace, readable by you alone (on Windows that rests on the permissions of the folder), and the file is deleted when the server stops. Over plain HTTP beyond this computer, or when the per-user folder cannot be written, each run makes a token of its own and leaves the kept one alone.

Each wrong token is logged to standard error with its time. After ten from one address within a minute, that address's further wrong tokens get 429 with the same message and no log line until the oldest is a minute old. This limits the log, not guessing, which 128 random bits already rule out. A request with the right token is never refused, and `GET /api/info` always answers.

[`apps/android`](apps/android/README.md) and [`apps/ios`](apps/ios/README.md) hold native shells that pair by scanning the code, keep the token in encrypted storage or the Keychain, and open the page in a view locked to the paired address.

The page and both apps show their texts in English, Spanish, Hindi or Simplified Chinese, following the phone's language; any other language gets English. The Spanish, Hindi and Chinese texts are machine translations that no native speaker has reviewed. The page also translates AutoPCB's own reasons, such as why a net stays open, why a package is not ready to order or why Apply refused; each is listed once with its translations in [`phone_sentences.json`](scripts/autopcb/phone_sentences.json). Messages from KiCad, anything not listed there, the command line, the desktop app and this documentation are in English.

### Evidence for a checked export

The `autopcb.project.json` profile uses `schema_version: 1` and an `entry` native filename. To declare pairs, for routing and for a checked export, record `high_speed_reviewed: true` and list each differential pair as two native net names, positive first; without that flag the list is ignored. Use an empty `differential_pairs` list for a project reviewed as having no pairs. Set `reference_net` if the return has a name other than `GND`. Routing next to such pairs stops when the board has no net with the name that you set. Routing and the clean-up tools keep the copper of that net on the layers next to these pairs, and next to nets in the classes `USB_DATA` and `ETH_DATA`. They protect the pairs that are already on the board; verify and export need every listed pair. Verify and export independently check ERC, DRC, and schematic agreement, then sample adjacent reference copper on the refilled PCB. The findings include trace locations, layer transitions, and any unreviewed scope.

A checked export requires passing native checks and an `electrical_review` pointer with the report's relative `file` and `sha256`. A KiCad check that the project settings ignore blocks it too, and a new KiCad project ignores several; set them to warning or error in KiCad's schematic and board setup. The report file can live in `data/projects/<project>/`. The version 1 review records the reviewer, the exact `sources` from verification excluding the profile and review file, and a `policy_sha256` of the profile without the review pointer. Compute the policy digest over compact UTF-8 JSON with sorted keys. The `checks` map includes passing `electrical` and applicable `reference_copper` checks, with a method and measurements for each. Use `checks.reference_copper.findings` to map each current finding ID to a documented engineering disposition. `autopcb review draft` writes this report for the sources of the last `verify`, with the sources, policy digest and one empty disposition per finding filled in, to `data/projects/<project>/electrical-review.json`. For a board that the installed desktop verified, name its [per-user workspace](#build-the-desktop-installer) with `--workspace`. Look at the board in a copy of the project folder, because KiCad can rewrite the `.kicad_pro` file when it closes a board, even if you save nothing, and the report then no longer fits. Complete the reviewer, methods, measurements and dispositions, set each check to `pass`, then run `autopcb review attach` to record the file and its SHA-256 in the profile, and `verify` again. Draft exports include the same blockers and raw findings as verification. The desktop's Export tab lists the blockers and adds that a board has to be built and tested, because `manifest.json` always has `hardware_validation` as pending. Production approval and hardware bring-up remain separate. The [USB breakout review](docs/usb-breakout-review.md) gives the launch dispositions and a bench bring-up procedure for the USB reference design.

## Validation

Software checks, KiCad verification and hardware evidence are reported separately and none stands in for another.

| Evidence | What it covers | Where it comes from |
| --- | --- | --- |
| Software checks | The unit and integration suite, the code-rules audit, `ruff format` and `ruff check`. | `python scripts/run.py --project . test` and `check code`. CI runs the audit for every pull request, and the suite on Linux, macOS and Windows for each one that changes code. The desktop app's tests run on Linux and Windows there, and on Windows and macOS in the Installers workflow. |
| KiCad verification | ERC, DRC, schematic agreement and reference-copper sampling on a saved board. | `autopcb verify`, and `autopcb qualify` on the reference designs. Each run records its own results under `results/`, which Git ignores. |
| Hardware evidence | Behavior of a built board. | Pending. The bench bring-up procedure for the USB reference design is in the [USB breakout review](docs/usb-breakout-review.md); the [temperature sensor review](docs/temperature-sensor-review.md) covers the other design. |

### Release 1.0.0

The manual [Release workflow](.github/workflows/release.yml) runs the rules, tests and app checks on `master`, builds the installers and the Android APK, then drafts the GitHub release with a `SHA256SUMS` file. A second run updates the draft, and a run that lacks one of the files leaves it as it was. It is a draft so that a person decides when to publish. The release notes are in [`packaging/release-notes.md`](packaging/release-notes.md).

| Artifact | Checked in CI | Not checked |
| --- | --- | --- |
| Windows installer | Built on `windows-2022`, the desktop tests run, installed, its Start menu entry and desktop window checked, both reference designs routed with it, and removed. | A clean Windows 11 PC without developer tools, which is the manual check below. Not code-signed. |
| Linux package | Built, installed, its desktop window opened, both reference designs routed with it, and removed. | Other distributions than Ubuntu 24.04. |
| macOS disk images | Built on `macos-15` for Apple silicon and `macos-15-intel` for Intel, the desktop tests run, installed, the desktop window opened, and both reference designs routed with them. | A downloaded copy, which macOS blocks until the user allows it, unless the app is [notarized](packaging/README.md#signing). |
| Android APK | Unit tests, and pairing over HTTP and HTTPS and the choice of language on an emulator, all with the debug build. | A real phone and its camera, for which there is the [phone test](docs/phone-test.md), the translations, and an update of a [signed](packaging/README.md#signing) app. |
| iOS app | Unit tests, and pairing over HTTPS and the choice of language on a simulator. No build is released. | The translations, and a real iPhone, which needs an Apple Developer account. The [phone test](docs/phone-test.md) covers the page in Safari. |

Hardware evidence stays pending until the bench bring-up of the reference boards is run.

### Software tests

```bash
python scripts/run.py --project . test
python scripts/run.py --project . test --shard 1/2
python scripts/run.py --project . docs build-pdf
python -m pip install ".[desktop-build]"
python packaging/build_desktop.py --output results/distribution --bundle-only
autopcb qualify --output results/host-qualification
```

Pull requests that change code run the full suite with KiCad 10 on Windows, macOS and Linux, in two parallel shards per system (`.github/workflows/tests.yml`). `--shard K/N` runs one of N parts of the test modules that take about as long, from the recorded times of the slow ones; every module is in exactly one part. `test test_serve` runs one module alone. The manual [Installers workflow](.github/workflows/installers.yml) builds the Windows installer, a Debian package and two macOS disk images from the selected commit and uploads each with its SHA-256. Every job then installs KiCad 10 and what it built, and runs [the installed-program check](packaging/check_installed.py): `start` checks the license texts and `doctor`, opens the desktop window and saves a screenshot, and `qualify` runs both reference projects. On Linux [a script](packaging/check_linux_release.sh) wraps it in three phases, `install`, `qualify` and `remove`, the last of which checks that nothing is left behind. Set `CHECK_KICAD_PYTHON` when the system `python3` is not the interpreter that imports `pcbnew`. Run `qualify` from a fresh install on each target system. It creates both reference designs, verifies every guarded Apply against the saved PCB, and starts another preview when opens fall and rounds remain. A preview with no improvement ends that case's routing search. The report records the host, outline, toolchain, per-pass budget, saved opens and release blockers. The output directory retains the native projects, checks and draft packages. A run in which both boards reach zero open connections and pass KiCad's checks ends with `reference_checks_passed` and status 0. Its checked export stays blocked, because only a person can make the electrical review. An incomplete qualification exits with status 2. Use `autopcb benchmark --baseline PATH` for a measured comparison under equal rule and resource budgets. The `--refinement` benchmark compares greedy routing with negotiated recovery under equal budgets. The original `scripts/run.py` commands remain available for existing KiCad projects, also as `autopcb legacy`; some of them need a file with the project's own rules or data and name it when it is missing. The `schematic` actions format a saved schematic and tidy its labels and no-connect markers ([guide](scripts/sch/README.md)).

`python scripts/run.py --project . check code` audits the class, header, docstring and README rules, including that each folder README's File Structure table lists the files Git tracks in that folder and that this README has the sections above in order. Its baseline of older breaches, `scripts/verification/code_rules_baseline.json`, may only shrink.

### Windows installer qualification

Copy the installer and [the validation script](packaging/check_windows_release.ps1) to a clean Windows 11 x64 VM. Use a non-elevated PowerShell session that permits local scripts, with the same standard user and evidence directory for both phases. Phase Install requires a VM with AutoPCB and KiCad absent. It checks setup, the Start menu entry, the installed CLI, and the missing KiCad diagnostic. Then install KiCad 10 in its standard location in the VM and run Phase Qualify.

```powershell
.\check_windows_release.ps1 -Phase Install -Installer .\AutoPCB-1.0.0-windows.exe -EvidenceDir '..\AutoPCB QA'
# Install KiCad 10 in the VM between these commands.
.\check_windows_release.ps1 -Phase Qualify -Installer .\AutoPCB-1.0.0-windows.exe -EvidenceDir '..\AutoPCB QA'
```

Phase Qualify runs both reference projects from the installed executable, guides the desktop test, and checks uninstall and workspace retention. The expected checked-export refusal is the missing source-bound electrical review on the disposable boards. Copy back the evidence directory before resetting the VM. If Windows blocks an executable, the report identifies the file and failing step so the build can be reviewed under the VM's normal policy.

Before building an installer, run the desktop tests from the source tree on a machine with PySide6 and KiCad 10: `python -B -m unittest discover -s scripts -p test_desktop.py`.

## File Structure

| File | Relevance | Dependencies | Used by |
| --- | --- | --- | --- |
| [`.github/`](.github/workflows/README.md) | GitHub Actions workflows for the rules audit, tests, installers, the release and the phone apps. | GitHub Actions | GitHub pull requests |
| [`.gitignore`](.gitignore) | Keeps KiCad editor state, Python caches, `results/`, `config/campaigns/` and local snapshots out of Git. | None | Git |
| [`AGENTS.md`](AGENTS.md) | The working rules for code, documentation, checks and Git. | None | Contributors and coding assistants |
| [`CLAUDE.md`](CLAUDE.md) | The rules for apps: how screens look and behave, and how their code is written, tested and shipped. | `AGENTS.md` | Contributors and coding assistants |
| [`LICENSE`](LICENSE) | The GNU General Public License, version 3. | None | Everyone who uses the repository, `packaging/third_party.py`, the builds of both phone apps |
| [`apps/`](apps/README.md) | Native Android and iOS shells that pair with `autopcb serve`. | `scripts/autopcb/serve.py` | `.github/workflows/android.yml`, `.github/workflows/ios.yml` |
| [`config/`](config/README.md) | Routing defaults and the PDF build list. | None | `scripts/autopcb`, `scripts/utils` |
| [`data/`](data/README.md) | Project inputs: requirements, catalog and engineering evidence. | None | `scripts/autopcb`, `scripts/core` |
| [`docs/`](docs/README.md) | Product documentation, including the algorithm guide and its PDF. | `scripts/utils` builds the PDF | Readers |
| [`packaging/`](packaging/README.md) | The desktop bundle and installer build, the Linux and Windows release checks and the release notes. | `scripts/` packages | `.github/workflows/installers.yml`, `.github/workflows/release.yml` |
| [`pyproject.toml`](pyproject.toml) | Package metadata, the `autopcb` and `autopcb-desktop` commands, optional dependency groups and package data. | setuptools | `pip`, the installer build |
| [`ruff.toml`](ruff.toml) | Formatter and linter settings: 88 columns, Python 3.9 target. | `ruff` | `ruff format`, `ruff check`, CI |
| [`scripts/`](scripts/README.md) | All AutoPCB code and its tests, one package per job. | KiCad 10 and its Python | Every command above |

Generated output goes to `results/`, which Git ignores.

## License

Copyright (C) 2026 GRANDE Robots and Aaron John Sabu.

Every file in this repository, except those named below, is free software: you may use, change and share it under the terms of the GNU General Public License as published by the Free Software Foundation, version 3 or, at your option, any later version. It comes without any warranty. See [LICENSE](LICENSE). The pictures and films in [`docs/media`](docs/media/README.md) are not under this license: they show KiCad demo boards and are under CC BY-SA 4.0, with the credits given there. The Gradle wrapper in [`apps/android`](apps/android/README.md), which is `gradlew`, `gradlew.bat` and `gradle/wrapper`, is under the [Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0). The license texts of other software, as in [`packaging/licenses`](packaging/licenses/README.md), belong to their authors.

KiCad, whose `pcbnew` module AutoPCB loads, has the same license and is installed separately. KiCad® is a registered trademark of LF Projects, LLC. AutoPCB is an independent project, not affiliated with or endorsed by the KiCad project or LF Projects.

As additional permissions under section 7 of the license, you may:

- use, change and share without conditions the parts of AutoPCB that it copies into your designs, reports and production files. What you make with AutoPCB is yours.
- share AutoPCB, also with your changes, together with the Microsoft Visual C++ runtime, which its Windows installer contains, without giving that runtime's source code.

If you send a change, you keep your copyright, you agree that it is published under this license with the additional permissions above, and you confirm that you have the right to agree to that.
