# Marketplace gallery

Screenshots for the plugin listing, rendered from the HTML sources in `../src/` with
headless Chromium (`assets/src/render.sh`).

| File | Shows |
| --- | --- |
| `explain.png` | `hermes verdict explain <id>`: verdict, answers, rule trace |
| `calibrate.png` | `hermes verdict calibrate --svg`: per-recipe accuracy, reliability bins, reliability diagram |
| `status.png` | `hermes verdict status`: active gate modes, 24h activity, fired gates with verdict mix, accuracy, spend |
| `pre-tool-gate.png` | live pre-tool gate: `BLOCK` egress attempt before it runs |
| `memory-gate.png` | live memory gate: `BLOCK` sensitive/conflicting memory write |

These are illustrative renderings of the CLI output; the values are examples, not telemetry
from a specific account. Update the HTML source and re-run `assets/src/render.sh` when the
terminal output changes.
