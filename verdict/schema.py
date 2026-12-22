"""Briefs and readings: the typed shape of a decision request and its answer.

A *brief* is a state plus a set of typed questions. The wire format is the decision-model
contract (`noul`, `choice`, `score`). A *reading* is the validated answer: probabilities
as floats, picks as option keys, ranks as floats, plus any distributions the model sent.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from .errors import ReadingError, SpecError

KINDS = ("noul", "choice", "score")
_PROB_SUM_TOLERANCE = 0.05


def _pairs(options: Mapping[str, str] | Sequence[str]) -> tuple[tuple[str, str], ...]:
    if isinstance(options, Mapping):
        pairs = tuple((str(k), str(v)) for k, v in options.items())
    elif isinstance(options, (list, tuple)):
        pairs = tuple((str(v), "") for v in options)
    else:
        raise SpecError("options must be a mapping or a list")
    if len(pairs) < 2:
        raise SpecError("a question needs at least two options")
    if len({k for k, _ in pairs}) != len(pairs):
        raise SpecError("option keys must be unique")
    if any(not k.strip() for k, _ in pairs):
        raise SpecError("option keys must be non-empty")
    if any(k != k.strip() for k, _ in pairs):
        raise SpecError("option keys must not have surrounding whitespace")
    return pairs


@dataclass(frozen=True)
class Question:
    """One typed question. Build with the classmethods, never by hand."""

    kind: str
    prompt: str
    options: tuple = ()

    # -- builders ---------------------------------------------------------
    @classmethod
    def truth(cls, prompt: str, *, yes: str = "", no: str = "") -> "Question":
        opts = (("true", yes), ("false", no)) if (yes or no) else ()
        return cls("noul", prompt, opts)

    @classmethod
    def pick(cls, prompt: str, options: Mapping[str, str] | Sequence[str]) -> "Question":
        return cls("choice", prompt, _pairs(options))

    @classmethod
    def rank(cls, prompt: str, levels: Sequence[str]) -> "Question":
        labels = tuple(str(level) for level in levels)
        if len(labels) < 2:
            raise SpecError("a score question needs at least two levels")
        return cls("score", prompt, labels)

    # -- wire -------------------------------------------------------------
    def wire(self) -> dict:
        out: dict[str, Any] = {"type": self.kind, "instructions": self.prompt}
        if self.kind == "noul":
            if self.options:
                out["criteria"] = {k: v for k, v in self.options}
        elif self.kind == "choice":
            out["criteria"] = {k: v for k, v in self.options}
        elif self.kind == "score":
            out["criteria"] = list(self.options)
        return out

    @classmethod
    def from_wire(cls, qid: str, raw: Any) -> "Question":
        if not isinstance(raw, Mapping):
            raise SpecError(f"question {qid!r}: must be an object")
        kind = raw.get("type")
        if kind not in KINDS:
            raise SpecError(f"question {qid!r}: type must be one of {KINDS}")
        prompt = raw.get("instructions")
        if not isinstance(prompt, str) or not prompt.strip():
            raise SpecError(f"question {qid!r}: instructions required")
        criteria = raw.get("criteria")
        if kind == "noul":
            if criteria is None:
                return cls("noul", prompt)
            if not isinstance(criteria, Mapping):
                raise SpecError(f"question {qid!r}: noul criteria must be an object")
            pairs = []
            for key, value in criteria.items():
                name = "true" if key is True else "false" if key is False else str(key)
                pairs.append((name, str(value)))
            if not {name for name, _ in pairs} <= {"true", "false"}:
                raise SpecError(f"question {qid!r}: noul criteria keys must be 'true' and/or 'false'")
            return cls("noul", prompt, tuple(pairs))
        if kind == "choice":
            if not isinstance(criteria, Mapping) or len(criteria) < 2:
                raise SpecError(f"question {qid!r}: choice needs at least two options in criteria")
            return cls("choice", prompt, _pairs(criteria))
        levels = list(criteria) if isinstance(criteria, Mapping) else criteria
        if not isinstance(levels, (list, tuple)) or len(levels) < 2:
            raise SpecError(f"question {qid!r}: score needs at least two levels in criteria")
        return cls("score", prompt, tuple(str(level) for level in levels))


@dataclass(frozen=True)
class Brief:
    """A validated state + question set."""

    state: Any
    items: tuple = ()

    @classmethod
    def build(cls, state: Any, questions: Mapping[str, Any]) -> "Brief":
        if not isinstance(questions, Mapping) or not questions:
            raise SpecError("questions must be a non-empty object")
        try:
            json.dumps(state, ensure_ascii=False)
        except (TypeError, ValueError):
            raise SpecError("state must be JSON-serializable") from None
        items = []
        for qid, raw in questions.items():
            if not isinstance(qid, str) or not qid.strip():
                raise SpecError("question ids must be non-empty strings")
            q = raw if isinstance(raw, Question) else Question.from_wire(qid, raw)
            items.append((qid, q))
        return cls(state=state, items=tuple(items))

    @property
    def questions(self) -> dict:
        return {qid: q for qid, q in self.items}

    def wire(self) -> dict:
        return {"state": self.state, "questions": {qid: q.wire() for qid, q in self.items}}

    def fingerprint(self) -> str:
        blob = json.dumps(self.wire(), sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    # NaN and infinity are not probabilities or scores; a comparison with NaN is always
    # False, which would slip past every range check below.
    return number if math.isfinite(number) else None


@dataclass(frozen=True)
class Reading:
    """Validated answers for a brief."""

    values: Mapping[str, Any]
    raw: Mapping[str, Any]
    spreads: Mapping[str, Mapping[str, float]]
    confidences: Mapping[str, float]
    repairs: tuple = ()

    @classmethod
    def from_wire(cls, brief: Brief, answers: Any) -> "Reading":
        if not isinstance(answers, Mapping):
            raise ReadingError("response has no answers object")
        values: dict[str, Any] = {}
        spreads: dict[str, dict[str, float]] = {}
        confidences: dict[str, float] = {}
        repairs: list[str] = []

        def note(qid: str, what: str) -> None:
            repairs.append(f"{qid}: {what}")

        def probability(qid: str, raw: Any) -> float | None:
            # A model that answers true/false (or "0.8" as a string) still means a probability;
            # coerce that and record the repair. An out-of-range number stays an error: it is a
            # broken answer, not a confident one, and must fail over or escalate.
            if isinstance(raw, bool):
                note(qid, f"bool {raw} -> {float(raw)}")
                return float(raw)
            if isinstance(raw, str):
                text = raw.strip().lower()
                if text in ("true", "yes"):
                    note(qid, f"{raw!r} -> 1.0")
                    return 1.0
                if text in ("false", "no"):
                    note(qid, f"{raw!r} -> 0.0")
                    return 0.0
                try:
                    value = float(text)
                except ValueError:
                    return None
                if not math.isfinite(value):
                    return None
                note(qid, f"{raw!r} -> {value}")
                return value
            return _number(raw)

        for qid, q in brief.items:
            entry = answers.get(qid)
            if not isinstance(entry, Mapping):
                raise ReadingError(f"{qid}: no answer")
            if q.kind == "noul":
                value = probability(qid, entry.get("noul"))
                if value is None or not 0.0 <= value <= 1.0:
                    raise ReadingError(f"{qid}: noul {entry.get('noul')!r} is not a probability")
                values[qid] = value
            elif q.kind == "choice":
                keys = [k for k, _ in q.options]
                chosen = entry.get("choice")
                if not isinstance(chosen, str) or chosen not in keys:
                    raise ReadingError(f"{qid}: choice {chosen!r} is not one of {keys}")
                values[qid] = chosen
                probs = entry.get("probabilities")
                if probs is not None:
                    if not isinstance(probs, Mapping) or set(probs) != set(keys):
                        raise ReadingError(f"{qid}: probabilities do not match the options")
                    spread = {}
                    for key in keys:
                        p = _number(probs.get(key))
                        if p is None or p < 0.0:
                            raise ReadingError(f"{qid}: probability {probs.get(key)!r} is invalid")
                        spread[key] = p
                    if abs(sum(spread.values()) - 1.0) > _PROB_SUM_TOLERANCE:
                        raise ReadingError(f"{qid}: probabilities sum to {sum(spread.values()):.3f}")
                    spreads[qid] = spread
                    confidences[qid] = spread[chosen]
            else:  # score
                value = _number(entry.get("score"))
                top = float(len(q.options) - 1)
                if value is None or not 0.0 <= value <= top:
                    raise ReadingError(f"{qid}: score {entry.get('score')!r} is outside 0..{top:g}")
                values[qid] = value
            if qid not in confidences:
                raw_conf = entry.get("confidence")
                conf = _number(raw_conf) if raw_conf is not None else None
                if conf is not None:
                    confidences[qid] = min(1.0, max(0.0, conf))
                elif raw_conf is not None:
                    raise ReadingError(f"{qid}: confidence {raw_conf!r} is not a number")
        return cls(values=values, raw=dict(answers), spreads=spreads, confidences=confidences,
                   repairs=tuple(repairs))

    def p(self, qid: str) -> float:
        return float(self.values[qid])

    def pick(self, qid: str) -> str:
        return str(self.values[qid])

    def rank(self, qid: str) -> float:
        return float(self.values[qid])

    def confidence(self, qid: str) -> float | None:
        return self.confidences.get(qid)
