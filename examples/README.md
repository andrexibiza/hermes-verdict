# Worked examples

Point `verdict` at `recipes.yaml` and explore both the built-in recipes and four custom
recipes for the newer gates (memory, completion, grounding, KG):

```bash
hermes config set plugins.entries.verdict.settings.recipes_file "$PWD/examples/recipes.yaml"
hermes verdict recipes --validate
```

## Custom recipes in `recipes.yaml`

| Recipe | Shape | What it demonstrates |
| --- | --- | --- |
| `refund_triage` | choice + noul → rules + guard | a guard overriding a matched rule (`vip_guard`), and a `choice` question |
| `kg_entity_resolution` | noul × 3 → MERGE / REVIEW / KEEP_SEPARATE | a stricter domain-specific variant of `kg_merge` (thresholds live in YAML) |
| `tool_output_check` | noul × 3 → RETRY / ESCALATE / CHECK / OK | a custom post-tool check that returns an action, not just a flag |
| `memory_write_review` | noul × 4 → STORE / SKIP / REVIEW / BLOCK | a custom memory-write policy; swap thresholds for your own risk tolerance |
| `completion_review` | noul × 3 → CONTINUE / FINISH | a custom completion check with its own "run it first" rule |
| `grounding_review` | noul × 2 → FLAG / OK | a custom reply-grounding policy with a materiality gate |
| `kg_fact_review` | noul × 3 → ASSERT / REJECT / CONFLICT / REVIEW | a custom KG assert policy; mirror it for ingest/merge/conflict/maintain |

Simulate any recipe with no model call, or run it live against a state file:

```bash
# simulate the policy with no model call
hermes verdict try refund_triage examples/states/refund.json \
  --answers '{"angry": {"noul": 0.9}, "team": {"choice": "billing"}}'
hermes verdict try memory_write_review examples/states/memory-proposal.json \
  --answers '{"sensitive": {"noul": 0.1}, "duplicate": {"noul": 0.1}, "conflicting": {"noul": 0.1}, "durable": {"noul": 0.9}}'
hermes verdict try completion_review examples/states/done-check-reply.json \
  --answers '{"plan": {"noul": 0.1}, "exercised": {"noul": 0.2}, "claims": {"noul": 0.9}}'
hermes verdict try grounding_review examples/states/grounding-reply.json \
  --answers '{"ungrounded": {"noul": 0.9}, "material": {"noul": 0.8}}'
hermes verdict try kg_fact_review examples/states/kg-assert-fact.json \
  --answers '{"supported": {"noul": 0.9}, "contradicted": {"noul": 0.1}, "sensitive": {"noul": 0.1}}'

# live calls
hermes verdict try kg_entity_resolution examples/states/kg-merge-pair.json
hermes verdict try tool_output_check examples/states/tool-output.json
hermes verdict try refund_triage examples/states/refund.json
```

## Built-in recipes for the newer gates

These states double as templates for the built-in recipes; run them with `try` or the
matching `graph` task:

| Recipe | State template | Try / graph |
| --- | --- | --- |
| `memory_gate` | `states/memory-proposal.json` | `hermes verdict try memory_gate examples/states/memory-proposal.json` |
| `done_check` | `states/done-check-reply.json` | `hermes verdict try done_check examples/states/done-check-reply.json` |
| `grounding` | `states/grounding-reply.json` | `hermes verdict try grounding examples/states/grounding-reply.json` |
| `kg_type` | `states/kg-type-entity.json` | `hermes verdict graph type examples/states/kg-type-entity.json` |
| `kg_ingest` | `states/kg-ingest-candidate.json` | `hermes verdict graph ingest examples/states/kg-ingest-candidate.json` |
| `kg_assert` | `states/kg-assert-fact.json` | `hermes verdict graph assert examples/states/kg-assert-fact.json` |
| `kg_merge` | `states/kg-merge-pair.json` | `hermes verdict graph merge examples/states/kg-merge-pair.json` |
| `kg_conflict` | `states/kg-conflict-pair.json` | `hermes verdict graph conflict examples/states/kg-conflict-pair.json` |
| `kg_maintain` | `states/kg-maintain-item.json` | `hermes verdict graph maintain examples/states/kg-maintain-item.json` |

## Turning a custom recipe into a live gate

The built-in integrations call fixed recipe names. Custom recipes can be called through the
`decide` tool or `hermes verdict try <recipe> <state>` from a workflow; the built-in hook
names and actions are described in the main README (memory gate, completion check,
grounding, and KG recipes). Keep questions atomic (one judgment per question), let the model
supply probabilities, and keep thresholds and fallback verdicts in YAML.
