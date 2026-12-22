import pytest

from verdict.errors import ReadingError, SpecError
from verdict.schema import Brief, Question, Reading


def test_question_builders_serialize_to_wire():
    truth = Question.truth("Is it urgent?", yes="Urgent", no="Not urgent")
    assert truth.wire() == {"type": "noul", "instructions": "Is it urgent?",
                            "criteria": {"true": "Urgent", "false": "Not urgent"}}
    pick = Question.pick("Which team?", {"infra": "Servers", "billing": "Payments"})
    assert pick.wire()["type"] == "choice"
    assert pick.wire()["criteria"] == {"infra": "Servers", "billing": "Payments"}
    rank = Question.rank("How bad?", ["None", "Some", "Severe"])
    assert rank.wire() == {"type": "score", "instructions": "How bad?",
                           "criteria": ["None", "Some", "Severe"]}


def test_truth_without_meanings_has_no_criteria():
    assert Question.truth("Is it?").wire() == {"type": "noul", "instructions": "Is it?"}


def test_pick_needs_two_unique_options():
    with pytest.raises(SpecError):
        Question.pick("Which?", {"only": "one"})
    with pytest.raises(SpecError):
        Question.pick("Which?", {"a": "x", "a ": "y"})


def test_rank_needs_two_levels():
    with pytest.raises(SpecError):
        Question.rank("How bad?", ["Only"])


def test_from_wire_accepts_tool_style_dicts():
    q = Question.from_wire("urgent", {"type": "noul", "instructions": "Is it urgent?"})
    assert q.kind == "noul" and q.prompt == "Is it urgent?"
    q = Question.from_wire("team", {"type": "choice", "instructions": "Which?",
                                    "criteria": {"a": "A", "b": "B"}})
    assert [key for key, _ in q.options] == ["a", "b"]
    q = Question.from_wire("sev", {"type": "score", "instructions": "How bad?",
                                   "criteria": ["none", "some", "severe"]})
    assert q.options == ("none", "some", "severe")


@pytest.mark.parametrize("raw", [
    {"type": "boolean", "instructions": "?"},
    {"type": "noul", "instructions": ""},
    {"type": "noul", "instructions": "?", "criteria": {"yes": "nope"}},
    {"type": "choice", "instructions": "?"},
    {"type": "choice", "instructions": "?", "criteria": {"only": "one"}},
    {"type": "score", "instructions": "?", "criteria": ["one"]},
])
def test_from_wire_rejects_bad_specs(raw):
    with pytest.raises(SpecError):
        Question.from_wire("q", raw)


def test_brief_validates_ids_and_json_state():
    with pytest.raises(SpecError):
        Brief.build("state", {})
    with pytest.raises(SpecError):
        Brief.build("state", {"": {"type": "noul", "instructions": "?"}})
    with pytest.raises(SpecError):
        Brief.build(object(), {"q": {"type": "noul", "instructions": "?"}})


def test_brief_fingerprint_is_stable_and_sensitive():
    a = Brief.build({"text": "hello"}, {"q": Question.truth("Is it?")})
    b = Brief.build({"text": "hello"}, {"q": Question.truth("Is it?")})
    c = Brief.build({"text": "other"}, {"q": Question.truth("Is it?")})
    assert a.fingerprint() == b.fingerprint()
    assert a.fingerprint() != c.fingerprint()


def _brief():
    return Brief.build({"text": "the deploy failed"}, {
        "urgent": Question.truth("Is it urgent?"),
        "team": Question.pick("Which team?", {"infra": "Servers", "billing": "Payments"}),
        "sev": Question.rank("How bad?", ["none", "some", "severe"]),
    })


def test_reading_normalizes_types():
    brief = _brief()
    reading = Reading.from_wire(brief, {
        "urgent": {"noul": 0.9},
        "team": {"choice": "infra", "probabilities": {"infra": 0.8, "billing": 0.2}},
        "sev": {"score": 2},
    })
    assert reading.p("urgent") == 0.9
    assert reading.pick("team") == "infra"
    assert reading.rank("sev") == 2.0
    assert reading.confidence("team") == pytest.approx(0.8)
    assert reading.confidence("urgent") is None


def test_reading_accepts_explicit_confidence():
    brief = Brief.build("x", {"q": Question.truth("?")})
    reading = Reading.from_wire(brief, {"q": {"noul": 0.4, "confidence": 0.7}})
    assert reading.confidence("q") == pytest.approx(0.7)


@pytest.mark.parametrize("answers", [
    {"urgent": {"noul": 1.5}, "team": {"choice": "infra"}, "sev": {"score": 0}},
    {"urgent": {"noul": 0.5}, "team": {"choice": "sales"}, "sev": {"score": 0}},
    {"urgent": {"noul": 0.5}, "team": {"choice": "infra"}, "sev": {"score": 3}},
    {"urgent": {"noul": 0.5}, "team": {"choice": "infra"}},
    {"urgent": {"noul": 0.5}, "team": {"choice": "infra", "probabilities": {"infra": 0.5, "billing": 0.1}},
     "sev": {"score": 0}},
    {"urgent": {"noul": 0.5}, "team": {"choice": "infra", "probabilities": {"infra": 0.9}},
     "sev": {"score": 0}},
])
def test_reading_rejects_bad_values(answers):
    with pytest.raises(ReadingError):
        Reading.from_wire(_brief(), answers)


def test_reading_rejects_non_object_answers():
    with pytest.raises(ReadingError):
        Reading.from_wire(_brief(), [])


def test_reading_repairs_unambiguous_types_and_records_them():
    brief = Brief.build("x", {"q": Question.truth("?"), "sev": Question.rank("?", ["a", "b", "c"])})
    reading = Reading.from_wire(brief, {"q": {"noul": "0.25"}, "sev": {"score": 1.0}})
    assert reading.p("q") == 0.25 and reading.repairs == ("q: '0.25' -> 0.25",)
    for raw in (True, False, "true", "yes", "false", "no"):
        with pytest.raises(ReadingError):
            Reading.from_wire(brief, {"q": {"noul": raw}, "sev": {"score": 2}})
    clean = Reading.from_wire(brief, {"q": {"noul": 0.5}, "sev": {"score": 2}})
    assert clean.repairs == ()


def test_reading_does_not_repair_out_of_range_numbers():
    brief = Brief.build("x", {"q": Question.truth("?")})
    with pytest.raises(ReadingError):
        Reading.from_wire(brief, {"q": {"noul": 1.5}})
