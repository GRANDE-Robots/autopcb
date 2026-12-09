# Worked example: temperature sensor from requirements to a verified board

This page follows one run of the catalog temperature sensor through every command, from a line of requirements to a board that KiCad verifies with no findings. Every number below was measured on 9 December 2026 with KiCad 10.0.8 on Linux, in a fresh workspace. Routing times depend on the computer, and the router's search can take a different path on another run, so treat the round counts and times as one example, not a promise.

The commands run in the workspace folder. `--project` names the board created in step 2.

## 1. Propose

`data/requirements.txt` holds one sentence:

```text
Build a two-layer I2C temperature sensor powered by regulated 3.3 V. Use a 35 x 25 mm board.
```

```bash
autopcb propose
```

The proposal goes to `results/proposals/e04ee377….json`, named by its SHA-256. It selects the catalog `temperature` design: 3.3 V, two copper layers, 35 x 25 mm, power flags on VDD and GND, and no differential pair. It lists no unresolved requirement and states two assumptions for the reviewer: the host supplies regulated power and is the I²C controller, and the sensor uses address 0x18, 4.7 kΩ pull-ups and leaves ALERT open.

Read the proposal before approving it. Approving means passing its full ID to `create`.

## 2. Create

```bash
autopcb create results/proposals/e04ee377f6016fa5c85537ec613ff81a51e2e2b2465cc8a2b67d878300f31463.json \
  --approve e04ee377f6016fa5c85537ec613ff81a51e2e2b2465cc8a2b67d878300f31463 \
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
| Status | `paused`: the round limit was reached with work still queued |
| Rounds | 10 |
| Open connections, saved board | 13 |
| Open connections, best preview | 3 |
| Accepted preview batches | 7 |
| Time | 289 s |

The preview is a private copy. The saved board does not change until Apply checks the result and saves it:

```bash
autopcb --project "$P" apply ae96044fd9b54430872eabc0dbc34bf8
autopcb --project "$P" verify
```

Apply reports `saved_work_in_progress`, from 13 opens to 3. Verify runs KiCad's own checks on a copy and reports `blocked` with two blockers. KiCad finds three missing connections: J1 pin 2 to the GND track, J1 pin 1 to the VDD track, and U1 pin 8 to the VDD track. The second blocker is the electrical review, which step 5 covers.

## 4. Route again

A paused run can continue with `route --resume RUN_ID` while the saved board is unchanged. Here Apply has changed it, so a new run starts from the applied board:

```bash
autopcb --project "$P" route --rounds 15
autopcb --project "$P" apply 48f2f146694045c99c592ee7d45d5c9f
autopcb --project "$P" verify
```

| Measure | Value |
| --- | --- |
| Status | `preview_zero_opens` |
| Rounds used | 5 of 15 |
| Open connections, saved board | 3 |
| Open connections, best preview | 0 |
| Time | 142 s |

Apply saves the board, from 3 opens to 0. Verify then reports `native_passed`: KiCad's DRC, ERC and schematic parity have no findings and no connection is open. The design checks still do not pass, because one blocker remains: "A source-bound electrical review report is required." The [temperature sensor review](temperature-sensor-review.md) records the copper, supply, bus and thermal figures of a board routed this way.

## 5. Electrical review

A checked export needs a person's electrical review, bound to the exact files that were verified. Start the report from the last verification:

```bash
autopcb --project "$P" review draft
```

This writes `data/projects/Temperature Sensor/electrical-review.json` with the SHA-256 of every verified source, the digest of the project policy, an empty `reviewer` and a `pending` electrical check. It refuses to run if the saved files changed since the last `verify`, and it never replaces an existing report.

The reviewer fills in their name, the method and the measurements of each check, and sets each check's `status` to `pass`. Then:

```bash
autopcb --project "$P" review attach
autopcb --project "$P" verify
```

`review attach` records the report's file name and SHA-256 in `autopcb.project.json`. When the report was attached unfilled, Verify blocked it with "The electrical report lacks passing measurements for these exact sources and policy." Any later change to the board, schematic, rules or policy invalidates the review in the same way, and a change to the report after `attach` is refused because its SHA-256 no longer matches.

On a copy of this workspace, a report filled with placeholder values took Verify to `design_checks_passed: true` with no blockers. That check only confirms that the files fit together. A placeholder is not a review, and no review of this board has been done.

## 6. Export

```bash
autopcb --project "$P" export --draft
autopcb --project "$P" export
```

The draft package is allowed with blockers and lists them. The checked package runs the same checks as Verify and refuses while any blocker remains. Neither approves production: hardware validation stays `pending` until the bench bring-up in the [temperature sensor review](temperature-sensor-review.md) has been run and recorded.

## What this example shows

| Kind | Result |
| --- | --- |
| Software checks | Proposal, creation, two route runs, two applies and three verifications ran without error, plus one verification of the placeholder copy. |
| KiCad verification | 13 open connections at creation, 3 after the first run, 0 after the second, with no DRC, ERC or parity findings. |
| Electrical review | Not done. The tooling binds a review to the verified sources and refuses an unfilled one. |
| Hardware evidence | None. Bring-up is pending. |
