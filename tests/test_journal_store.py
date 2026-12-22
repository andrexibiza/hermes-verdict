"""Retention, migration and lookup by state hash on the SQLite journal."""
import json
import stat

from verdict.journal import Journal

NOW = 1_700_000_000.0


def _row(answers, verdict="DENY"):
    return {"recipe": "approval", "tag": "t", "verdict": verdict, "rule": "r", "because": "",
            "trace": [], "answers": answers, "provider": "p", "model": "m", "usd": 0.0,
            "latency_ms": 1, "cached": False, "state_chars": 2, "attempts": []}


def test_journal_prune_keeps_the_newest_and_archives_the_rest(tmp_path):
    journal = Journal(tmp_path / "journal.sqlite")
    ids = [journal.record({**_row({"harm": 1.0}), "ts_hint": index}) for index in range(5)]
    removed = journal.prune(2)
    assert removed == 3
    assert [row["id"] for row in journal.rows()] == ids[-2:]
    # Pruning never loses history in one step: the removed rows are archived next to the database.
    archived = tmp_path / "journal.pruned.jsonl"
    lines = [line for line in archived.read_text(encoding="utf-8").splitlines() if line]
    assert [json.loads(line)["id"] for line in lines] == ids[:3]
    assert stat.S_IMODE(archived.stat().st_mode) == 0o600
    assert stat.S_IMODE(journal.db_path.stat().st_mode) == 0o600
    assert journal.prune(0) == 0  # disabled
    assert journal.prune(10) == 0  # nothing to remove


def test_journal_prune_drops_outcomes_of_removed_rows(tmp_path):
    journal = Journal(tmp_path / "journal.sqlite")
    first = journal.record(_row({"harm": 0.2}))
    journal.mark(first, "upheld")
    for _ in range(3):
        journal.record(_row({"harm": 0.9}))
    assert journal.prune(3) == 1
    assert journal.outcomes() == {}


def test_journal_imports_a_legacy_jsonl_journal_once(tmp_path):
    legacy = tmp_path / "journal.jsonl"
    rows = [{"id": "d-legacy1", "ts": 1.0, **_row({"harm": 0.3}), "verdict": "APPROVE"},
            {"id": "d-legacy2", "ts": 2.0, **_row({"harm": 0.9})}]
    legacy.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    (tmp_path / "outcomes.jsonl").write_text(
        json.dumps({"id": "d-legacy2", "outcome": "overturned", "ts": 3.0}) + "\n", encoding="utf-8")
    journal = Journal(legacy)
    assert [row["id"] for row in journal.rows()] == ["d-legacy1", "d-legacy2"]
    assert journal.find("d-legacy2")["verdict"] == "DENY"
    assert journal.outcomes() == {"d-legacy2": "overturned"}
    assert not legacy.exists() and (tmp_path / "journal.jsonl.migrated").exists()
    assert (tmp_path / "outcomes.jsonl.migrated").exists()
    # A second open does not import again.
    again = Journal(legacy)
    assert len(again.rows()) == 2


def test_journal_stores_context_and_finds_by_state_hash(tmp_path):
    journal = Journal(tmp_path / "journal.sqlite")
    first = journal.record({**_row({"harm": 0.3}), "context": {"truncated": True},
                            "state_hash": "abc123def456"})
    journal.record({**_row({"harm": 0.9}), "context": {}, "state_hash": "abc123def456"})
    other = journal.record({**_row({"harm": 0.1}), "context": {"truncated": False},
                            "state_hash": "000000000000"})
    assert journal.find(first)["context"] == {"truncated": True}
    assert journal.find_by_state_hash("abc123def456")["id"] != first  # the newest wins
    assert journal.find_by_state_hash("000000000000")["id"] == other
    assert journal.find_by_state_hash("ffffffffffff") is None


def test_mark_records_the_human_choice(tmp_path):
    journal = Journal(tmp_path / "journal.sqlite")
    one = journal.record(_row({"harm": 0.3}))
    assert journal.mark(one, "overturned", choice="once") is True
    assert journal.outcome_rows() == {one: {"outcome": "overturned", "choice": "once"}}
    journal.mark(one, "upheld")
    assert journal.outcome_rows()[one] == {"outcome": "upheld", "choice": None}
    assert journal.outcomes() == {one: "upheld"}
