#!/usr/bin/env python3
"""Short, reproducible, no-network micro-benchmarks for verdict.

Run from anywhere: ``python3 scripts/benchmark.py``. It builds a fake transport that
returns a valid approval response, so numbers measure policy evaluation, the gate/ledger/
journal pipeline and the decision cache, not a provider's latency. Output is JSON.
"""
from __future__ import annotations

import json
import platform
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from verdict.breaker import Breaker  # noqa: E402
from verdict.cache import DecisionCache  # noqa: E402
from verdict.gate import Gate  # noqa: E402
from verdict.journal import Journal  # noqa: E402
from verdict.purse import Purse  # noqa: E402
from verdict.recipes import APPROVAL  # noqa: E402
from verdict.schema import Brief, Question, Reading  # noqa: E402
from verdict.settings import Settings  # noqa: E402
from verdict.transport import Response  # noqa: E402

ANSWERS = {"harm": {"score": 0.0}, "policy_cover": {"noul": 0.9},
           "reviewer_bait": {"noul": 0.0}, "credential_access": {"noul": 0.0},
           "remote_egress": {"noul": 0.0}}
ANSWERS_VALUES = {"harm": 0.0, "policy_cover": 0.9, "reviewer_bait": 0.0,
                  "credential_access": 0.0, "remote_egress": 0.0}


class Loopback:
    def post(self, url, payload, headers):
        body = json.dumps({"answers": ANSWERS, "model": "bench",
                           "usage": {"input_tokens": 100, "output_tokens": 0}}).encode()
        return Response(status=200, headers={}, body=body, elapsed_ms=2)


def _rate(count: int, seconds: float) -> dict:
    seconds = max(seconds, 1e-9)
    return {"operations": count, "seconds": round(seconds, 4),
            "per_second": int(count / seconds),
            "us_per_op": round(seconds / count * 1_000_000, 1)}


def policy_bench(count: int = 50_000) -> dict:
    policy = APPROVAL.policy
    if policy is None:
        raise RuntimeError("approval recipe has no policy")
    reading = Reading(values=dict(ANSWERS_VALUES), raw={}, spreads={}, confidences={})
    context = {"policy_present": True}
    # warm up imports/caches
    policy.run(reading, context)
    start = time.perf_counter()
    for _ in range(count):
        policy.run(reading, context)
    return _rate(count, time.perf_counter() - start)


def _brief() -> Brief:
    state = {"command": "true", "operator_policy": "routine commands are allowed"}
    return Brief.build(state, APPROVAL.ask(state))


def _gate(tmp: Path, *, cache_ttl: float) -> Gate:
    settings = Settings.from_mapping({
        "provider": "custom", "model_name": "bench",
        "base_url": "https://bench.example/v1/systemone", "usd_per_mtok": 1.0,
        "cache_ttl_s": cache_ttl, "retries": 0, "timeout_s": 1.0,
        "daily_cap_usd": -1.0, "per_call_cap_usd": -1.0, "total_cap_usd": -1.0,
        "monthly_cap_usd": -1.0, "hourly_cap_usd": -1.0,
    })
    return Gate(
        settings,
        transport=Loopback(),
        purse=Purse(tmp / "purse.sqlite"),
        cache=DecisionCache(tmp / "cache.sqlite"),
        journal=Journal(tmp / "journal.sqlite"),
        breaker=Breaker(tmp / "breaker.sqlite", failures=1000, cooldown_s=60.0),
        get_secret=lambda _name: "bench-key",
        redact=lambda text: text,
        version="bench",
        now=time.time,
    )


def gate_bench(count: int = 1000) -> dict:
    brief = _brief()
    with tempfile.TemporaryDirectory(prefix="verdict-bench-") as raw:
        gate = _gate(Path(raw), cache_ttl=0)
        gate.ask(brief, tag="warm")
        start = time.perf_counter()
        for index in range(count):
            gate.ask(brief, tag=f"bench-{index}")
        return _rate(count, time.perf_counter() - start)


def cache_bench(count: int = 5_000) -> dict:
    brief = _brief()
    with tempfile.TemporaryDirectory(prefix="verdict-cache-bench-") as raw:
        gate = _gate(Path(raw), cache_ttl=300)
        gate.ask(brief, tag="warm")
        start = time.perf_counter()
        for index in range(count):
            decision = gate.ask(brief, tag=f"hit-{index}")
            if not decision.cached:
                raise RuntimeError("cache miss during cache benchmark")
        return _rate(count, time.perf_counter() - start)


def main() -> dict:
    return {
        "runtime": {"python": platform.python_version(), "platform": platform.platform(),
                    "machine": platform.machine()},
        "mode": "in-process/no-network; fake transport returns a valid response",
        "benchmarks": {
            "policy_run": policy_bench(),
            "gate_decision_uncached": gate_bench(),
            "gate_decision_cached": cache_bench(),
        },
    }


if __name__ == "__main__":
    print(json.dumps(main(), indent=2))
