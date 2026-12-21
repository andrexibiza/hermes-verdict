"""Declarative policies: conditions over a reading, ordered rules, and a trace.

A policy is data. Each rule has a name, a condition tree, the verdict it returns and an
explanation. `Policy.run` evaluates rules in order, records every test it performed in a
trace, and applies any guards (overrides) after a rule matches.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping


def _show(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return f"{float(value):.2f}"
    return repr(value)


def _lookup(reading, context: Mapping[str, Any], key: str) -> tuple[bool, Any]:
    if key in context:
        return True, context[key]
    if key in reading.values:
        return True, reading.values[key]
    return False, None


class Cond:
    """Base class for conditions. `check` returns (passed, human-readable detail)."""

    def check(self, reading, context: Mapping[str, Any]) -> tuple[bool, str]:  # pragma: no cover
        raise NotImplementedError


@dataclass(frozen=True)
class AtLeast(Cond):
    key: str
    value: float

    def check(self, reading, context):
        found, actual = _lookup(reading, context, self.key)
        if not found or isinstance(actual, (str, bool)):
            return False, f"{self.key} is not a number"
        ok = float(actual) >= float(self.value)
        return ok, f"{self.key} {_show(actual)} {'>=' if ok else '<'} {self.value:g}"


@dataclass(frozen=True)
class AtMost(Cond):
    key: str
    value: float

    def check(self, reading, context):
        found, actual = _lookup(reading, context, self.key)
        if not found or isinstance(actual, (str, bool)):
            return False, f"{self.key} is not a number"
        ok = float(actual) <= float(self.value)
        return ok, f"{self.key} {_show(actual)} {'<=' if ok else '>'} {self.value:g}"


@dataclass(frozen=True)
class Equals(Cond):
    key: str
    value: Any

    def check(self, reading, context):
        found, actual = _lookup(reading, context, self.key)
        if not found:
            return False, f"{self.key} is missing"
        if isinstance(actual, str) and isinstance(self.value, str):
            ok = actual.strip().casefold() == self.value.strip().casefold()
        else:
            ok = actual == self.value
        return ok, f"{self.key} is {_show(actual)}" + ("" if ok else f", not {_show(self.value)}")


@dataclass(frozen=True)
class IsSet(Cond):
    key: str

    def check(self, reading, context):
        found, actual = _lookup(reading, context, self.key)
        ok = found and bool(actual)
        return ok, f"{self.key} is {'set' if ok else 'not set'}"


@dataclass(frozen=True)
class AllOf(Cond):
    parts: tuple = ()

    def check(self, reading, context):
        details = []
        ok = True
        for part in self.parts:
            passed, detail = part.check(reading, context)
            details.append(detail)
            ok = ok and passed
        joined = "; ".join(details)
        return ok, joined if ok else f"not all ({joined})"


@dataclass(frozen=True)
class AnyOf(Cond):
    parts: tuple = ()

    def check(self, reading, context):
        details = []
        for part in self.parts:
            passed, detail = part.check(reading, context)
            details.append(detail)
            if passed:
                return True, detail
        return False, f"none of ({'; '.join(details)})"


@dataclass(frozen=True)
class Not(Cond):
    part: Cond

    def check(self, reading, context):
        passed, detail = self.part.check(reading, context)
        return (not passed), f"not ({detail})"


def at_least(key: str, value: float) -> AtLeast:
    return AtLeast(key, float(value))


def at_most(key: str, value: float) -> AtMost:
    return AtMost(key, float(value))


def equals(key: str, value: Any) -> Equals:
    return Equals(key, value)


def is_set(key: str) -> IsSet:
    return IsSet(key)


def all_of(*parts: Cond) -> AllOf:
    return AllOf(tuple(parts))


def any_of(*parts: Cond) -> AnyOf:
    return AnyOf(tuple(parts))


def not_(part: Cond) -> Not:
    return Not(part)


@dataclass(frozen=True)
class Rule:
    name: str
    when: Cond
    then: str
    because: str = ""

    def explain(self, detail: str) -> str:
        return self.because.replace("{detail}", detail) if self.because else detail


@dataclass(frozen=True)
class Outcome:
    verdict: str
    rule: str
    because: str
    trace: tuple = ()

    def as_dict(self) -> dict:
        return {"verdict": self.verdict, "rule": self.rule, "because": self.because,
                "trace": [dict(step) for step in self.trace]}


@dataclass(frozen=True)
class Policy:
    name: str
    rules: tuple
    default: str
    guards: tuple = field(default_factory=tuple)

    def run(self, reading, context: Mapping[str, Any] | None = None) -> Outcome:
        context = dict(context or {})
        trace: list[dict] = []
        chosen: Rule | None = None
        detail = ""
        for rule in self.rules:
            passed, detail = rule.when.check(reading, context)
            trace.append({"rule": rule.name, "matched": bool(passed), "detail": detail})
            if passed:
                chosen = rule
                break
        if chosen is None:
            outcome = Outcome(self.default, "default",
                              f"no rule matched; default is {self.default}", tuple(trace))
        else:
            outcome = Outcome(chosen.then, chosen.name, chosen.explain(detail), tuple(trace))
        for guard in self.guards:
            passed, detail = guard.when.check(reading, context)
            trace.append({"rule": guard.name, "matched": bool(passed), "detail": detail, "guard": True})
            if passed:
                outcome = Outcome(guard.then, guard.name, guard.explain(detail), tuple(trace))
                break
        return outcome
