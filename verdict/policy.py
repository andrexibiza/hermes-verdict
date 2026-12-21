"""Declarative policies: conditions over a reading, ordered rules, and a trace.

A policy is data. Each rule has a name, a condition tree, the verdict it returns and an
explanation. `Policy.run` evaluates rules in order, records every test it performed in a
trace, and applies any guards (overrides) after a rule matches.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from .errors import SpecError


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

    @classmethod
    def from_dict(cls, name: str, data: Mapping[str, Any]) -> "Policy":
        if not isinstance(data, Mapping):
            raise SpecError(f"recipe {name!r}: policy must be an object")
        default = data.get("default")
        if not isinstance(default, str) or not default.strip():
            raise SpecError(f"recipe {name!r}: policy needs a default verdict")
        return cls(name=str(data.get("name") or name), rules=_rules_from_list(data.get("rules")),
                   default=default.strip(), guards=_rules_from_list(data.get("guards")))


def condition_to_dict(cond: Cond) -> dict:
    if isinstance(cond, AtLeast):
        return {"at_least": [cond.key, cond.value]}
    if isinstance(cond, AtMost):
        return {"at_most": [cond.key, cond.value]}
    if isinstance(cond, Equals):
        return {"equals": [cond.key, cond.value]}
    if isinstance(cond, IsSet):
        return {"is_set": cond.key}
    if isinstance(cond, AllOf):
        return {"all": [condition_to_dict(part) for part in cond.parts]}
    if isinstance(cond, AnyOf):
        return {"any": [condition_to_dict(part) for part in cond.parts]}
    if isinstance(cond, Not):
        return {"not": condition_to_dict(cond.part)}
    raise SpecError(f"cannot serialize condition {cond!r}")


def _number(value: Any, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SpecError(f"{where}: expected a number, got {value!r}")
    return float(value)


def condition_from_dict(data: Any) -> Cond:
    if not isinstance(data, Mapping) or len(data) != 1:
        raise SpecError("a condition must be an object with exactly one operator")
    op, arg = next(iter(data.items()))
    if op in ("at_least", "at_most"):
        if not isinstance(arg, (list, tuple)) or len(arg) != 2 or not isinstance(arg[0], str) or not arg[0]:
            raise SpecError(f"{op}: expected [key, number]")
        cls = AtLeast if op == "at_least" else AtMost
        return cls(arg[0], _number(arg[1], op))
    if op == "equals":
        if not isinstance(arg, (list, tuple)) or len(arg) != 2 or not isinstance(arg[0], str) or not arg[0]:
            raise SpecError("equals: expected [key, value]")
        return Equals(arg[0], arg[1])
    if op == "is_set":
        if not isinstance(arg, str) or not arg:
            raise SpecError("is_set: expected a key")
        return IsSet(arg)
    if op in ("all", "any"):
        if not isinstance(arg, (list, tuple)) or not arg:
            raise SpecError(f"{op}: expected a non-empty list of conditions")
        parts = tuple(condition_from_dict(item) for item in arg)
        return AllOf(parts) if op == "all" else AnyOf(parts)
    if op == "not":
        return Not(condition_from_dict(arg))
    raise SpecError(f"unknown condition operator {op!r}")


def _rule_from_dict(item: Any, index: int, seen: set) -> Rule:
    if not isinstance(item, Mapping):
        raise SpecError(f"rule {index}: must be an object")
    name = str(item.get("name") or "").strip()
    if not name or name in seen:
        raise SpecError(f"rule {index}: needs a unique non-empty name")
    seen.add(name)
    verdict = item.get("verdict", item.get("then"))
    if not isinstance(verdict, str) or not verdict.strip():
        raise SpecError(f"rule {name!r}: needs a verdict")
    return Rule(name, condition_from_dict(item.get("when")), verdict.strip(), str(item.get("because") or ""))


def _rules_from_list(items: Any) -> tuple:
    if items is None:
        return ()
    if not isinstance(items, (list, tuple)):
        raise SpecError("rules must be a list")
    seen: set = set()
    return tuple(_rule_from_dict(item, index, seen) for index, item in enumerate(items))


def policy_to_dict(policy: Policy) -> dict:
    return {"name": policy.name,
            "rules": [{"name": r.name, "when": condition_to_dict(r.when), "verdict": r.then,
                       "because": r.because} for r in policy.rules],
            "default": policy.default,
            "guards": [{"name": g.name, "when": condition_to_dict(g.when), "verdict": g.then,
                        "because": g.because} for g in policy.guards]}

