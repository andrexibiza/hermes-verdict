# Changelog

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

- First implementation: provider registry, System One client, spend ledger, audit log, approval
  and tool-gate recipes, decide tool, CLI, approval provider, effort middleware, pre-tool gate,
  cron gate and skill router.
