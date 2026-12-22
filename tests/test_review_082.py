"""Findings from the second review (of 0.8.1), each reproduced before it was fixed.

1. The post-tool review sent only the first `posttool_review_chars`, so a traceback at the end
   of a long log never reached the model.
2. The completion check read only the first `verify_gate_chars`, so a closing "12 passed" could
   be cut off and trigger a false nudge.
3. A broken cron gate never forced a wake: errors did not count toward `forced_after_skips`.
4. Grounding kept only the first `grounding_result_chars` of each tool result.
5. A provider that answered HTTP 200 with an unusable body was never charged: the hold was
   released and no cost recorded, though the provider may have billed for it.
"""
from __future__ import annotations

import pytest

from tests.support import FakeCtx, FakeState
from verdict import text as text_module
from verdict.errors import RouteError
from verdict.gate import Decision
from verdict.integrations import cron_gate, post_tool, reply_grounding, verify_gate
from verdict.journal import Journal
from verdict.policy import Outcome
from verdict.schema import Brief, Question
from verdict.transport import Response
from support import build_gate, settings

QS = {"urgent": Question.truth("Is it urgent?")}


class Gate:
    def __init__(self, verdict="ok", rule="default", because=""):
        self.decision = Decision(recipe="x", reading=None, outcome=Outcome(verdict, rule, because),
                                 route="stub", model="stub", usd=0.0, latency_ms=1, cached=False,
                                 decision_id="d-1")
        self.states = []

    def run(self, recipe, state, **kwargs):
        self.states.append(state)
        return self.decision


# -- a shared head-and-tail window ---------------------------------------------------------------

def test_window_keeps_head_and_tail_and_marks_the_cut():
    long_text = "HEAD" + "." * 5000 + "TAIL"
    out, truncated = text_module.window(long_text, 1000)
    assert truncated is True
    assert out.startswith("HEAD") and out.rstrip().endswith("TAIL")
    assert "characters omitted" in out and len(out) <= 1000 + 60
    same, truncated = text_module.window("short", 1000)
    assert same == "short" and truncated is False


# -- 1. post-tool review sees the end of a long output ---------------------------------------------

def test_post_tool_review_sees_a_traceback_at_the_end_of_a_long_log():
    gate = Gate("flag", "failure", "traceback")
    hook = post_tool.make_hook(FakeCtx({"posttool_review": "hint", "posttool_review_chars": 2000}),
                               gate_factory=lambda: gate)
    log = "line of output\n" * 500 + "Traceback (most recent call last):\nValueError: boom\n"
    hook(tool_name="terminal", args={"command": "pytest"}, result=log, status="error")
    sent = gate.states[-1]["result"]
    assert "Traceback" in sent and "ValueError: boom" in sent
    assert gate.states[-1]["result_truncated"] is True
    assert "characters omitted" in sent


# -- 2. the completion check sees the test summary at the end --------------------------------------

def test_completion_check_sees_the_test_summary_at_the_end_of_a_long_reply():
    gate = Gate("done", "verified", "")
    hook = verify_gate.make_hook(FakeCtx({"verify_gate": "enforce", "verify_gate_chars": 6000}),
                                 gate_factory=lambda: gate)
    reply = "Here is what I changed.\n" * 700 + "Verification: pytest -q -> 12 passed in 3.0s\n"
    hook(final_response=reply, changed_paths=["a.py"], attempt=1)
    sent = gate.states[-1]["response"]
    assert "12 passed" in sent and sent.startswith("Here is what I changed.")
    assert gate.states[-1]["response_truncated"] is True


# -- 3. a broken cron gate cannot silence a job forever -------------------------------------------

def test_cron_gate_errors_count_toward_the_forced_wake():
    def broken():
        raise RuntimeError("bad key")
    store = FakeState()
    ctx = FakeCtx({})
    results = [cron_gate.gate(ctx, {"job": "nightly"}, gate_factory=broken, state_store=store,
                              force_after=5, job_id="nightly") for _ in range(5)]
    assert [r["wakeAgent"] for r in results] == [False, False, False, False, True]
    assert results[-1]["reason"] == "forced_after_errors" and "bad key" in results[-1]["error"]
    assert store.get("skips:nightly") == 0  # the counter resets on the forced wake


def test_cron_gate_errors_and_skips_share_one_counter():
    gate = Gate("skip", "nothing_new", "")
    store = FakeState()
    ctx = FakeCtx({})
    cron_gate.gate(ctx, {"job": "j"}, gate_factory=lambda: gate, state_store=store, force_after=3, job_id="j")
    cron_gate.gate(ctx, {"job": "j"}, gate_factory=lambda: (_ for _ in ()).throw(RuntimeError("x")),
                   state_store=store, force_after=3, job_id="j")
    third = cron_gate.gate(ctx, {"job": "j"}, gate_factory=lambda: (_ for _ in ()).throw(RuntimeError("x")),
                           state_store=store, force_after=3, job_id="j")
    assert third["wakeAgent"] is True and third["reason"] == "forced_after_errors"


# -- 4. grounding keeps the end of each result -----------------------------------------------------

def test_grounding_keeps_the_tail_of_a_long_result():
    store = reply_grounding.TurnResults(max_results=20, max_turns=4, now=lambda: 1.0)
    store.add("t1", "terminal", "beginning\n" + "x" * 4000 + "\nthe final line matters", limit=1500)
    kept = store.get("t1")[0]["result"]
    assert "the final line matters" in kept and kept.startswith("beginning")


# -- 5. a billed response the gate cannot read is still paid for ----------------------------------

def test_gate_charges_for_a_billed_response_it_cannot_read(tmp_path):
    body = b"<html>not json at all</html>" * 200
    h = build_gate(tmp_path, [Response(200, {}, body, 7)])
    with pytest.raises(RouteError) as caught:
        h.gate.ask(Brief.build("x", QS))
    spent = h.gate.purse.recent(5)
    assert spent and spent[0]["usd"] > 0 and spent[0]["provider"] == "opencode_go"
    assert caught.value.attempts[0]["outcome"] == "malformed_response"
    assert caught.value.attempts[0]["billed_usd"] == pytest.approx(spent[0]["usd"])


def test_gate_still_charges_the_real_usage_when_the_answer_is_unusable(tmp_path):
    import json
    body = json.dumps({"answers": {"urgent": {"noul": 7.0}}, "usage": {"input_tokens": 1234}}).encode()
    h = build_gate(tmp_path, [Response(200, {}, body, 7)])
    with pytest.raises(RouteError):
        h.gate.ask(Brief.build("x", QS))
    spent = h.gate.purse.recent(5)
    assert spent[0]["usd"] == pytest.approx(1234 * 0.021 / 1_000_000)
    assert spent[0]["tokens_in"] == 1234


def test_network_and_http_failures_are_never_charged(tmp_path):
    from support import FakeTransport
    from verdict.errors import TransportError
    h = build_gate(tmp_path, [TransportError("down"), Response(500, {}, b"err", 1)])
    with pytest.raises(RouteError):
        h.gate.ask(Brief.build("x", QS))
    assert h.gate.purse.recent(5) == []
