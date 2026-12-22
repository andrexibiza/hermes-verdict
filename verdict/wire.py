"""Wire formats: how a brief is serialized for a provider and its answers read back.

``systemone`` is the decision-model contract the plugin was built around (``noul`` /
``choice`` / ``score`` keyed by question id). ``openai_decisions`` is OpenAI's Decisions API
(``predicate`` / ``choice`` / ``score`` as a list answered in order, named by echo). Both are
translated to and from the same validated ``Reading``, so policies never know which wire
answered them.

Reference: https://developers.openai.com/api/docs/guides/decisions
"""
from __future__ import annotations

import json
from typing import Any, Mapping

from .errors import ReadingError, SpecError

SYSTEMONE = "systemone"
OPENAI_DECISIONS = "openai_decisions"
WIRES = (SYSTEMONE, OPENAI_DECISIONS)


def _describe(question) -> str:
    """Fold option or level descriptions into the instructions (Decisions has no criteria map)."""
    lines = [question.prompt]
    if question.kind == "noul" and question.options:
        for key, text in question.options:
            if text:
                lines.append(f"{key.capitalize()} means: {text}")
    elif question.kind == "choice":
        for key, text in question.options:
            lines.append(f"{key}: {text}" if text else key)
    return "\n".join(lines)


def to_openai(brief, model: str) -> dict:
    """A Decisions request body for *brief*: JSON state as an input_json part, text as input."""
    state = brief.state
    if isinstance(state, str):
        payload: Any = state
    else:
        payload = [{"role": "user", "content": [{"type": "input_json", "data": state}]}]
    questions = []
    for qid, question in brief.items:
        item: dict[str, Any] = {"type": "predicate" if question.kind == "noul" else question.kind,
                                "name": qid, "instructions": _describe(question)}
        if question.kind == "choice":
            item["choices"] = [key for key, _ in question.options]
        elif question.kind == "score":
            item["levels"] = [level for level in question.options]
        questions.append(item)
    return {"model": model, "input": payload, "questions": questions}


def from_openai(brief, answers) -> dict:
    """Normalize a Decisions ``answers`` list into the systemone answer shape, keyed by name.

    A refusal carries no value and is dropped, so the reading treats the question as
    unanswered and the route fails over. Answers are matched by ``name``; unnamed or unknown
    names are ignored. A duplicate name or a type that does not match the asked question is
    rejected rather than silently overwriting or shaping the wrong answer.
    """
    out: dict[str, dict] = {}
    seen: set[str] = set()
    expected = {"noul": "predicate", "choice": "choice", "score": "score"}
    for entry in answers if isinstance(answers, list) else []:
        if not isinstance(entry, Mapping):
            continue
        name = entry.get("name")
        if not isinstance(name, str) or name not in brief.questions:
            continue
        if name in seen:
            raise ReadingError(f"duplicate answer for question {name!r}")
        seen.add(name)
        kind = entry.get("type")
        if kind == "refusal":
            continue
        question = brief.questions[name]
        want = expected.get(question.kind)
        if kind != want:
            raise ReadingError(
                f"answer {name!r}: type {kind!r} does not match question kind {question.kind!r}")
        item: dict[str, Any] = {}
        if kind == "predicate":
            item["noul"] = entry.get("probability")
        elif kind == "choice":
            item["choice"] = entry.get("choice")
            probabilities = entry.get("probabilities")
            if isinstance(probabilities, list):
                spread = {}
                for option in probabilities:
                    if isinstance(option, Mapping) and "value" in option:
                        spread[str(option["value"])] = option.get("probability")
                item["probabilities"] = spread
        elif kind == "score":
            item["score"] = entry.get("score")
        if entry.get("confidence") is not None:
            item["confidence"] = entry.get("confidence")
        out[name] = item
    return out


def encode(brief, model: str, wire: str) -> bytes:
    if wire == OPENAI_DECISIONS:
        body = to_openai(brief, model)
    elif wire == SYSTEMONE:
        body = {"model": model, **brief.wire()}
    else:
        raise SpecError(f"unknown wire format {wire!r}; expected one of {WIRES}")
    return json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")


def decode(brief, wire: str, data: Mapping) -> Any:
    """The answers object a ``Reading`` expects from a provider response, or None."""
    if not isinstance(data, Mapping):
        return None
    if wire == OPENAI_DECISIONS:
        return from_openai(brief, data.get("answers")) or None
    if wire == SYSTEMONE:
        return data.get("answers")
    raise SpecError(f"unknown wire format {wire!r}; expected one of {WIRES}")
