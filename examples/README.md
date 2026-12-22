# Worked examples

`recipes.yaml` holds three user recipes that show the YAML format beyond the built-ins:

| Recipe | Shape | What it demonstrates |
| --- | --- | --- |
| `refund_triage` | choice + noul → rules + guard | a guard overriding a matched rule (`vip_guard`), and a `choice` question |
| `kg_entity_resolution` | noul × 3 → MERGE / REVIEW / KEEP_SEPARATE | a stricter domain-specific variant of `kg_merge` (thresholds live in the YAML) |
| `tool_output_check` | noul × 3 → RETRY / ESCALATE / CHECK / OK | a custom post-tool check that returns an action, not just a flag |

Point `verdict` at the file and run them against the states in `states/`:

```bash
hermes config set plugins.entries.verdict.settings.recipes_file "$PWD/examples/recipes.yaml"
hermes verdict recipes --validate

# simulate the policy with no model call
hermes verdict try refund_triage examples/states/refund.json \
  --answers '{"angry": {"noul": 0.9}, "team": {"choice": "billing"}}'

# live calls
hermes verdict try kg_entity_resolution examples/states/kg-merge-pair.json
hermes verdict try tool_output_check examples/states/tool-output.json
hermes verdict try refund_triage examples/states/refund.json
```

The built-in KG and file recipes read the same state shapes, so the states here double as
templates: `kg-merge-pair.json` works with `hermes verdict graph merge`, and
`kg-ingest-candidate.json` with `hermes verdict graph ingest`.
