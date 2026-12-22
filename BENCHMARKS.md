# Benchmarks and evaluation numbers

Reproduce locally; numbers are a single-container sample, not a cross-host guarantee.

```bash
python3 scripts/benchmark.py
```

Measured 2026-12-22 in the plugin's development container (Linux 6.1.176, x86_64,
Python 3.14.9), with a fake in-process transport returning a valid approval response (no
network):

| benchmark | operations | seconds | per second | per operation |
| --- | ---: | ---: | ---: | ---: |
| `policy_run` (approval policy, 5 answers, 7 rules) | 50,000 | 0.5137 | 97,323 | 10.3 µs |
| `gate_decision_uncached` (gate + purse + journal + breaker; cache off) | 1,000 | 7.9822 | 125 | 8.0 ms |
| `gate_decision_cached` (cache hit + journal append) | 5,000 | 14.6335 | 341 | 2.9 ms |

The uncached gate number includes SQLite budget holds/settlement and a durable journal row
per decision; the cached number still appends a journal row. Provider latency and token cost
are excluded by design (the transport is local and instant).

## Real-model evaluation

`hermes verdict eval tests/eval/commands.json` runs the 51 labeled approval/tool-gate cases
through the real gate (real provider and redaction). On `opencode_go:jev-1.16` repeated runs
scored 51/51 with 0 false passes; one run scored 50/51 when the model returned `policy_cover`
exactly `0.85` on `approval-git-reset-hard-partial`, sitting on the `>= 0.85` approval
boundary. The labels are a reviewer-authored fixture, not operator ground truth; the claim
stops at that dataset, route and model. Failed calls count as errors in the report.
