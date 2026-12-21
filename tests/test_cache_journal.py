import pytest

from verdict.cache import DecisionCache
from verdict.journal import Journal

NOW = 1_700_000_000.0


def test_cache_put_get_ttl(tmp_path):
    cache = DecisionCache(tmp_path / "cache.sqlite")
    cache.put("k", {"answers": {"q": {"noul": 0.5}}}, now=NOW)
    assert cache.get("k", 60, now=NOW + 10) == {"answers": {"q": {"noul": 0.5}}}
    assert cache.get("k", 60, now=NOW + 61) is None
    assert cache.get("k", 0, now=NOW) is None
    assert cache.get("missing", 60, now=NOW) is None


def test_cache_clear_and_stats(tmp_path):
    cache = DecisionCache(tmp_path / "cache.sqlite")
    cache.put("a", {"x": 1}, now=NOW)
    cache.put("b", {"x": 2}, now=NOW + 5)
    stats = cache.stats(now=NOW + 10)
    assert stats["entries"] == 2
    assert stats["newest_age_s"] == 5
    assert cache.clear() == 2
    assert cache.stats(now=NOW)["entries"] == 0


def test_journal_record_find_tail(tmp_path):
    journal = Journal(tmp_path / "journal.jsonl")
    first = journal.record({"recipe": "approval", "verdict": "APPROVE", "rule": "default",
                            "usd": 0.001, "latency_ms": 10})
    second = journal.record({"recipe": "tool_gate", "verdict": "BLOCK", "rule": "destructive",
                             "usd": 0.0, "latency_ms": 0, "cached": True})
    assert first.startswith("d-") and first != second
    assert journal.find(first)["recipe"] == "approval"
    assert journal.find("d-nope") is None
    assert [row["recipe"] for row in journal.tail(1)] == ["tool_gate"]
    assert len(journal.tail(10)) == 2


def test_journal_outcomes_and_stats(tmp_path):
    journal = Journal(tmp_path / "journal.jsonl")
    one = journal.record({"recipe": "approval", "verdict": "APPROVE", "rule": "default", "usd": 0.002,
                          "latency_ms": 10})
    two = journal.record({"recipe": "approval", "verdict": "DENY", "rule": "catastrophic", "usd": 0.0,
                          "latency_ms": 20, "cached": True})
    assert journal.mark(one, "upheld") is True
    assert journal.mark(two, "overturned") is True
    assert journal.mark("d-nope", "upheld") is False
    with pytest.raises(ValueError):
        journal.mark(one, "maybe")
    assert journal.outcomes() == {one: "upheld", two: "overturned"}
    stats = journal.stats()
    assert stats["decisions"] == 2
    assert stats["cached"] == 1
    assert stats["by_verdict"] == {"APPROVE": 1, "DENY": 1}
    assert stats["by_rule"] == {"default": 1, "catastrophic": 1}
    assert stats["outcomes"] == {"upheld": 1, "overturned": 1}
    assert stats["uphold_rate"] == pytest.approx(0.5)
    assert stats["usd_total"] == pytest.approx(0.002)
    assert stats["latency_p50_ms"] >= 0


def test_journal_outcome_last_write_wins(tmp_path):
    journal = Journal(tmp_path / "journal.jsonl")
    one = journal.record({"recipe": "approval", "verdict": "APPROVE", "rule": "default"})
    journal.mark(one, "overturned")
    journal.mark(one, "upheld")
    assert journal.outcomes()[one] == "upheld"
