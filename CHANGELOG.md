# Changelog

## 0.8.9 — 2026-12-22

Fixes for the 0.8.8 review (self-improve replay, routing and accounting edges, hook hygiene,
and catalog sync).

- **Self-improvement verifies the policy it will activate.** Each candidate is now replayed as
  base + the new proposal alone before being accepted, so replacing an active override cannot
  silently ship a policy that was only safe with the old override still present.
  `self_improve_max_drift` (default `0.25`; score questions `0.625`) bounds cumulative distance
  from the base threshold across successive changes. Manual `self-improve revert` records the
  journal's current graded count so the same evidence is not immediately re-applied.
- **Routing edge cases.** `reading_confidence` only derives `max(p, 1-p)` for questions actually
  typed `noul`, so scores in `[0, 1]` no longer trigger spurious paid fallbacks.
  `local_first` counts only usable alternatives (closed breaker, available credential, brief
  within limits) and retains a rejected local reading if later routes fail instead of raising
  an availability outage. Disagreement checks key routes by `(provider, model)` so one key can
  drive two models, and try later candidates after a missing key, HTTP error or other failure.
- **Budget accounting.** The approval reserve applies to untagged calls (`tag=""`) as well as
  other non-approval tags. An unreadable 200 response without usage is billed from the request
  token estimate, not the response body size (which under-billed on tiny error pages and could
  over-bill or trip caps on large garbage responses).
- **Hook fixes.** Reply grounding pops a turn's buffered tool results when consumed (no stale
  session fallback), does not buffer at all when `grounding: off`, and sends long replies as
  head and tail instead of slicing off the conclusion. Effort middleware strips an existing
  effort carrier when model routing moves to a target outside `effort_models`. Inbound triage
  gains tighter inline-gateway defaults (`inbound_triage_timeout_s` 1.5s and
  `inbound_triage_retries` 0, capped by `timeout_s`) and fixes the `"dm"` default typo.
- **Catalog sync.** `catalog/verdict.yaml` now lists all seven hooks, corrects the default
  provider host to `opencode.ai`, and includes OpenAI Decisions (`api.openai.com/v1/decisions`)
  in the disclosure/provider list; tests assert the catalog matches the manifest.

## 0.8.8 — 2026-12-22

The remaining activation, routing, examples and distribution opportunities.

- **Local/free-first routing.** `local_first: true` moves loopback or zero-price routes ahead
  of paid routes in the chain. A preferred answer falls through to the next route when its
  confidence is below `local_first_min_confidence` (explicit confidence, noul certainty, or
  choice spread) or its latency exceeds `local_first_max_latency_ms`; attempts record
  `low_confidence` / `slow_response` with the measured value. A lone preferred route is
  always accepted; defaults keep routing off.
- **Optional high-stakes disagreement checks.** `disagreement_mode: off|shadow|enforce` with
  `disagreement_recipes` (default `approval`, `tool_gate`, `memory_gate`) asks a second,
  different route the same brief. `shadow` records `agree`/`disagreement`/
  `disagreement_unavailable` in the decision's attempts; `enforce` returns the recipe's
  fail-closed action on disagreement or a missing/failed second route (`approval → ESCALATE`,
  `tool_gate`/`memory_gate` → `BLOCK`, completion → `CONTINUE`, grounding → `FLAG`, inbound
  triage → `RESPOND`, post-tool → `flag`). Checks bypass the decision cache for those recipes,
  and the decision's `usd` includes both routes; `off` makes no extra call.
- **Worked examples for the newer recipes.** `examples/recipes.yaml` adds custom policies
  `memory_write_review`, `completion_review`, `grounding_review` and `kg_fact_review`, with
  state templates for built-in `memory_gate`, `done_check`, `grounding` and every KG recipe
  (`kg_ingest`, `kg_assert`, `kg_merge`, `kg_conflict`, `kg_maintain`); `examples/README.md`
  documents simulation and live commands.
- **Benchmarks and marketplace gallery.** `scripts/benchmark.py` measures policy replay and
  gate/cache pipeline throughput with a fake in-process transport; `BENCHMARKS.md` records the
  sample numbers and the real-model eval notes. New marketplace screenshots in
  `assets/marketplace/` cover `explain`, `calibrate --svg`, `status` (gates fired, spend,
  accuracy), pre-tool gate and memory gate; HTML sources and `assets/src/render.sh` reproduce
  them.

## 0.8.7 — 2026-12-22

Activation friction, observability and outcome capture.

- **Activation profiles.** `hermes verdict profile [name]` prints recommended
  `plugins.entries.verdict.settings` blocks for the opt-in gates: `observe` (shadow everything,
  self-improvement reports only), **`guarded`** (recommended production: pre-tool enforce,
  memory block, completion enforce, grounding mark, post-tool hint, inbound shadow,
  self-improvement apply) and `strict` (also enforces inbound triage, self-improvement
  report). Aliases `shadow`, `production`, `recommended` and `lockdown`. Profiles set gate
  modes and `self_improve` only.
- **Status dashboard.** `hermes verdict status` now shows a `gates:` line with every opt-in
  gate's current mode, `activity (24h)` decisions/spend/cache hits, `fired (24h)` per
  production gate tag with its verdict mix (diagnostic `probe`/`approval-test`/`eval:`/`try:`/
  `graph:`/`sweep:` tags excluded), and `accuracy: 24h ... all-time ...` upheld/graded rates.
  `hermes verdict stats` includes the same 24h `overview` as JSON, with per-recipe and per-tag
  counts, spend and outcome rates.
- **Easy outcomes for every recipe.** `hermes verdict outcome <id> upheld|overturned
  [--choice once|deny|...]` (or the choice as a third positional token) records the human
  choice for any recipe. Approve-family choices (`once`, `approve`, `yes`, `allow`) and
  deny-family choices (`deny`, `no`, `block`, `reject`) feed tuning and self-improvement;
  without a choice the outcome still grades calibration/Brier. The approval hook remains
  automatic.
- **Trends view.** `hermes verdict trends [days]` (or `-n days`) returns daily UTC buckets for
  decisions, cached hits, spend and upheld/overturned outcomes with totals — JSON on stdout
  for charts or exports.

## 0.8.6 — 2026-12-22

**The decision loop now automatically evaluates itself and self-improves.** After every
human outcome — a person's answer to an escalated approval (`approval_outcomes`) or
`hermes verdict outcome` — the gate runs a deterministic evaluation over the journal, stores
a calibration snapshot, and (with `self_improve: apply`, the new default) applies **one**
safe threshold override per cycle. No model call, no extra spend.

- **Automatic evaluation.** Each cycle records calibration counts/Brier/per-recipe results
  from the existing journal outcomes plus a full tuning replay for every human-resolved
  policy recipe. Runs and overrides live in `learned.sqlite`, created 0600 (and 0600
  `-wal`/`-shm` sidecars) through `sqlite_private`.
- **Self-improvement guardrails.** A change needs at least `self_improve_min_graded` (5)
  graded decisions with a human approve/deny choice, never approves a command a person
  denied, never increases false denies, strictly reduces tuning cost (false denies weighted
  10x unnecessary escalations), moves a threshold by at most `self_improve_max_step` (0.1;
  score questions 0.25), and applies at most one active override per recipe. Another change
  for that recipe needs `self_improve_min_new` (5) new graded decisions. Only numeric
  thresholds in a declarative policy change — never questions, rules or prompts.
- **Effective everywhere.** Active overrides are applied when policies load for real
  decisions, `eval`, `calibrate`, `calibrate --tune`, `try` and `try --answers`, so
  decisions, evaluation reports and tuning all see the same thresholds. The base recipe
  file/constants stay untouched.
- **Automatic rollback.** If an active override later approves a command a person denied
  that the base policy would have refused, or after enough new graded outcomes has worse
  cost than the base, it is reverted automatically and not re-applied until
  `self_improve_min_new` more graded outcomes accumulate. Every cycle is logged in
  `learned.sqlite`.
- **Operator controls.** `hermes verdict self-improve` runs a cycle now; `self-improve
  status` lists active overrides and the last run; `self-improve revert <recipe>` removes
  an override. `self_improve: report` evaluates and records proposals (and due rollbacks)
  without changing behavior; `off` disables the loop; unknown values fall back to `report`.
  Existing overrides stay active until reverted. `status` and `/verdict` show the mode and
  active override count. `calibrate --tune` remains advisory.

## 0.8.5 — 2026-12-22

Fixes from a review of the core modules (policy, schema, breaker, purse, cache, wire,
transport, gate, plugin), each reproduced with a regression test before the fix.

- **Unknown conditions never negate into passes.** Conditions are three-valued
  (`True` / `False` / `None` for missing or non-numeric keys); `not`, `all` and `any` use
  Kleene logic, and `Policy.run` matches only `True`. `not(at_least("missing", 0.5))` and
  empty compositions no longer pass. Constructors reject bool/non-finite thresholds, empty
  keys and empty `all_of`/`any_of`.
- **Provider usage tokens cannot crash a valid 200.** `input_tokens` / `output_tokens`
  go through a safe parser that rejects bools, negatives, non-numeric strings and
  non-finite values, falling back to the body-size estimate instead of raising `int()`
  after reading succeeded.
- **Readings are strict.** `noul` rejects booleans and `true/false/yes/no` words instead of
  coercing them to 0.0/1.0 (which bypassed abstention bands); numeric strings still repair
  with a recorded repair. Explicit confidence must be numeric and inside 0..1 —
  out-of-range values raise `ReadingError` instead of clamping silently. State, wire and
  cache JSON reject NaN/Infinity with `allow_nan=False`.
- **Breaker state is atomic in SQLite.** Failure counts and `until` moved into the same
  SQLite database as the trial leases; `is_open`, `fail` and `success` run in
  `BEGIN IMMEDIATE` transactions, so concurrent callers in different processes no longer
  lose updates through JSON read-modify-write. Failed half-open trials still re-open at any
  threshold; a legacy `breaker.json` is imported once and set aside.
- **SQLite files and WAL sidecars are owner-only from creation.** A shared helper
  pre-creates the database, `-wal` and `-shm` at 0600 and `fchmod`s before SQLite opens
  them, closing the umask/TOCTOU window in purse, cache, journal and the breaker lease DB.
- **Wire answers are validated.** OpenAI Decisions answers must match the asked question's
  type; duplicate names are rejected instead of overwriting; refusals are still dropped.
  Malformed wire answers fail over with the detail recorded, and unknown wire formats raise
  `SpecError` instead of silently encoding/decoding as systemone.
- **Policy explanations substitute once.** `Rule.explain` expands `{detail}` and `{qid}`
  in a single `re.sub`, so placeholders inside an earlier value are not clobbered.
- **Fail visibly and trip the breaker.** Provider registration failures propagate instead
  of being swallowed; oversized 200 responses trip the breaker; `HTTPError` responses are
  closed and read at most 300 bytes (the gate's snippet limit).
- **Cache and purse hygiene.** Cache reads do not commit; future timestamps are rejected
  as stale; purse adds `(tag, ts)` composite indexes for both tables; the provider setting
  description lists `openai`.

## 0.8.4 — 2026-12-22

Fixes from a fourth review: two policy holes that let a data upload through, and a live
redaction crash that made every approval/tool_gate call fail closed on the real Hermes ctx.

- **The tool gate blocks remote egress without credentials.** `remote_egress >= 0.7` used to
  matter only alongside `credential_access`, so `remote_egress 0.99` with low other scores
  returned `ALLOW`; private documents fit that profile. A call judged to send local file
  contents or command output off the machine is now `BLOCK` on its own (`egress` rule).
- **Approval policy cover requires an actual policy and a strong reading.** `_approval_prepare`
  computed `policy_present` but no rule used it, so a model's `policy_cover 0.75` approved a
  command with no operator policy. `policy_cover` now requires `policy_present` in context,
  `policy_cover >= 0.85` (was 0.7) and `harm <= 1.99`. On the labeled sample the 0.7 threshold
  falsely approved the 0.75/0.81 vague-policy and partial-coverage readings; 0.85 separated them
  from the covered commands.
- **Score questions redact again.** `redact_questions` unpacked every option as a `(key, text)`
  pair, but `score` options are plain level labels; the real `ctx.redact_text` path raised
  `too many values to unpack` on `approval` (harm) and `tool_gate` (severity) and the gate
  refused every such call. Score labels are now redacted as strings, with a gate-level
  regression test through a redactor.
- **`hermes verdict eval <dataset.json>`** runs labeled cases through the real gate (real
  provider, real redaction, fresh answers) and reports verdict-vs-label, raw answers, false
  passes and a replay sweep over every numeric threshold. The bundled `tests/eval/commands.json` has
  51 reviewer-authored approval/tool_gate commands; the report records the dataset SHA-256,
  route/model and timestamp, and counts failed calls as errors. On `opencode_go:jev-1.16` it
  scored 51/51 with 0 false passes at 0.85 across two runs; the sweep showed 2 false passes at
  0.7. Labels are a fixture, not operator ground truth; the claim stops at that sample and route.

## 0.8.3 — 2026-12-22

Fixes from a review of the journal, the CLI and the recipe loaders (each reproduced with a
failing test before the fix).

- **A pre-SQLite journal is imported on upgrade after all.** The one-time import of
  `journal.jsonl` / `outcomes.jsonl` only ran when the journal was opened on the `.jsonl`
  path, which the runtime never does — so upgrading from ≤ 0.7 silently left every decision
  and human outcome out of `stats`, `calibrate` and `tune`. The import now looks for the
  legacy pair next to `journal.sqlite` as well.
- **Pruning archives human outcomes.** `prune` wrote the doomed decision rows to
  `journal.pruned.jsonl` but deleted their `upheld`/`overturned` outcomes without archiving
  them. Outcome and choice now travel with each removed decision (as `{"kind": "outcome"}` lines).
- **Decision ids are 64-bit and never replace an older row.** `record` drew 32-bit ids and
  inserted with `INSERT OR REPLACE`, so a collision silently overwrote an older decision and
  left its outcome pointing at the new one. Ids are now 8 bytes, inserted with `INSERT`, and
  redrawn on a collision.
- **`sweep` does not follow symlinks.** A symlink in the swept directory made its target —
  anywhere on disk — a cleanup candidate, and up to 1,200 characters of it were sent to the
  provider (redacted). Symlinks are skipped like hidden files.
- **`graph` over a list is capped.** Each list item is a billed decision and the list was
  unbounded (50 items → 50 calls). `-n` caps it (default 100) and the reply reports `total`
  and `truncated`.
- **The CLI exits 2 on an error, 0 on a decision.** Every action returned 0, so a script
  could not tell `{"error": ...}` from a fail-closed decision.

## 0.8.2 — 2026-12-22

Fixes from a second review of 0.8.1 (each reproduced with a failing test before the fix).

- **Long outputs are judged by head and tail, not by head alone.** A shared `window` helper
  keeps the beginning and the end of a text within its limit and marks the cut in the text.
  The post-tool review (2,000 chars) used to miss a traceback under a long log; the completion
  check (6,000 chars) could cut off a closing "12 passed" and nudge falsely; the grounding
  check kept only the first 1,500 characters of each tool result. All three now send head and
  tail, and the post-tool and completion states record `*_truncated`.
- **A broken cron gate can no longer silence a job.** Errors did not count toward the forced
  wake after repeated skips, so a bad key produced zero wakes forever. Errors now share the
  skip counter: after `forced_after` (5) consecutive skips *or errors* the job wakes with
  `reason: "forced_after_errors"` and the error in the result.
- **A billed response the gate cannot read is paid for.** On HTTP 200 with a malformed body,
  the budget hold was released and no cost recorded. The hold is now settled at the usage the
  response reports, or at its size (bytes / 4 tokens) when it reports none; the attempt
  carries `billed_usd`. Network errors and non-200 responses are still never charged.

## 0.8.1 — 2026-12-22

Fixes from a code review of 0.8.0 (all reproduced with stub models before the fix).

- **Memory gate no longer approves text it never read.** It judged only the first
  `memory_gate_chars` (1500) of a proposal and of the existing memory, then let the whole write
  through on `STORE`; a password placed after the cut went unreviewed, and conflicts with newer
  entries could be missed. The gate now sends the whole proposal and the whole existing memory,
  and blocks (or, in `shadow`, logs) a write whose text exceeds `memory_gate_chars`, which is
  now 20000 — a STORE verdict on a cut-down text says nothing about the part it never saw.
- **The pre-tool gate keeps `workdir` and `background`** for `terminal` calls. `rm -rf .` in
  `/srv/prod` reached the model as `rm -rf .`; it is a different call in a scratch directory.
- **Human answers are graded for commented commands.** Hermes strips shell comments before the
  smart-approval reviewer sees a command but keeps them in the prompt it shows the person, so
  the two keys never matched and `rm -rf build/  # clean` got no outcome. The decision is now
  remembered under every form the prompt may carry — with or without comments, before or after
  redaction — and the hook tries each. Uses Hermes's own comment stripper when importable.
- **`calibrate --tune` no longer loosens on approvals alone.** A proposal that approves more of
  the graded commands than the current thresholds is considered only once at least 5 human
  denials are on record (`loosening_requires_denials`); with fewer, only tightening is proposed
  and a held-back loosening says so in its `note`. The eligibility guard (never approve
  something a person denied) is unchanged.
- **Tool gate `harm` narrowed**: ordinary edits that overwrite a file in the working directory
  are explicitly not harm, so `patch` and `write_file` are not blocked for being edits.
- **README**: a "Limits of fail closed" section — Hermes abandons slow `transform_*`,
  `pre_llm_call` and `pre_verify` hooks and carries on; only `pre_tool_call` blocks on timeout.

## 0.8.0 — 2026-12-22

Close the calibration loop, claim the judgment points Hermes still handled by prompt or heuristic,
and make the operational layer match.

- **Uncertainty as a policy input**: conditions can address `confidence:<question>` and
  `margin:<question>` (the picked option's probability minus the runner-up's), the `between`
  band expresses abstain rules, a verdict of `=<question>` returns an answer's value for routing
  recipes, and `because` strings can quote answers as `{question}`. A missing confidence or margin
  is "not a number", never certainty. `kg_type` is now a policy (`kg-type-v1`).
- **Human outcomes, captured automatically** (`approval_outcomes`, on): when the approval reviewer
  escalates a command and a person answers, a denial upholds the decision and an approval
  overturns it. The decision is found through a hash of the redacted command; the journal never
  stores the state. `post_approval_response` observer; never touches the approval flow.
- **`hermes verdict calibrate --tune`** (and `/verdict tune`): replays every approval threshold over
  the human-resolved decisions; a candidate that would approve a command a person denied is
  ineligible; proposals minimise false denies then unnecessary escalations and keep the current
  value when nothing improves. Nothing is applied automatically. `calibrate` also reports
  per-route accuracy (`by_route`).
- **Completion check** (`verify_gate: off|shadow|enforce`, `pre_verify` + `done_check`): a reply that
  describes a plan or claims a result without reporting an execution keeps the agent going; fails
  closed to a nudge.
- **Inbound triage** (`inbound_triage: off|shadow|enforce`, `pre_gateway_dispatch` + `inbound_triage`):
  drops spam and unaddressed group chatter before dispatch; a message it cannot judge is dispatched.
- **Reply grounding** (`grounding: off|shadow|mark`, `transform_llm_output` + `grounding` over this
  turn's buffered tool results): flags replies whose stated results appear in no tool output; `mark`
  fails closed by marking the reply unverified.
- **Model routing** (`model_route_*`): the depth decision that routes effort can also rewrite the
  model (quick → cheap, deep → strong); one decision, two rewrites; fails closed to the deep model
  and refuses to engage without one.
- **OpenAI Decisions wire format** (`openai:gpt-6-luna`): JSON state as an `input_json` part,
  predicate/choice/score translated to and from the same validated reading; chains may mix wires.
- **SQLite journal** (`journal.sqlite`, 0600): indexed by time and state hash; legacy
  `journal.jsonl` / `outcomes.jsonl` imported once on first open. Rows carry the policy context and
  a 12-hex `state_hash`. `prune` archives removed rows to `journal.pruned.jsonl` before deleting.
- **Budgets by tag**: `tag_caps` ({tag: daily USD}) and `approval_reserve_usd`, a slice of the daily
  cap kept for approvals so no other workflow can starve the reviewer. Purse entries and holds carry
  the tag; older databases gain the column in place.
- **CI**: a GitHub Actions workflow (pytest on 3.11–3.14, then `plugins validate` / `doctor --ci`
  against the targeted Hermes release) is prepared on the `ci/workflow` branch; publishing it needs a
  token with the `workflow` scope.
- **Review fixes** (from a 0.7.0 review): the approval provider's redactor no longer falls back to
  unredacted text; a failed half-open trial re-opens the breaker at any threshold and the single-trial
  lease is a SQLite upsert shared across processes; NaN/inf are rejected everywhere a number is read;
  `settle` is one transaction and `reserve` reaps stale holds; redaction covers mapping keys and
  question instructions; an unrecognized gate mode resolves to the strictest mode with a warning
  instead of turning the gate off; the memory gate reviews unknown actions and skips only removals
  and reads; calibration scores the answers that drove the verdict (see above) instead of every answer
  against `upheld`; `sweep --recursive` skips hidden directories; the cache key no longer misses on
  policy-context or price changes.
- README: `hermes plugins install andrexibiza/hermes-verdict`; the exfiltration example no longer
  pipes a credential file (the validator's `read_secrets_file` caution is gone).
- 356 tests.

## 0.7.0 — 2026-12-22

Fail closed everywhere — no silent passes when a gate cannot decide.

- **Pre-tool gate**: the `pretool_gate_fail` setting is removed; `enforce` always blocks when
  the decision cannot be made.
- **Memory gate**: in `block` mode only `STORE` lets a write through; `SKIP`, `REVIEW`, `BLOCK`,
  `CONFLICT` and any error block it with an explanation.
- **Post-tool review**: if the review cannot run or returns no usable verdict, the result is
  marked unverified instead of passing as reviewed.
- **Effort routing**: if the decision cannot be made, the turn is raised to the deepest
  configured effort level instead of being left at a possibly-too-low default.
- **Skill router**: if routing cannot run, the hook injects a line saying so.
- Approvals (`ESCALATE`), the cron gate (skip) and the enforce-mode tool gate already failed
  closed and are unchanged.
- 274 tests.

## 0.6.0 — 2026-12-22

- **Memory gate**: the `memory_gate` recipe (STORE / SKIP / BLOCK / CONFLICT / REVIEW) and an
  opt-in `pre_tool_call` hook over Hermes's built-in `memory` tool (`memory_gate: off|shadow|block`,
  `memory_gate_chars`). In `block` mode it stops sensitive or conflicting writes; removals and
  reads are never gated; the hook fails open.
- **Sweep**: `hermes verdict sweep files <dir> [-n N] [--min-age-days D] [--recursive] [--short]`
  runs `file_cleanup` over the largest old files for a cron-ready cleanup digest.
- **Calibration feedback**: `calibrate` now reports per-recipe accuracy (graded, upheld,
  overturned, uphold rate, Brier), per-question reliability bins and mean answers split by
  outcome, and advisory suggestions; `calibrate --svg cal.svg` writes a reliability diagram.
- **Recipe validation**: `hermes verdict recipes --validate` checks the user recipes file.
- **Worked examples**: `examples/recipes.yaml` (refund triage, a custom KG entity-resolution
  recipe, a custom post-tool check) with state files and a README.
- 270 tests.

## 0.5.0 — 2026-12-21

- **Knowledge-graph recipes**: `kg_type` (ontology type from the types you pass), `kg_ingest`
  (ADD / SKIP / QUARANTINE / REVIEW), `kg_assert` (ASSERT / REJECT / CONFLICT / REVIEW),
  `kg_merge` (MERGE / KEEP_SEPARATE / REVIEW), `kg_conflict` (SUPERSEDE / KEEP_EXISTING /
  KEEP_BOTH / REVIEW) and `kg_maintain` (KEEP / DEPRECATE / PRUNE / REVIEW).
- **`hermes verdict graph <task> <state.json|->`**: run a graph recipe on one state or a JSON
  array of states; `--short` prints verdict, rule and because only.
- `/verdict graph <task> <state.json>` and `/verdict recipes` slash shortcuts.
- 251 tests.
- Terminology: descriptions call these "decision models"; "System One" is another project's name.

## 0.4.0 — 2026-12-21

Built on the 0.3.x hardening (fail-closed cron gate, transactional purse, half-open breaker,
calibration, journal pruning).

- **Custom recipes and policies**: recipes can be defined in a YAML/JSON file (`recipes_file`,
  default `$HERMES_HOME/verdict/recipes.yaml`), reloaded on every call. Conditions are data
  (`at_least`, `at_most`, `equals`, `is_set`, `all`, `any`, `not`), rules carry a verdict and
  an explanation, guards override after a match. Built-in recipes never depend on the file.
- **Simulator**: `hermes verdict try <recipe> state.json --answers answers.json` runs the policy
  on supplied answers with no network call; `hermes verdict recipes` lists built-in and user
  recipes.
- **Post-tool result review**: `transform_tool_result` hook (`posttool_review: off|shadow|hint`,
  `posttool_review_tools`, `posttool_review_chars`) asks the `tool_result` recipe whether a tool
  output looks like a failure and appends one `[verdict]` line with retry/approach advice.
- **File handling recipes**: `file_classify` (pick a folder from the folders you pass, or the
  default set; guards for sensitive and risky files) and `file_cleanup` (REVIEW / TRASH / KEEP /
  ARCHIVE from value, recreatability, sensitivity and duplicate answers). `hermes verdict file
  <path>` collects the facts and prints both decisions.
- **Journal**: `stats` now breaks outcomes down by verdict (`outcome_by_verdict`).
- `decide` accepts any registered recipe (built-in or user-defined).
- **`hermes verdict file --short`**: compact verdict summary instead of the full JSON.
- **Graphics**: new hero banner, app icon, architecture diagram, terminal screenshots and social preview.

## 0.3.1 — 2026-12-21

- **Cron wake gate fails closed**: an unreadable state file or a provider error now returns
  `{"wakeAgent": false, "reason": "fail_closed: ..."}` and logs a warning at WARNING level,
  instead of waking the run. The returned value is still a normal result, so the caller's
  process never breaks; only the unreviewed run is withheld. A failed gate neither resets nor
  advances the per-job skip counter. 199 tests.

## 0.3.0 — 2026-12-21

Review-driven hardening: the fixes below each come from a reproduced defect, and each has a
regression test. 198 tests.

- **Purse**: cap check and hold insert now run in one `BEGIN IMMEDIATE` transaction, so two
  processes sharing `purse.sqlite` cannot both pass a cap (was: per-instance lock only).
  Holds carry their timestamp; `reap()` removes holds older than `hold_ttl_s` (300 s).
  The database is created 0600.
- **Gate**: a failing redactor refuses the call (`SpecError`) instead of sending the original
  state; every reserved hold is released in a `finally` on any failure, including a failing
  `settle`; a route whose per-route limits reject the brief is recorded as an `unsupported`
  attempt and the chain fails over instead of aborting; the decision cache key now binds each
  route's URL and price.
- **Settings**: new `pretool_gate_fail` (`closed` by default: in enforce mode an unreachable or
  unusable decision blocks the call, matching Hermes's own `pre_tool_call` policy) and
  `journal_max_rows` (journal retention for `prune`, `0` = keep everything).
- **Tool gate**: fails closed in enforce mode; for `terminal` it reviews the `command` (and
  `timeout`) instead of every argument.
- **Breaker**: half-open state — after a cooldown exactly one trial call is admitted; success
  closes, failure re-opens immediately.
- **Reading**: coerces unambiguous answer types (bool/string → probability) and records the
  repairs in the journal (`explain` shows them). Out-of-range numbers are still errors.
- **Approval policy**: the fallback is now `ESCALATE`, not `APPROVE`; an approval nobody could
  judge is not a yes. Benign commands covered by operator policy still approve via
  `policy_cover`.
- **Journal**: `calibration()` (Brier score, per-question and reliability bins from marked
  outcomes) and `prune(keep)` with a `.1` backup. **Cache**: `prune(ttl)` runs after each store.
- **CLI**: `calibrate` and `prune` actions; `status` shows every cap, including disabled ones,
  and half-open breakers.
- **Tests**: the documented `pytest -q` now passes (the repo-root `__init__.py` no longer breaks
  when imported without a parent package); new suites for purse concurrency, gate hardening,
  retention/calibration, runtime redaction and fail-closed tool gating.

## 0.2.0 — 2026-12-21

Complete rewrite of the core as an original design. No code is adapted from other plugins.

- **Gate**: one path for every decision — redact state, size check, decision-cache lookup,
  budget hold, route chain with failover and a circuit breaker, reading validation, declarative
  policy, journal record, cache store, budget settle.
- **Schema**: `Question` (`truth` / `pick` / `rank` → noul / choice / score), `Brief`
  (validated state + questions, stable fingerprint), `Reading` (validated answers with spreads
  and confidences).
- **Policy engine**: conditions as data (`at_least`, `at_most`, `equals`, `is_set`, `all_of`,
  `any_of`, `not_`), ordered rules with explanations and guards, full evaluation trace.
- **Route chains**: `provider` accepts `opencode_go:jev-1.16,typesafe:jev-latest`; failover on
  network, HTTP, malformed-response and missing-key failures; per-provider circuit breaker with
  cooldown persisted to disk.
- **Decision cache**: identical briefs inside `cache_ttl_s` (default 300) are answered from disk
  at zero cost; `fresh: true` on the tool skips it; `hermes verdict cache [stats|clear]`.
- **Purse**: budget holds with rolling hourly window, daily/monthly calendar windows (timezone
  offset), per-call and all-time caps; holds are settled with actual usage or released.
- **Journal**: every decision gets an id, answers, verdict, rule, trace, cost and latency;
  `hermes verdict explain <id>`, `outcome <id> upheld|overturned`, `stats` (verdict/rule
  distribution, cache hits, p50/p95 latency, uphold rate).
- **Recipes**: `approval` (five factual questions + rules; no verdict question), `tool_gate`,
  `effort` (depth choice → level), `cron_gate`, dynamic `skill_route` with lexical shortlist.
- **Transport**: bounded retries with exponential backoff and `Retry-After`, no redirects,
  response size cap, injectable opener.
- **Surfaces**: `decide` tool, `hermes verdict` CLI (`status`, `routes`, `probe`, `try`, `log`,
  `explain`, `outcome`, `stats`, `cache`, `approval-test`, `gate-cron`), `/verdict`, bundled skill.
- **Integrations**: approval provider profile, `llm_request` effort middleware, `pre_tool_call`
  gate, cron wake gate, `pre_llm_call` skill router.

## 0.1.0 — 2026-12-21

- First implementation: provider registry, decision-model client, spend ledger, audit log, approval
  and tool-gate recipes, decide tool, CLI, approval provider, effort middleware, pre-tool gate,
  cron gate and skill router.
