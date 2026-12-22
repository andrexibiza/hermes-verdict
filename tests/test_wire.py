"""The OpenAI Decisions wire format: a second wire the gate can speak behind a route."""
import json

from verdict import wire
from verdict.endpoints import resolve_chain
from verdict.errors import RouteError
from verdict.schema import Brief, Question
from support import build_gate, http_error, ok, settings

BRIEF = Brief.build({"ticket": {"body": "I was charged twice"}}, {
    "duplicate": Question.truth("Does `ticket` describe a duplicate charge?",
                                yes="Two charges for one order", no="One charge or unrelated"),
    "team": Question.pick("Which team?", {"billing": "Payments and refunds", "technical": "Bugs"}),
    "severity": Question.rank("How severe?", ("Cosmetic", "Workaround available", "Blocking")),
})
ANSWERS = [
    {"type": "predicate", "name": "duplicate", "probability": 0.81},
    {"type": "choice", "name": "team", "choice": "billing", "confidence": 0.93,
     "probabilities": [{"value": "billing", "probability": 0.93}, {"value": "technical", "probability": 0.07}]},
    {"type": "score", "name": "severity", "score": 1.1, "confidence": 0.8,
     "probabilities": [{"value": 0, "label": "Cosmetic", "probability": 0.1},
                       {"value": 1, "label": "Workaround available", "probability": 0.7},
                       {"value": 2, "label": "Blocking", "probability": 0.2}]},
]


def test_to_openai_builds_input_and_questions():
    body = wire.to_openai(BRIEF, "gpt-6-luna")
    assert body["model"] == "gpt-6-luna"
    assert body["input"] == [{"role": "user", "content": [{"type": "input_json", "data": {"ticket": {"body": "I was charged twice"}}}]}]
    questions = {question["name"]: question for question in body["questions"]}
    assert questions["duplicate"]["type"] == "predicate" and "duplicate charge" in questions["duplicate"]["instructions"]
    assert "Two charges for one order" in questions["duplicate"]["instructions"]
    assert questions["team"]["type"] == "choice" and questions["team"]["choices"] == ["billing", "technical"]
    assert "Payments and refunds" in questions["team"]["instructions"]
    assert questions["severity"]["type"] == "score" and questions["severity"]["levels"] == [
        "Cosmetic", "Workaround available", "Blocking"]
    # A string state is sent as plain input text.
    text_brief = Brief.build("just text", {"q": Question.truth("Is it short?")})
    assert wire.to_openai(text_brief, "gpt-6-luna")["input"] == "just text"


def test_from_openai_normalizes_answers_into_the_reading_shape():
    normalized = wire.from_openai(BRIEF, ANSWERS)
    assert normalized == {
        "duplicate": {"noul": 0.81},
        "team": {"choice": "billing", "probabilities": {"billing": 0.93, "technical": 0.07}, "confidence": 0.93},
        "severity": {"score": 1.1, "confidence": 0.8},
    }
    # A refusal is not an answer: the question is left out and the reading fails over.
    refused = wire.from_openai(BRIEF, [{"type": "refusal", "name": "duplicate"}] + ANSWERS[1:])
    assert "duplicate" not in refused
    # Answers are matched by name, not position; an unnamed answer is skipped.
    shuffled = wire.from_openai(BRIEF, list(reversed(ANSWERS)) + [{"type": "predicate", "probability": 0.5}])
    assert shuffled["duplicate"]["noul"] == 0.81


def test_gate_speaks_openai_decisions_on_an_openai_route(tmp_path):
    import pytest
    h = build_gate(tmp_path, [ok_json({"answers": ANSWERS, "model": "gpt-6-luna", "usage": {"input_tokens": 500}})],
                   settings_obj=settings(provider="openai:gpt-6-luna"))
    decision = h.gate.ask(BRIEF, tag="wire")
    body = json.loads(h.transport.calls[0]["payload"])
    assert h.transport.calls[0]["url"] == "https://api.openai.com/v1/decisions"
    assert body["input"][0]["content"][0]["type"] == "input_json"
    assert decision.reading.values == {"duplicate": 0.81, "team": "billing", "severity": 1.1}
    assert decision.reading.confidence("team") == 0.93
    assert decision.usd == pytest.approx(500 * 0.10 / 1_000_000)
    assert decision.model == "gpt-6-luna" and decision.route == "openai"


def test_gate_fails_over_from_openai_to_a_system_one_route_with_the_right_wire(tmp_path):
    h = build_gate(tmp_path, [http_error(500), ok({"duplicate": {"noul": 0.2}, "team": {"choice": "technical"},
                                                  "severity": {"score": 0.0}})],
                   settings_obj=settings(provider="openai:gpt-6-luna,opencode_go:jev-1.16"))
    decision = h.gate.ask(BRIEF)
    assert decision.route == "opencode_go" and decision.reading.values["team"] == "technical"
    first, second = (json.loads(call["payload"]) for call in h.transport.calls)
    assert first["questions"][0]["type"] == "predicate" and "input" in first
    assert "state" in second and second["questions"]["duplicate"]["type"] == "noul"
    assert [a["outcome"] for a in decision.attempts] == ["http_error"]


def test_openai_route_in_the_catalog():
    routes = resolve_chain("openai")
    assert routes[0].wire == "openai_decisions" and routes[0].model == "gpt-6-luna"
    assert routes[0].key_env == "OPENAI_API_KEY" and routes[0].price_per_token == 0.10 / 1_000_000
    assert resolve_chain("opencode_go")[0].wire == "systemone"


def ok_json(value):
    from verdict.transport import Response
    return Response(status=200, headers={}, body=json.dumps(value).encode(), elapsed_ms=5)
