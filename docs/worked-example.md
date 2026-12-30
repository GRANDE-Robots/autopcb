# Worked example: temperature sensor from requirements to a verified board

This page follows one run of the catalog temperature sensor through every command, from a line of requirements to a board that KiCad verifies with no findings. Every number below was measured on 23 December 2026 with KiCad 10.0.9 on Linux, in a fresh workspace. Times depend on the computer.

The commands run in the workspace folder. `--project` names the board created in step 2.

## 1. Propose

`data/requirements.txt` holds one sentence:

```text
Build a two-layer I2C temperature sensor powered by regulated 3.3 V. Use a 35 x 25 mm board.
```

```bash
autopcb propose
```

The proposal goes to `results/proposals/e0220b78….json`, named by its SHA-256. It selects the catalog `temperature` design: 3.3 V, two copper layers, 35 x 25 mm, power flags on VDD and GND, and no differential pair. It lists no unresolved requirement and states two assumptions for the reviewer: the host supplies regulated power and is the I²C controller, and the sensor uses address 0x18, 4.7 kΩ pull-ups and leaves ALERT open.

Read the proposal before approving it. Approving means passing its full ID to `create`.

## 2. Create

```bash
autopcb create results/proposals/e0220b7841405d25348ce81c05dfff1f834e29ee3c43953f22c026847b375071.json \
  --approve e0220b7841405d25348ce81c05dfff1f834e29ee3c43953f22c026847b375071 \
  --name "Temperature Sensor"
```

This writes the KiCad project, board, schematic, design rules and libraries to `results/projects/Temperature Sensor/`, and the routing policy to `config/projects/Temperature Sensor/autopcb.json`. The parts are placed and the board has no copper yet: KiCad counts 13 open connections.

## 3. Route, apply and verify

```bash
P="results/projects/Temperature Sensor/Temperature Sensor.kicad_pro"
autopcb --project "$P" route --rounds 10
```

| Measure | Value |
| --- | --- |
| Status | `preview_zero_opens` |
| Rounds used | 1 of 10 |
| Open connections, saved board | 13 |
| Open connections, best preview | 0 |
| Time | 8 to 9 s |

The first round plans all four nets together over the whole board, and here that plan is enough. The preview is a private copy. The saved board does not change until Apply checks the result and saves it:

```bash
autopcb --project "$P" apply 52134a65ed364724b43be455e4750139
autopcb --project "$P" verify
```

Apply saves the board, from 13 opens to 0. Verify runs KiCad's own checks on a copy and reports `native_passed`: DRC, ERC and schematic parity have no findings and no connection is open. The design checks still do not pass, because one blocker remains: "A person has to review the circuit. Run autopcb review draft to start the report; the README says how to finish it." The [temperature sensor review](temperature-sensor-review.md) records the copper, supply, bus and thermal figures of this board.

A harder board can stop with the status `paused` when its rounds run out. Continue it with `route --resume RUN_ID` while the saved board is unchanged, or apply the partial result and start a new run from there.

## 4. Electrical review

A checked export needs a person's electrical review, bound to the exact files that were verified. Start the report from the last verification:

```bash
autopcb --project "$P" review draft
```

This writes `data/projects/Temperature Sensor/electrical-review.json` with the SHA-256 of every verified source, the digest of the project policy, an empty `reviewer` and a `pending` electrical check. It refuses to run if the saved files changed since the last `verify`, and it never replaces an existing report.

The reviewer looks at the board in a copy of the project folder: when KiCad closes a board it can rewrite the `.kicad_pro` file, even if you save nothing, and the report then no longer fits. They fill in their name, the method and the measurements of each check, and set each check's `status` to `pass`. Then:

```bash
autopcb --project "$P" review attach
autopcb --project "$P" verify
```

`review attach` records the report's file name and SHA-256 in `autopcb.project.json`. When the report was attached unfilled, Verify blocked it with "The electrical report lacks passing measurements for these exact sources and policy." Any later change to the board, schematic, project settings or rules invalidates the review, and Verify names the changed files. A new policy invalidates it too, and a change to the report after `attach` is refused because its SHA-256 no longer matches.

Verify only confirms that the files fit together; it cannot judge the review. No review of this board has been done.

## 5. Export

```bash
autopcb --project "$P" export --draft
autopcb --project "$P" export
```

The draft package is allowed with blockers and lists them. The checked package runs the same checks as Verify and refuses while any blocker remains. Neither approves production: hardware validation stays `pending` until the bench bring-up in the [temperature sensor review](temperature-sensor-review.md) has been run and recorded.
