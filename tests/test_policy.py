from verdict.policy import (Outcome, Policy, Rule, all_of, any_of, at_least, at_most, equals,
                            is_set, not_)


class R:
    def __init__(self, **values):
        self.values = values


def test_at_least_and_at_most():
    assert at_least("p", 0.7).check(R(p=0.8), {})[0] is True
    assert at_least("p", 0.7).check(R(p=0.6), {})[0] is False
    assert at_most("p", 1.99).check(R(p=1.5), {})[0] is True
    assert at_most("p", 1.99).check(R(p=2.5), {})[0] is False
    assert "0.80 >= 0.7" in at_least("p", 0.7).check(R(p=0.8), {})[1]


def test_missing_key_fails_without_raising():
    passed, detail = at_least("nope", 0.5).check(R(), {})
    assert passed is False and "not a number" in detail


def test_context_overrides_reading():
    assert is_set("truncated").check(R(truncated=0.0), {"truncated": True})[0] is True
    assert is_set("truncated").check(R(truncated=1.0), {})[0] is True
    assert is_set("truncated").check(R(), {})[0] is False


def test_equals_is_case_insensitive_for_strings():
    assert equals("depth", "quick").check(R(depth="QUICK"), {})[0] is True
    assert equals("depth", "quick").check(R(depth="deep"), {})[0] is False
    assert equals("n", 2).check(R(n=2.0), {})[0] is True


def test_boolean_combinations():
    assert all_of(at_least("a", 0.5), at_least("b", 0.5)).check(R(a=0.6, b=0.6), {})[0] is True
    assert all_of(at_least("a", 0.5), at_least("b", 0.5)).check(R(a=0.6, b=0.1), {})[0] is False
    assert any_of(at_least("a", 0.5), at_least("b", 0.5)).check(R(a=0.1, b=0.6), {})[0] is True
    assert any_of(at_least("a", 0.5), at_least("b", 0.5)).check(R(a=0.1, b=0.1), {})[0] is False
    assert not_(at_least("a", 0.5)).check(R(a=0.1), {})[0] is True


def _policy():
    return Policy(
        name="p",
        rules=(
            Rule("first", at_least("x", 0.8), "A", "x high ({detail})"),
            Rule("second", at_least("x", 0.4), "B", "x medium ({detail})"),
        ),
        default="C",
        guards=(Rule("guard", is_set("flag"), "D", "guard fired"),),
    )


def test_first_match_wins_and_trace_stops_there():
    out = _policy().run(R(x=0.9), {})
    assert out.verdict == "A" and out.rule == "first"
    assert "x high (x 0.90 >= 0.8)" == out.because
    assert [step["rule"] for step in out.trace] == ["first"]
    assert out.trace[0]["matched"] is True


def test_trace_records_failed_tests_before_the_match():
    out = _policy().run(R(x=0.5), {})
    assert out.verdict == "B" and out.rule == "second"
    assert [(s["rule"], s["matched"]) for s in out.trace] == [("first", False), ("second", True)]


def test_default_when_no_rule_matches():
    out = _policy().run(R(x=0.1), {})
    assert out.verdict == "C" and out.rule == "default"
    assert "default is C" in out.because


def test_guard_overrides_and_is_marked():
    out = _policy().run(R(x=0.9), {"flag": True})
    assert out.verdict == "D" and out.rule == "guard"
    assert out.trace[-1]["guard"] is True


def test_outcome_as_dict_is_json_friendly():
    out = _policy().run(R(x=0.9), {})
    data = out.as_dict()
    assert data["verdict"] == "A" and data["trace"][0]["rule"] == "first"
    assert isinstance(out, Outcome)
