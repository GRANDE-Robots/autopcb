# AutoPCB documentation

- [Placement, routing and verification map](workflow.html)
- [Configuration reference](configuration.md)
- [Results layout](results-layout.md)
- [Cut certificate: proving that nets cannot all be routed](cut-certificate.md)
- [Impedance geometry review](impedance-geometry.md)
- [Algorithm guide](algorithm.pdf)
- [Editable Markdown source](algorithm.md)
- [Worked example: temperature sensor from requirements to a verified board](worked-example.md)
- [USB breakout review and bring-up](usb-breakout-review.md)
- [Temperature sensor review and bring-up](temperature-sensor-review.md)
- [Installation and workspace commands](../README.md)

## File Structure

| File | Relevance | Dependencies | Used by |
| --- | --- | --- | --- |
| [`algorithm.md`](algorithm.md) | The editable algorithm guide: placement, routing, recovery and verification. | None | `config/pdf_build.json` |
| [`algorithm.pdf`](algorithm.pdf) | The rendered algorithm guide. Rebuild it with `docs build-pdf` whenever `algorithm.md` changes. | `algorithm.md`, `scripts/utils/build_pdf.py` | Readers, root `README.md` |
| [`configuration.md`](configuration.md) | Reference for the routing defaults and the project policy: every key with its type, unit, default and the code that reads it. | None | Root `README.md` |
| [`cut-certificate.md`](cut-certificate.md) | The cut certificate: a checkable lower bound on the nets that cannot all be routed, with its evidence and limits. | None | Root `README.md` |
| [`impedance-geometry.md`](impedance-geometry.md) | The layer-specific geometry review for paired signals. | None | [`data/README.md`](../data/README.md) |
| [`media/`](media/README.md) | Films and pictures of real runs, with the credits of the boards in them. | None | Root `README.md` |
| [`results-layout.md`](results-layout.md) | The folders and files AutoPCB writes under `results/`, and the command that writes each. | None | Root `README.md` |
| [`temperature-sensor-review.md`](temperature-sensor-review.md) | Measured KiCad results, calculated supply, bus and self-heating figures, and a bench bring-up procedure for the catalog temperature sensor design. | None | Root `README.md` |
| [`usb-breakout-review.md`](usb-breakout-review.md) | Launch dispositions and a bench bring-up procedure for the catalog USB breakout design. | None | Root `README.md` |
| [`worked-example.md`](worked-example.md) | Every command from requirements to a KiCad-verified temperature sensor, with the measured opens, times and the electrical review step. | None | Root `README.md` |
| [`workflow.html`](workflow.html) | A map of how placement, routing and verification decisions are made, with measured results. | None | Root `README.md` |
