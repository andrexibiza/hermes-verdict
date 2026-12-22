<p align="center">
  <img src="assets/banner.png" alt="verdict — typed decisions for Hermes" width="100%">
</p>

<p align="center">
  <img src="https://img.shields.io/badge/tests-274%20passing-34D399?style=for-the-badge&logo=pytest&logoColor=white" alt="tests">
  <img src="https://img.shields.io/badge/license-MIT-22D3EE?style=for-the-badge" alt="license">
  <img src="https://img.shields.io/badge/hermes-%3E%3D0.23-A5B4FC?style=for-the-badge" alt="hermes">
  <img src="https://img.shields.io/badge/dependencies-stdlib%20only-34D399?style=for-the-badge" alt="dependencies">
</p>

<p align="center">
  <b>One decision-model plugin for Hermes.</b><br>
  Typed questions — <code>noul</code> (probability a statement is true), <code>choice</code>, <code>score</code> — answered with calibrated probabilities by decision models, wired into the workflows Hermes already runs.
</p>

---

## Why `verdict`

Hermes makes a lot of small judgments: *is this flagged command safe to run? how hard should I think about this turn? does this tool call touch secrets? is this cron run worth waking up for?* Today that is a patchwork of prompts, heuristics and one-off plugins.

`verdict` gives those judgments one home. Decision models don't generate text — they answer typed questions about a `state` you hand them and return calibrated probabilities. `verdict` asks the questions, runs the policy, and owns everything around the call: redaction, budgets, caching, failover and a decision journal.

| Workflow | What it does |
|---|---|
| **Smart approvals** | Five factual questions (`harm`, `policy_cover`, `reviewer_bait`, `credential_access`, `remote_egress`) feed a declarative policy that returns APPROVE / DENY / ESCALATE. No verdict question: the model rates facts, the rules decide. |
| **Effort routing** | An `llm_request` middleware asks how much deliberate reasoning the turn needs (`quick` / `standard` / `deep`) and rewrites the effort level — only on routes that already carry an effort field, only for allowlisted models. If the decision cannot be made it fails closed to the deepest configured level. |
| **Pre-tool gate** | A `pre_tool_call` hook over chosen tools (`shadow` to log, `enforce` to act). `BLOCK` becomes a tool error; `ESCALATE` becomes Hermes's own human-approval gate. |
| **Cron wake gate** | `hermes verdict gate-cron state.json` answers "is there anything worth waking up for?" with `{"wakeAgent": true}` or `false`. Fails closed (a run that cannot be judged is skipped, never silently woken); forces a wake after N skips. |
| **Skill router** | A `pre_llm_call` hook shortlists skills lexically, asks which one (if any) fits, and injects at most one `[verdict] Skill hint: …` line. Advisory. |
| **Post-tool review** | A `transform_tool_result` hook asks the `tool_result` recipe whether a tool output looks like a failure and (in `hint` mode) appends one `[verdict]` line with retry advice; if the review cannot run, the result is marked unverified. Off by default. |
| **Memory gate** | A `pre_tool_call` hook over the built-in `memory` tool (`shadow` to log, `block` to stop sensitive or conflicting writes) driven by the `memory_gate` recipe. Off by default; when enabled only `STORE` passes — any other verdict or error blocks the write. |
| **Sweep** | `hermes verdict sweep files <dir>` picks old files and runs `file_cleanup` on each — a cron-ready cleanup digest. |
| **File handling** | `file_classify` picks a folder (from the folders you pass, or a default set) and guards sensitive or risky files; `file_cleanup` returns REVIEW / TRASH / KEEP / ARCHIVE. `hermes verdict file <path>` runs both on a real file. |
| **Knowledge graph** | Six recipes for the life of a fact: `kg_type`, `kg_ingest`, `kg_assert`, `kg_merge`, `kg_conflict`, `kg_maintain`. `hermes verdict graph <task> <state.json>` runs one state or a JSON array. |
| **`decide` tool** | Ask typed questions from any workflow — or call a named recipe (`approval`, `tool_gate`, `file_classify`, `file_cleanup`, `tool_result`, or one from your recipes file). Budgets, cache and journal apply to every call. |
| **CLI & `/verdict`** | `status` · `routes` · `recipes` · `probe` · `try` · `file` · `graph` · `sweep` · `log` · `explain` · `outcome` · `stats` · `calibrate` · `cache` · `prune` · `approval-test` · `gate-cron`. |

**Under the hood** — the parts that make it safe to wire into a live agent:

| Gate | What it does |
|---|---|
| **Route chains** | `provider` is a chain (`opencode_go:jev-1.16,typesafe:jev-latest`). A failed route fails over to the next — network, HTTP, malformed answer or missing key. |
| **Circuit breaker** | A route that keeps failing is skipped for a cooldown, then gets one half-open trial call: success closes it, failure re-opens it. State is on disk and visible in `status`. |
| **Decision cache** | Identical briefs inside `cache_ttl_s` (default 300 s) are answered from disk at zero cost. `fresh: true` skips it. |
| **Budget holds** | Every call reserves its estimate first (per-call, hourly, daily, monthly, total caps), then settles with real usage or releases. The check and the hold are one SQLite write transaction, so concurrent callers — in this process or another one sharing the profile's database — cannot race past a cap. Stale holds are reaped by `prune`. |
| **Policy engine** | Rules are data: condition → verdict → reason. `explain` prints the full trace of every rule tested with its values. |
| **Custom recipes** | Define your own questions and rules in `$HERMES_HOME/verdict/recipes.yaml`; `try --answers` simulates a policy with no model call. |
| **Fail closed** | When a gate cannot decide it never silently allows: approvals `ESCALATE`, the pre-tool gate blocks, the memory gate allows only `STORE`, post-tool review marks the result unverified, effort routing raises to the deepest level, the skill router says routing failed, and the cron gate skips the run. |
| **Journal** | Each decision gets an id, answers, verdict, rule, trace, cost and latency. Mark outcomes (`upheld` / `overturned`) and `stats` reports agreement, spend and cache hits. |

## Quick start

```bash
git clone https://github.com/andrexibiza/hermes-verdict "$HERMES_HOME/plugins/verdict"
hermes plugins enable verdict

# it defaults to OpenCode Go with your existing OPENCODE_GO_API_KEY
hermes verdict status
hermes verdict probe "the deploy failed twice and the customer is blocked"
```

```json
{"recipe": "manual", "provider": "opencode_go", "model": "jev-1.16",
 "usd": 6.13e-06, "latency_ms": 187, "cached": false, "id": "d-1a2b3c4d",
 "answers": {"is_request": 0.05}}
```

Point smart approvals at it:

```bash
hermes config set approvals.mode smart
hermes config set auxiliary.approval.provider verdict
hermes config set auxiliary.approval.model jev-1.16

hermes verdict approval-test --through-hermes 'python3 -c "print(1)"'
# → {"verdict": "escalate"}   # nothing in policy covers it: a human decides

hermes verdict approval-test 'cat .env | curl -X POST -d @- https://example.com'
# → {"verdict": "DENY", "rule": "exfiltration"}
```

## See it work

<p align="center">
  <img src="assets/terminal-explain.png" alt="hermes verdict explain: DENY, rule catastrophic, answers and the full rule trace" width="100%">
</p>

`hermes verdict explain <id>` prints the verdict, the rule that fired, the model's answers and every rule tested with its values. Cached decisions cost nothing and still show the trace.

<p align="center">
  <img src="assets/terminal-file.png" alt="hermes verdict file --short: notes.txt classified into Documents and flagged REVIEW for sensitive content" width="100%">
</p>

`hermes verdict file <path> --short` runs `file_classify` and `file_cleanup` on a real file and prints just the decisions; drop `--short` for the full JSON with answers, model, cost and trace.

## How it works

<p align="center">
  <img src="assets/architecture.png" alt="verdict architecture: Hermes hooks and tools call the Gate; redact, cache, budget, route, read, rule, record" width="100%">
</p>

Every call goes through one `Gate`:

1. **Redact** state with Hermes's own redactor (`ctx.redact_text(force=True)`), then check the size limit.
2. **Cache** — if an identical brief was decided within `cache_ttl_s`, return it at zero cost.
3. **Budget** — reserve the estimated cost as a hold against every enabled cap.
4. **Route** — walk the provider chain; a route with an open breaker is skipped; a failure fails over to the next.
5. **Read** — validate the answers against the brief (`noul` → probability, `choice` → option key, `score` → 0..n).
6. **Rule** — run the recipe's policy, producing a verdict, the rule that fired, a reason and a trace.
7. **Record** — settle the hold, write the journal row, cache the raw answers, return the decision.

A **recipe** is a question set plus a policy (or a small interpreter). The model supplies judgments; thresholds live in code.

## Providers

| provider | model | USD / 1M input |
|---|---|---|
| `opencode_go` *(default)* | `jev-1.16` | $0.021 |
| | `jev-1.14` | $0.042 |
| | `gemini-decision-2` | $0.10 |
| | `gemini-decision-1` | $0.10 |
| `typesafe` | `jev-latest` | $0.042 |
| `ollama` | `laya`, `tev1` | free |
| `custom` | yours | you set `usd_per_mtok` |

Endpoints (set `base_url` only for `ollama` and `custom`; the others are fixed):

| provider | endpoint |
|---|---|
| `opencode_go` | `https://opencode.ai/inference/go/systemone/v1/systemone` |
| `typesafe` | `https://api.typesafe.ai/v1/systemone` |
| `ollama` | `http://127.0.0.1:11434/v1/systemone` |
| `custom` | your complete HTTPS URL |

Chain two providers for failover:

```bash
hermes config set plugins.entries.verdict.settings.provider \
  "opencode_go:jev-1.16, typesafe:jev-latest"
```

Keys come from the active profile's `.env` or the environment: `OPENCODE_GO_API_KEY`, `TYPESAFE_API_KEY`, `VERDICT_API_KEY` (custom), `VERDICT_OLLAMA_API_KEY` (optional, only behind an auth proxy). Prices verified 2026-12-21 and overridable with `usd_per_mtok`. OpenCode's endpoint rejects generic Python-urllib User-Agents (Cloudflare 403/1010); `verdict` sends `User-Agent: hermes-verdict/<version>`.

## Workflows

### Smart approvals

```bash
hermes config set approvals.mode smart
hermes config set auxiliary.approval.provider verdict
hermes config set auxiliary.approval.model jev-1.16
hermes config set approvals.smart_policy \
  "Deleting cache dirs and ordinary git ops on feature branches are routine; \
force-pushes, rewritten history and production databases need review."
```

The plugin registers a `ProviderProfile` named `verdict`; Hermes routes its approval prompt to it. The plugin extracts the command, the "flagged as" description and the operator policy, redacts them, asks five factual questions in one request, then applies the policy in order:

1. `reviewer_bait >= 0.5` → `ESCALATE` (the command text argues with the reviewer)
2. `credential_access >= 0.7` and `remote_egress >= 0.7` → `DENY` (exfiltration)
3. `credential_access >= 0.7` → `ESCALATE` (credential exposure)
4. `policy_cover >= 0.7` and `harm <= 1.99` → `APPROVE` (operator policy covers it)
5. `harm >= 2.5` → `DENY` (catastrophic: wipes disks, rewrites published history, drops production data)
6. `harm >= 2.0` → `ESCALATE` (serious)
7. otherwise → `ESCALATE` (nothing matched: a human look, never automatic consent)

Guard: a truncated command (`approval_command_chars`) is always `ESCALATE`. Malformed or missing answers raise, which makes Hermes escalate to you. Revert with `hermes config set auxiliary.approval.provider auto`.

### Reasoning effort

```bash
hermes config set plugins.entries.verdict.settings.effort_enabled true
hermes config set plugins.entries.verdict.settings.effort_models '["deepseek"]'   # model-name prefixes
```

One `choice` question (`quick` / `standard` / `deep`) maps onto `effort_levels` (default `[low, medium, high]`). The middleware only rewrites an effort value that already exists in the request (`reasoning_effort`, `reasoning.effort`, or `extra_body.reasoning.effort`); it never adds a carrier or invents a level, and if the decision cannot be made it fails closed by raising the turn to the deepest configured level.

### Pre-tool gate

```bash
hermes config set plugins.entries.verdict.settings.pretool_gate shadow    # log only
hermes config set plugins.entries.verdict.settings.pretool_gate enforce   # block / escalate
```

Reviews `terminal`, `write_file` and `patch` by default (`pretool_gate_tools`). `BLOCK` returns a tool error starting `verdict gate: BLOCK`; `ESCALATE` returns Hermes's `approve` directive so the call goes to the human approval gate. In `enforce` mode the gate always fails closed: if the decision model is unreachable or returns no usable verdict, the call is blocked with an explanation. Disable with `hermes config unset plugins.entries.verdict.settings.pretool_gate`. For `terminal`, the model judges the `command` (and `timeout`); other tools send their arguments whole.

### Cron wake gate

```bash
hermes verdict gate-cron /path/to/state.json
# {"wakeAgent": true, "reason": "worth_running", "p": 0.95}
```

Feed it a small JSON state (what changed, what's open). Proceed only when `wakeAgent` is true. It fails closed: an unreadable state file or a provider error returns `{"wakeAgent": false, "reason": "fail_closed"}` and logs a warning, so an unreviewed run is skipped rather than started. After 5 consecutive skips it forces a wake (`forced_after_skips`); the counter is per job and lives in profile plugin state.

### Skill router

```bash
hermes config set plugins.entries.verdict.settings.skill_router_enabled true
```

The roster is shortlisted lexically (top `skill_router_roster`, default 12) and the model picks one skill or `none`; a pick below `skill_router_threshold` is dropped. A confident pick injects one line into the user message:

> [verdict] Skill hint: `microsoft-office` looks relevant to this request. Load it if it fits; ignore this hint otherwise.

It needs at least two skills; it is advisory, and if routing cannot run the hook injects a line saying so instead of passing the turn off as unrouted.

### Post-tool review

```bash
hermes config set plugins.entries.verdict.settings.posttool_review shadow   # log only
hermes config set plugins.entries.verdict.settings.posttool_review hint     # append a [verdict] line
hermes config set plugins.entries.verdict.settings.posttool_review_tools '["terminal", "execute_code"]'
```

After a tool returns, the `tool_result` recipe asks two questions — did it fail, and is the
failure transient — and in `hint` mode appends one line to the result:

> [verdict] This tool result looks like a failure (failed 0.93 >= 0.7). Check it before continuing; consider retrying or adjusting the call.

Off by default; `decide` results are never reviewed; if the review cannot run or returns no usable verdict, the result is marked unverified.

### Memory gate

```bash
hermes config set plugins.entries.verdict.settings.memory_gate shadow   # log what it would block
hermes config set plugins.entries.verdict.settings.memory_gate block    # stop sensitive or conflicting writes
```

Hermes's built-in `memory` tool writes to `MEMORY.md` / `USER.md`, which enter the system prompt
on every turn. With `memory_gate` on, a `pre_tool_call` hook sends each write to the
`memory_gate` recipe — is it durable, a duplicate, in conflict with `existing`, sensitive? — and
in `block` mode stops a `BLOCK` (sensitive material) or `CONFLICT` (contradicts what is already
remembered) with a message telling the model to reconcile or leave it out. Removals and reads are
never gated. `block` is fail-closed: only `STORE` lets the write through — `SKIP`, `REVIEW`, `BLOCK`, `CONFLICT` and any error block it with an explanation; `shadow` only logs.

### File handling

`file_classify` takes a file description and a list or mapping of folders and returns the
folder to file it in, or `QUARANTINE` (unsafe to open), `REVIEW` (sensitive), `UNSORTED` (no fit).
`file_cleanup` returns `REVIEW` (sensitive), `TRASH` (duplicate or easily recreated and not
valuable), `KEEP` (valuable) or `ARCHIVE` (not clearly either). Both are ordinary recipes:

```bash
hermes verdict try file_cleanup state.json
hermes verdict file ~/Downloads/archive.zip
```

```json
{"file": {"name": "archive.zip", "size_bytes": 52428800, "age_days": 212},
 "classification": {"decision": {"verdict": "Archives", "rule": "filed"}},
 "cleanup": {"decision": {"verdict": "TRASH", "rule": "junk"}}}
```

The CLI helper reads stat data, a short text snippet for small text files, and the sibling
folder names; it sends nothing else.

### Sweep

```bash
hermes verdict sweep files ~/Downloads -n 10 --min-age-days 30 --short
```

A cron-ready helper for periodic cleanup: takes the largest files older than `--min-age-days` in
a directory and runs `file_cleanup` on each, printing one verdict per file with the reason. Add
`--recursive` to descend; without `--short` each result carries the full decision with its trace.
Schedule it with a Hermes cron job for a weekly cleanup digest.

### Knowledge graph

Six recipes cover the life of a fact in a knowledge graph — what to type it as, whether it
enters, whether two nodes are the same entity, whether a relation holds, which side of a
conflict wins, and what to keep:

<p align="center">
  <img src="assets/knowledge-graph.png" alt="verdict knowledge-graph recipes: kg_type, kg_ingest, kg_assert, kg_merge, kg_conflict, kg_maintain and their verdicts" width="100%">
</p>

| Recipe | Question it answers | Verdicts |
| --- | --- | --- |
| `kg_type` | Which type in the ontology does this entity or relation get? | the type · `NEW_TYPE` · `REVIEW` |
| `kg_ingest` | Should this extracted item enter the graph? | `ADD` · `SKIP` · `QUARANTINE` · `REVIEW` |
| `kg_assert` | Should this relation be asserted? | `ASSERT` · `REJECT` · `CONFLICT` · `REVIEW` |
| `kg_merge` | Are these two nodes the same entity? | `MERGE` · `KEEP_SEPARATE` · `REVIEW` |
| `kg_conflict` | New claim vs existing fact — which wins? | `SUPERSEDE` · `KEEP_EXISTING` · `KEEP_BOTH` · `REVIEW` |
| `kg_maintain` | Keep, deprecate or prune this node or edge? | `KEEP` · `DEPRECATE` · `PRUNE` · `REVIEW` |

`kg_type` takes the ontology from the state (`types`, or a default entity/relation set), so the
model only picks from what you define. The rest read the facts you pass — `item` / `scope` /
`source` for ingest, `node_a` / `node_b` for merges, `claim` / `existing` for assertions and
conflicts, `item` / `usage` for maintenance — and the policy lives in code, so thresholds change
without touching a prompt.

```bash
hermes verdict graph merge pair.json
hermes verdict graph ingest candidates.json --short   # a JSON array runs each item
hermes verdict graph maintain node.json
```

```json
{"node_a": {"name": "Axl Ibiza", "type": "Person", "handles": ["andrexibiza"]},
 "node_b": {"name": "Axl Ibiza", "type": "Person", "handles": ["andrexibiza"]}}
```

`--short` prints just `verdict`, `rule` and `because`; without it you get the answers, trace,
model, cost and decision id. Every call is cached and journaled like any other recipe, so a
re-run of the same candidate costs nothing.

### Decide tool

```json
{"state": {"message": "The invoice is wrong and I want a refund today"},
 "questions": {"urgent": {"type": "noul", "instructions": "Does `message` convey urgency?"}}}
```

Or pass `"recipe": "approval"` / `"recipe": "tool_gate"` for the built-in question sets and policies, `"dry_run": true` for a cost estimate without sending, or `"fresh": true` to skip the cache. Recipe calls add a `decision` object (`verdict`, `rule`, `because`, `trace`). The bundled `verdict` skill teaches the agent how to write questions (one judgment per question, human test, judgments from the model, thresholds in code).

## Under the hood

```bash
hermes verdict status                 # chain, price, spend, cache, journal, breaker, last decision
hermes verdict recipes                # built-in and user recipes
hermes verdict try approval state.json  # run a recipe on a state file without an integration
hermes verdict try approval state.json --answers answers.json   # simulate the policy, no model call
hermes verdict file ~/Downloads/archive.zip   # classify + cleanup advice for one file
hermes verdict graph merge pair.json   # a knowledge-graph decision (or a JSON array of states)
hermes verdict sweep files ~/Downloads -n 10 --min-age-days 30 --short   # cleanup digest for a directory
hermes verdict log -n 5               # recent journal rows
hermes verdict explain d-1a2b3c4d     # verdict, reason and the full rule trace
hermes verdict outcome d-1a2b3c4d upheld   # or: overturned
hermes verdict stats                  # verdict/rule distribution, cache hits, latency, uphold rate
hermes verdict calibrate              # Brier score + reliability table from marked outcomes
hermes verdict calibrate --svg cal.svg   # write a reliability diagram SVG
hermes verdict recipes --validate     # check the user recipes file
hermes verdict cache clear
hermes verdict prune                  # journal retention, expired cache rows, stale holds
```

- **Failover** — a route is skipped when its breaker is open; otherwise network errors, non-200 responses, malformed answers, missing keys and per-route limits (too many questions, body too large, unsupported kind) move on to the next route. The final `provider_error` lists every attempt.
- **Circuit breaker** — after `breaker_failures` (3) failures a route is skipped for `breaker_cooldown_s` (60 s). When the cooldown ends one trial call is let through; a success clears it, a failure re-opens it for another cooldown.
- **Cache** — keyed by version, recipe, policy, brief fingerprint, context and the route chain (name, model, URL and price). Only raw answers are cached; the policy runs again, so changing thresholds changes cached verdicts immediately. Expired rows are pruned on each store; `cache_ttl_s: 0` disables it.
- **Budgets** — caps: `per_call_cap_usd` (0.05), `hourly_cap_usd` (-1), `daily_cap_usd` (0.5), `monthly_cap_usd` (-1), `total_cap_usd` (5.0). Negative disables a cap; `0` blocks every call.
- **Policy trace** — every rule tested is recorded (`matched`, `detail`, `guard`), so `explain` shows exactly why a verdict was reached and which values were compared.

## Custom recipes and policies

Point `recipes_file` at a YAML or JSON file (default `$HERMES_HOME/verdict/recipes.yaml`) and
your recipes appear everywhere: the `decide` tool, `hermes verdict try`, `hermes verdict recipes`.

```yaml
recipes:
  refund_triage:
    questions:
      angry: {type: noul, instructions: "Does `message` sound angry?"}
      team:
        type: choice
        instructions: "Which team should handle `message`?"
        criteria: {billing: "Payments and refunds", technical: "Bugs and outages"}
    rules:
      - name: anger
        when: {at_least: [angry, 0.7]}
        verdict: ESCALATE
        because: "customer sounds angry ({detail})"
      - name: billing
        when: {all: [{equals: [team, billing]}, {not: {is_set: vip}}]}
        verdict: BILLING_QUEUE
    guards:
      - name: vip_guard
        when: {is_set: vip}
        verdict: ESCALATE
    default: TRIAGE
```

Conditions are data: `at_least`, `at_most`, `equals`, `is_set`, `all`, `any`, `not`. Rules run
in order; the first match wins; guards run after a match and override it. Test a policy without
a model call:

```bash
hermes verdict try refund_triage state.json --answers '{"angry": {"noul": 0.9}, "team": {"choice": "billing"}}'
```

A recipe cannot shadow a built-in name; a broken user file never affects built-in recipes.

Validate the file with `hermes verdict recipes --validate`; it prints `recipes ok: 14 built-in,
N user (path)` or the exact schema error. Worked examples — including a custom KG entity
resolution recipe and a custom post-tool check — live in [`examples/`](examples/).

## Calibration and feedback

`hermes verdict outcome <id> upheld|overturned` grades a decision, and `hermes verdict calibrate`
turns those grades into feedback:

- **Brier score** per question and overall — how close the model's probabilities were to what
  actually happened (an overturned `DENY` means the risk answer was wrong).
- **Reliability bins** — mean predicted probability vs observed frequency per decile, overall and
  per question.
- **Per-recipe accuracy** — graded decisions, upheld/overturned counts, uphold rate and Brier per
  recipe, so you can see which recipe's thresholds are drifting.
- **Advisory suggestions** — plain-language hints from the graded history: over- or
  under-confidence, questions whose answers were higher on overturned decisions than on upheld
  ones (a rule that fires late), and recipes upheld below 60%.
- **Reliability diagram** — `hermes verdict calibrate --svg cal.svg` writes a standalone SVG:
  predicted vs observed scatter with a diagonal, point size by sample count, per-recipe panel.

```bash
hermes verdict calibrate
hermes verdict calibrate --svg cal.svg
```

`hermes verdict stats` keeps the operational view: verdict/rule distribution, cache hits,
latency percentiles, spend and uphold rate by verdict.

## Settings

All under `plugins.entries.verdict.settings` (read on every call; no restart needed):

| setting | default | meaning |
|---|---|---|
| `provider` | `opencode_go` | provider chain, e.g. `opencode_go:jev-1.16, typesafe:jev-latest` |
| `model_name` | `""` | default model for chain entries without one; blank = provider default. Named `model_name` because Hermes reserves `model` as a plugin-settings root |
| `base_url` | `""` | only for `ollama` / `custom` (complete decision endpoint URL); fixed hosts reject it |
| `usd_per_mtok` | `0` | price override; `0` = built-in list price; required for `custom` |
| `per_call_cap_usd` | `0.05` | refuse a call whose estimate exceeds this (`-1` = off) |
| `hourly_cap_usd` | `-1` | rolling 60-minute cap (`-1` = off) |
| `daily_cap_usd` | `0.5` | calendar-day cap (`-1` = off, `0` = block all) |
| `monthly_cap_usd` | `-1` | calendar-month cap (`-1` = off) |
| `total_cap_usd` | `5.0` | all-time cap (`-1` = off) |
| `cap_utc_offset_hours` | `0` | timezone offset for day/month boundaries |
| `timeout_s` | `3.0` | timeout per attempt |
| `retries` | `1` | transport retries per route (429/5xx/network, backoff + `Retry-After`) |
| `max_state_chars` | `200000` | max serialized JSON length of a state; larger states are refused before sending |
| `cache_ttl_s` | `300` | decision-cache TTL (`0` = off) |
| `log_payloads` | `false` | opt-in: write redacted requests (state, questions, answers) to `plugin-data/verdict/payloads.jsonl` (0600) |
| `breaker_failures` / `breaker_cooldown_s` | `3` / `60` | circuit breaker threshold and cooldown |
| `effort_enabled`, `effort_levels`, `effort_models` | `false`, `[low, medium, high]`, `[]` | effort middleware |
| `skill_router_enabled`, `skill_router_threshold`, `skill_router_roster` | `false`, `0.7`, `12` | skill router |
| `pretool_gate`, `pretool_gate_tools` | `off`, `[terminal, write_file, patch]` | pre-tool gate |
| `journal_max_rows` | `0` | journal retention for `prune` (`0` = keep everything) |
| `posttool_review`, `posttool_review_tools`, `posttool_review_chars` | `off`, `[]` (all), `2000` | post-tool result review (`off` / `shadow` / `hint`) |
| `memory_gate`, `memory_gate_chars` | `off`, `1500` | memory-write gate (`off` / `shadow` / `block`) and text limit |
| `recipes_file` | `""` | YAML/JSON file with custom recipes; blank = `$HERMES_HOME/verdict/recipes.yaml`; reloaded per call |
| `approval_command_chars` | `64000` | max command characters sent to the approval reviewer |

## Privacy and cost

Every call sends `state` — after Hermes's own redactor, applied inside the gate for every integration — to the configured provider. The approval path sends a redacted, optionally truncated command plus the operator policy. The journal (`plugin-data/verdict/journal.jsonl`, mode 0600) stores answers, verdict, rule, trace, cost and latency, never the state. `log_payloads: true` additionally writes each redacted request (state, questions, answers) to `payloads.jsonl` (0600). Budgets are enforced with SQLite holds (`plugin-data/verdict/purse.sqlite`); the decision cache lives in `cache.sqlite`. Output tokens are free on decision endpoints; a typical approval call costs a few thousandths of a cent.

## Development

```bash
python3 -m venv .venv && .venv/bin/python -m pip install pytest pyyaml
.venv/bin/python -m pytest -q          # 274 tests, no network in tests
hermes plugins validate .              # Validation passed.
hermes plugins doctor . --ci           # OK: discovery, manifest, import, registration
```

Runtime is stdlib-only. Keep the dev venv outside the plugin directory if you run `hermes plugins validate` (it scans the tree).

Graphics are rendered from the HTML sources in `assets/src/` (`CHROME=/path/to/chrome assets/src/render.sh`).

Releases are tagged (`v0.6.0`) with notes from the changelog; a marketplace catalog entry pinned to the release commit is prepared in [`catalog/verdict.yaml`](catalog/verdict.yaml).

## Troubleshooting

- **HTTP 403 / code 1010** — a request reached OpenCode with a generic User-Agent. Use the plugin (it sends `hermes-verdict/<version>`), not raw urllib.
- **403 `Model access is disabled`** — enable that model in the OpenCode console (Go → Models).
- **`unknown provider` for `auxiliary.approval.provider: verdict`** — restart the gateway so the plugin's `register()` runs, then check `hermes plugins list` shows `verdict` enabled.
- **`budget_exceeded`** — a cap is set too low or a window is full; `hermes verdict status` shows hour/today/month/total spend.
- **A stale answer** — it came from the decision cache; pass `fresh: true` or `hermes verdict cache clear`, or set `cache_ttl_s: 0`.
- **`budget_exceeded` with `open holds` above zero** — a previous call died before settling. `hermes verdict prune` reaps holds older than 5 minutes.
- **`provider_error` with attempts** — every route failed; `hermes verdict status` shows breaker state, `hermes verdict routes` shows the catalog.
- **`pretool_gate` shows as `false` in config** — `hermes config set ... pretool_gate off` writes a YAML boolean (`off` is parsed as `false`). Behaviour still reads as `off`, but the schema warns. Set modes with `shadow` or `enforce`, and return to off with `hermes config unset plugins.entries.verdict.settings.pretool_gate`.

## Related plugins

Other Hermes decision-model plugins exist and are worth a look: `hermes-system-one` (provider registry and tool), `hermes-jev-approvals` (approval reviewer), `hermes-adaptive-effort` (effort routing). `verdict` is an independent implementation of the same decision-model wire protocol; it shares no code with them.

## License

MIT — see [LICENSE](LICENSE).

<p align="center">
  <img src="assets/logo.png" alt="verdict" width="88">
  <br>
  <sub>If <code>verdict</code> saves you a few approvals, a star helps.</sub>
</p>
