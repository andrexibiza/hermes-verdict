"""Declarative policies: conditions over a reading, ordered rules, and a trace.

A policy is data. Each rule has a name, a condition tree, the verdict it returns and an
explanation. `Policy.run` evaluates rules in order, records every test it performed in a
trace, and applies any guards (overrides) after a rule matches.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math
import re
from typing import Any, Mapping

from .errors import SpecError


def _require_key(key: Any, where: str) -> None:
    if not isinstance(key, str) or not key.strip():
        raise SpecError(f"{where}: expected a non-empty condition key, got {key!r}")


def _show(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return f"{float(value):.2f}"
    return repr(value)


def _plain(value: Any) -> str:
    """A reading value for prose: option keys bare, numbers with two decimals."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return f"{float(value):.2f}"
    return str(value)


def _margin(reading, qid: str) -> float | None:
    """For a choice with a spread: the picked option's probability minus the runner-up's."""
    spread = reading.spreads.get(qid)
    chosen = reading.values.get(qid)
    if not spread or chosen not in spread:
        return None
    others = [float(prob) for key, prob in spread.items() if key != chosen]
    if not others:
        return None
    return float(spread[chosen]) - max(others)


def _derived(reading, key: str) -> tuple[bool, Any]:
    """Uncertainty keys: `confidence:<qid>` and `margin:<qid>`, read from the reading.

    A missing value is reported as not found so a threshold never treats absent uncertainty as
    certainty: the condition fails and the trace says the key is not a number.
    """
    prefix, _, qid = key.partition(":")
    if not qid or qid not in reading.values:
        return False, None
    if prefix == "confidence":
        value = reading.confidence(qid)
    elif prefix == "margin":
        value = _margin(reading, qid)
    else:
        return False, None
    if value is None:
        return False, None
    return True, value


def _lookup(reading, context: Mapping[str, Any], key: str) -> tuple[bool, Any]:
    if key in context:
        return True, context[key]
    if key in reading.values:
        return True, reading.values[key]
    return _derived(reading, key)


def _resolve_verdict(verdict: str, reading) -> str:
    """`=<qid>` returns that answer's value, so a routing recipe can name its target dynamically."""
    if not verdict.startswith("=") or len(verdict) == 1:
        return verdict
    key = verdict[1:]
    if key not in reading.values:
        raise SpecError(f"verdict {verdict!r} refers to a question that was not answered")
    return str(reading.values[key])


def _numeric(reading, context: Mapping[str, Any], key: str) -> tuple[bool, Any]:
    """Look up a key and require a finite number; anything else reads as 'not a number'."""
    found, actual = _lookup(reading, context, key)
    if not found or isinstance(actual, (str, bool)):
        return False, None
    try:
        number = float(actual)
    except (TypeError, ValueError):
        return False, None
    if not math.isfinite(number):
        return False, None
    return True, number


class Cond:
    """Base class for conditions. `check` returns a three-valued result:

    ``(True, detail)`` matched, ``(False, detail)`` tested and did not match, or
    ``(None, detail)`` could not be evaluated (missing or non-numeric key). Composed
    conditions use Kleene logic so an unknown never becomes a pass through `Not`,
    `AllOf` or `AnyOf`.
    """

    def check(self, reading, context: Mapping[str, Any]) -> tuple[bool | None, str]:  # pragma: no cover
        raise NotImplementedError


@dataclass(frozen=True)
class AtLeast(Cond):
    key: str
    value: float

    def __post_init__(self):
        _require_key(self.key, "at_least")
        _number(self.value, f"at_least threshold for {self.key!r}")

    def check(self, reading, context):
        found, actual = _numeric(reading, context, self.key)
        if not found:
            return None, f"{self.key} is not a number"
        ok = actual >= float(self.value)
        return ok, f"{self.key} {_show(actual)} {'>=' if ok else '<'} {self.value:g}"


@dataclass(frozen=True)
class AtMost(Cond):
    key: str
    value: float

    def __post_init__(self):
        _require_key(self.key, "at_most")
        _number(self.value, f"at_most threshold for {self.key!r}")

    def check(self, reading, context):
        found, actual = _numeric(reading, context, self.key)
        if not found:
            return None, f"{self.key} is not a number"
        ok = actual <= float(self.value)
        return ok, f"{self.key} {_show(actual)} {'<=' if ok else '>'} {self.value:g}"


@dataclass(frozen=True)
class Between(Cond):
    """Inclusive band [low, high]: the shape of an abstain rule ("not settled" means 0.3 to 0.7)."""

    key: str
    low: float
    high: float

    def __post_init__(self):
        _require_key(self.key, "between")
        low = _number(self.low, "between: low")
        high = _number(self.high, "between: high")
        if low > high:
            raise SpecError("between: low must not exceed high")

    def check(self, reading, context):
        found, actual = _numeric(reading, context, self.key)
        if not found:
            return None, f"{self.key} is not a number"
        ok = float(self.low) <= actual <= float(self.high)
        return ok, f"{self.key} {_show(actual)} {'in' if ok else 'outside'} [{self.low:g}, {self.high:g}]"


@dataclass(frozen=True)
class Equals(Cond):
    key: str
    value: Any

    def __post_init__(self):
        _require_key(self.key, "equals")

    def check(self, reading, context):
        found, actual = _lookup(reading, context, self.key)
        if not found:
            return None, f"{self.key} is missing"
        if isinstance(actual, str) and isinstance(self.value, str):
            ok = actual.strip().casefold() == self.value.strip().casefold()
        else:
            ok = actual == self.value
        return ok, f"{self.key} is {_show(actual)}" + ("" if ok else f", not {_show(self.value)}")


@dataclass(frozen=True)
class IsSet(Cond):
    key: str

    def __post_init__(self):
        _require_key(self.key, "is_set")

    def check(self, reading, context):
        found, actual = _lookup(reading, context, self.key)
        if not found:
            return None, f"{self.key} is not set"
        ok = bool(actual)
        return ok, f"{self.key} is {'set' if ok else 'not set'}"


@dataclass(frozen=True)
class AllOf(Cond):
    parts: tuple = ()

    def __post_init__(self):
        if not isinstance(self.parts, (tuple, list)) or not self.parts:
            raise SpecError("all: expected at least one condition")
        if not all(isinstance(part, Cond) for part in self.parts):
            raise SpecError("all: parts must be conditions")

    def check(self, reading, context):
        details = []
        unknown = False
        ok = True
        for part in self.parts:
            passed, detail = part.check(reading, context)
            details.append(detail)
            if passed is False:
                ok = False
            elif passed is None:
                unknown = True
        joined = "; ".join(details)
        if ok and not unknown:
            return True, joined
        if ok:
            return None, f"not all ({joined})"
        return False, f"not all ({joined})"


@dataclass(frozen=True)
class AnyOf(Cond):
    parts: tuple = ()

    def __post_init__(self):
        if not isinstance(self.parts, (tuple, list)) or not self.parts:
            raise SpecError("any: expected at least one condition")
        if not all(isinstance(part, Cond) for part in self.parts):
            raise SpecError("any: parts must be conditions")

    def check(self, reading, context):
        details = []
        unknown = False
        for part in self.parts:
            passed, detail = part.check(reading, context)
            details.append(detail)
            if passed is True:
                return True, detail
            if passed is None:
                unknown = True
        joined = "; ".join(details)
        if unknown:
            return None, f"unknown among ({joined})"
        return False, f"none of ({joined})"


@dataclass(frozen=True)
class Not(Cond):
    part: Cond

    def __post_init__(self):
        if not isinstance(self.part, Cond):
            raise SpecError("not: expected a condition")

    def check(self, reading, context):
        passed, detail = self.part.check(reading, context)
        if passed is None:
            return None, f"not evaluated ({detail})"
        return (not passed), f"not ({detail})"


def at_least(key: str, value: float) -> AtLeast:
    return AtLeast(key, value)


def at_most(key: str, value: float) -> AtMost:
    return AtMost(key, value)


def between(key: str, low: float, high: float) -> Between:
    return Between(key, low, high)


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

    def explain(self, detail: str, reading=None) -> str:
        if not self.because:
            return detail
        values = {str(qid): _plain(value)
                  for qid, value in getattr(reading, "values", {}).items()} if reading is not None else {}

        def replace(match: re.Match[str]) -> str:
            key = str(match.group(1))
            if key == "detail":
                return str(detail)
            return str(values.get(key, match.group(0)))

        # One pass over the template: placeholders inside a replacement value are never
        # expanded again, so `{qid}` cannot clobber another answer's text.
        return re.sub(r"\{([^{}]+)\}", replace, self.because)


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
            trace.append({"rule": rule.name, "matched": passed is True, "detail": detail})
            if passed is True:
                chosen = rule
                break
        if chosen is None:
            outcome = Outcome(self.default, "default",
                              f"no rule matched; default is {self.default}", tuple(trace))
        else:
            outcome = Outcome(_resolve_verdict(chosen.then, reading), chosen.name,
                              chosen.explain(detail, reading), tuple(trace))
        for guard in self.guards:
            passed, detail = guard.when.check(reading, context)
            trace.append({"rule": guard.name, "matched": passed is True, "detail": detail, "guard": True})
            if passed is True:
                outcome = Outcome(_resolve_verdict(guard.then, reading), guard.name,
                                  guard.explain(detail, reading), tuple(trace))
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
    if isinstance(cond, Between):
        return {"between": [cond.key, cond.low, cond.high]}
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
    number = float(value)
    if not math.isfinite(number):
        raise SpecError(f"{where}: expected a finite number, got {value!r}")
    return number


def condition_from_dict(data: Any) -> Cond:
    if not isinstance(data, Mapping) or len(data) != 1:
        raise SpecError("a condition must be an object with exactly one operator")
    op, arg = next(iter(data.items()))
    if op in ("at_least", "at_most"):
        if not isinstance(arg, (list, tuple)) or len(arg) != 2 or not isinstance(arg[0], str) or not arg[0]:
            raise SpecError(f"{op}: expected [key, number]")
        cls = AtLeast if op == "at_least" else AtMost
        return cls(arg[0], _number(arg[1], op))
    if op == "between":
        if not isinstance(arg, (list, tuple)) or len(arg) != 3 or not isinstance(arg[0], str) or not arg[0]:
            raise SpecError("between: expected [key, low, high]")
        return between(arg[0], _number(arg[1], op), _number(arg[2], op))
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

