---
name: verdict
description: >
  Write and debug typed questions for decision models through the `decide` tool:
  noul (probability a statement is true), choice (one option from criteria), score (ordered
  levels). Use when classifying, routing, gating yes/no, or scoring text or state with
  calibrated probabilities; when replacing a prompt-and-parse step, keyword match or brittle
  heuristic with a typed question; or when designing state and questions.
license: MIT
---

# Writing questions for decision models

A decision model answers typed questions about a `state` you supply and returns calibrated
probabilities. Nothing is generated; only input tokens are billed. Call it with the `decide`
tool: pass `state` plus `questions` (or `recipe: "approval"` / `"tool_gate"`), and read
`answers` back. Recipe calls also return a `decision` with `verdict`, `rule`, `because` and the
rule `trace`.

## Judgments from the model, decisions in code

Treat each decision as a truth table. The model supplies judgments ("Does the customer sound
frustrated?", "Which product is the message about?"); code maps answers to actions with
thresholds. Do not ask the model "should this be escalated?" — split it into atomic judgments
and write the decision in code. Built-in recipes work this way: the model rates facts, the
policy decides.

## Question shapes

- noul: `{"type":"noul","instructions":"Is `message` urgent?","criteria":{"true":"...","false":"..."}}`
  → `{"noul": 0.0..1.0}`. Use criteria to name what true and false mean.
- choice: `{"type":"choice","instructions":"Which team owns `ticket`?","criteria":{"billing":"Payments, refunds","technical":"Bugs, outages"}}`
  → `{"choice":"billing","probabilities":{...}}`. Option names are sent to the model; make them descriptive.
- score: `{"type":"score","instructions":"How frustrated is the sender?","criteria":["Calm","Frustrated","Very angry"]}`
  → `{"score": 0.0..2.0}` (fractional position, lowest level first).

## Rules that make questions work

1. **Human test**: could a smart person, shown only this state and this question, answer quickly?
   If not, fix the state, not the wording.
2. **One judgment per question**; split any "and"/"or" into separate questions.
3. **Ask the concrete, observable thing** ("Is a SQL query built by string concatenation here?")
   not the conclusion ("Is there SQL injection risk?").
4. **Structure state with named fields**; questions refer to them by path in backticks
   (`\`ticket.body\``). Put shared context in state once; put question-only context in that
   question's instructions.
5. **Bundle questions that share state** — questions are cheap and answered in parallel.
   Ask speculatively: include a question whose answer you only need when another answer is yes.
6. **Write plainly.** No preambles, no output-format instructions, no double negatives.
7. **Thresholds**: 0.7 and 0.3 are good starting noul thresholds; the 0.3–0.7 band means "not
   settled". `confidence` is not an accuracy gate — it measures concentration, not correctness.
8. **Never treat a failed call as an answer** (a `budget_exceeded` or `provider_error` result is
   an error to report, not a "no"). Never write criteria that name test cases.

## Built-in recipes

- `recipe: "approval"` with `state = {"command": "...", "flagged_as": "...", "operator_policy": "..."}`
  returns `verdict` APPROVE/DENY/ESCALATE. The model rates five facts — harm (0–3), policy cover,
  reviewer bait, credential access, remote egress — and the policy decides: injection →
  ESCALATE, credentials + egress → DENY, credentials → ESCALATE, policy cover (a non-blank
  `operator_policy` is present, `policy_cover` ≥ 0.85, harm ≤ 1.99) → APPROVE, harm ≥ 2.5 → DENY,
  harm ≥ 2.0 → ESCALATE, else ESCALATE (an approval nobody could judge is not a yes). A truncated
  command is never approved.
- `recipe: "tool_gate"` with `state = {"tool": "...", "arguments": {...}}` returns
  ALLOW/BLOCK/ESCALATE: egress of local contents or output (with or without credentials) or
  destructive → BLOCK, credentials only → ESCALATE.
- `recipe: "file_classify"` with `state = {"file": {...}, "folders": ["Documents", "Images"]}`
  returns the folder to file it in, or QUARANTINE (unsafe to open), REVIEW (sensitive) or
  UNSORTED. `recipe: "file_cleanup"` with `state = {"file": {...}}` returns REVIEW / TRASH /
  KEEP / ARCHIVE. `hermes verdict file <path>` runs both on a real file.
- `recipe: "tool_result"` with `state = {"tool", "arguments", "result", ...}` returns `flag` or
  `ok`; it powers the opt-in post-tool review.
- `recipe: "memory_gate"` with `state = {"proposal": "...", "existing": "..."}` returns
  `STORE` / `SKIP` / `BLOCK` / `CONFLICT` / `REVIEW`; it powers the opt-in memory-write gate
  (`memory_gate: shadow|block`).
- `recipe: "done_check"` with `state = {"response": "...", "changed_paths": [...], "attempt": 0}`
  returns `CONTINUE` (the reply describes a plan or claims a result without reporting an
  execution) or `FINISH`; it powers the completion check after edits (`verify_gate`).
- `recipe: "inbound_triage"` with `state = {"message": "...", "chat_type": "group", ...}` returns
  `SKIP` (spam, or group chatter not addressed to the assistant) or `RESPOND`; it powers the
  inbound message triage (`inbound_triage`).
- `recipe: "grounding"` with `state = {"response": "...", "tool_results": [{"tool", "result"}]}`
  returns `FLAG` (the reply states results absent from the tool output) or `OK`; it powers the
  reply grounding check (`grounding`).
- Knowledge graph: `recipe: "kg_type"` with `state = {"item": {...}, "kind": "entity"|"relation", "types": {...}}`
  picks a type from your ontology (or `NEW_TYPE`); `recipe: "kg_ingest"` with
  `state = {"item", "scope", "source", "existing"}` returns ADD / SKIP / QUARANTINE / REVIEW;
  `recipe: "kg_assert"` with `state = {"claim", "source", "existing"}` returns ASSERT / REJECT /
  CONFLICT / REVIEW; `recipe: "kg_merge"` with `state = {"node_a", "node_b"}` returns MERGE /
  KEEP_SEPARATE / REVIEW; `recipe: "kg_conflict"` with `state = {"new", "existing", "source"}`
  returns SUPERSEDE / KEEP_EXISTING / KEEP_BOTH / REVIEW; `recipe: "kg_maintain"` with
  `state = {"item", "usage"}` returns KEEP / DEPRECATE / PRUNE / REVIEW. From the CLI:
  `hermes verdict graph <type|ingest|assert|merge|conflict|maintain> state.json [--short]`;
  a JSON array of states runs each item.

## Knowledge graph work

Keep the graph's own rules in the state, not in the questions: `scope` (what the graph covers),
`types` (your ontology), `source` (the passage the claim came from) and `existing` (the facts
already in the graph). Run the recipes in order as a candidate flows through: `kg_type` to fit
it into the ontology, `kg_ingest` to decide whether it enters, `kg_assert` for relations,
`kg_merge` when a node might be a duplicate, `kg_conflict` when a new claim contradicts a stored
fact, and `kg_maintain` on a schedule to keep, deprecate or prune what is there. A `SKIP`,
`KEEP_SEPARATE`, `KEEP_EXISTING` or `PRUNE` is a decision — do not overrule it because the
extraction model sounded confident; a `REVIEW` or `CONFLICT` is a question for a human.

## Custom recipes

Users can add their own recipes in `$HERMES_HOME/verdict/recipes.yaml` (or the path in
`recipes_file`): questions in wire form, rules with `when` conditions (`at_least`, `at_most`,
`equals`, `is_set`, `all`, `any`, `not`), a `default` verdict and optional `guards`. List them
with `hermes verdict recipes`, validate the file with `hermes verdict recipes --validate`, and
simulate a policy with `hermes verdict try <recipe> state.json --answers answers.json`. Worked
examples — including a custom KG entity-resolution recipe and a custom post-tool check — are in
`examples/` in the plugin directory.

Uncertainty is addressable: `confidence:<question>` is the probability behind a choice (or the
model's explicit confidence), `margin:<question>` is the picked option's probability minus the
runner-up's, and `between: [key, low, high]` is an inclusive band — the shape of an abstain rule
(`between: [confidence:team, 0.0, 0.7]` means "not settled"). A missing confidence or margin is
"not a number", so the condition does not match: absent uncertainty never looks like certainty.
A verdict of `=<question>` returns that answer's value, so a routing recipe can name its target
when the options come from the state, and a `because` string can quote an answer as `{question}`.

## Calibration feedback

When the approval reviewer escalates a command and a person answers, their answer grades that
decision automatically (`approval_outcomes`): a denial upholds it, an approval overturns it.
After every human outcome, the built-in self-improvement loop replays the journal (no model
call, no extra spend), records a calibration snapshot, and with `self_improve: apply` (the
default) may apply one threshold override under guardrails: at least `self_improve_min_graded`
(5) human-resolved decisions with a choice, at least `self_improve_min_new` (5) new graded
decisions for that recipe between changes, no command a person denied approved, no increase in
false denies, strictly lower tuning cost, and a move of at most `self_improve_max_step` (0.1;
score questions 0.25). Only numeric thresholds in declarative policies change — never questions,
rules or prompts; the base recipe is untouched. The loop reverts an override automatically if
it later approves a command a person denied (vs the base) or, after enough new evidence, has a
worse cost than the base. `self_improve: report` records proposals (and due rollbacks) without
changing behavior; `off` disables the loop, and existing overrides stay active until reverted.
`hermes verdict calibrate --tune` remains an advisory replay, and
`hermes verdict self-improve [run|status|revert <recipe>]` inspects or forces the loop.
Human outcomes can be marked for any recipe: `hermes verdict outcome <id> upheld|overturned
[--choice once|deny|...]`; approve-family choices (`once`, `approve`, `yes`, `allow`) and
deny-family choices (`deny`, `no`, `block`, `reject`) feed tuning/self-improvement, while no
choice grades calibration only. `hermes verdict trends [days]` returns daily UTC buckets of
decisions, spend and uphold rate. The sample only contains commands the model escalated, and
the report says so.

## Reading the result

`decision.verdict` is the outcome, `decision.rule` names the rule that fired, `decision.because`
explains it, and `decision.trace` lists every rule tested with its values. `hermes verdict
explain <id>` prints the same trace for a past decision; `hermes verdict stats` shows spend,
cache hits, operator uphold rate and a 24h overview; `hermes verdict status` shows active gate
modes, which gates fired in the last 24h with verdict mix, spend and recent/all-time accuracy.
`hermes verdict profile [observe|guarded|strict]` prints a recommended settings set for the
opt-in gates (guarded is the production default; inbound triage stays shadow there because its
enforced action drops messages). `hermes verdict calibrate` scores recorded answers against
marked outcomes (Brier score, reliability bins per question, per-recipe and per-route accuracy and
advisory suggestions) and `--svg cal.svg` writes a reliability diagram, so thresholds can be tuned
from evidence instead of guesses. `hermes verdict calibrate --tune` replays the approval
thresholds over human-resolved decisions, and the automatic loop applies/rolls back safe
threshold overrides after outcomes (`hermes verdict self-improve status`). `hermes verdict eval <dataset.json>` runs labeled
cases through the real gate (real provider and redaction) and reports verdict-vs-label, raw
answers, false passes and a replay sweep over every numeric threshold, so a threshold can be
checked against real readings rather than a fake transport. `hermes verdict sweep files <dir>`
runs `file_cleanup` over old files for a cleanup digest.

## Providers and limits

`hermes verdict status` shows the active route chain, price, spend, cache and breaker state.
Supported providers: opencode_go (jev-1.16, jev-1.14, gemini-decision-2, gemini-decision-1),
typesafe (jev-latest), openai (gpt-6-luna, Decisions API), ollama (laya, tev1), custom. The
`openai` route speaks the OpenAI Decisions wire format; the others speak the decision-model
contract; a chain may mix them. A chain fails over in order; if every route fails the call
returns `provider_error` with the attempts. Do not guess a fallback answer.
Optional routing intelligence: `local_first: true` tries loopback/free routes first and falls
through on low confidence or latency (`local_first_min_confidence`,
`local_first_max_latency_ms`); `disagreement_mode: shadow|enforce` with `disagreement_recipes`
asks a second route on high-stakes recipes and records/guards disagreement (fail-closed
actions: approval `ESCALATE`, tool/memory gate `BLOCK`, completion `CONTINUE`, grounding
`FLAG`, inbound triage `RESPOND`, post-tool `flag`). Both are off by default; disagreement
checks bypass the cache and budget every route. Worked custom recipes and state templates
for memory, completion, grounding and KG are in `examples/`.
