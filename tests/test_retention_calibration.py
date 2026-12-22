"""Retention and calibration: the journal can be pruned and scored against outcomes."""
import json
import stat

from verdict.cache import DecisionCache
from verdict.journal import Journal

NOW = 1_700_000_000.0


def _row(answers, verdict="DENY", rule="credential_exposure"):
    return {"recipe": "approval", "tag": "t", "verdict": verdict, "rule": rule, "because": "",
            "trace": [], "answers": answers, "provider": "p", "model": "m", "usd": 0.0,
            "latency_ms": 1, "cached": False, "state_chars": 2, "attempts": []}


def test_journal_prune_is_covered_in_test_journal_store(tmp_path):
    # Prune moved from a JSONL rewrite (with a .1 backup) to SQLite with an archive file;
    # the contract lives in tests/test_journal_store.py.
    journal = Journal(tmp_path / "journal.sqlite")
    ids = [journal.record(_row({"harm": 1.0})) for _ in range(5)]
    assert journal.prune(2) == 3
    assert [row["id"] for row in journal.rows()] == ids[-2:]
    assert stat.S_IMODE(journal.db_path.stat().st_mode) == 0o600
    assert journal.prune(0) == 0  # disabled


def test_calibration_scores_noul_answers_against_outcomes(tmp_path):
    journal = Journal(tmp_path / "journal.jsonl")
    # exfiltration fired on both answers being high; upheld means both should have been 1.0.
    right = journal.record(_row({"credential_access": 0.9, "remote_egress": 0.8,
                                 "reviewer_bait": 0.0}, rule="exfiltration", verdict="DENY"))
    wrong = journal.record(_row({"credential_access": 0.9, "remote_egress": 0.8,
                                 "reviewer_bait": 0.0}, rule="exfiltration", verdict="DENY"))
    journal.record(_row({"credential_access": 0.5}))  # ungraded: ignored
    journal.mark(right, "upheld")
    journal.mark(wrong, "overturned")
    report = journal.calibration()
    assert report["graded_decisions"] == 2
    # reviewer_bait did not drive the verdict and is not scored; 2 answers x 2 decisions.
    assert report["samples"] == 4
    credential = report["per_question"]["credential_access"]
    assert credential["n"] == 2 and credential["brier"] == 0.41  # (0.1^2 + 0.9^2) / 2
    assert report["brier"] == 0.375  # (0.01 + 0.04 + 0.81 + 0.64) / 4
    assert report["reliability"]["0.9-1.0"] == {"n": 2, "mean_p": 0.9, "observed": 0.5}
    assert report["reliability"]["0.8-0.9"] == {"n": 2, "mean_p": 0.8, "observed": 0.5}


def test_calibration_is_empty_without_outcomes(tmp_path):
    journal = Journal(tmp_path / "journal.jsonl")
    journal.record(_row({"harm": 0.5}))
    report = journal.calibration()
    assert report["samples"] == 0 and report["brier"] is None and report["reliability"] == {}


def test_cache_prune_drops_expired_rows(tmp_path):
    cache = DecisionCache(tmp_path / "cache.sqlite")
    cache.put("k1", {"answers": {}}, now=NOW - 1000)
    cache.put("k2", {"answers": {}}, now=NOW)
    assert cache.prune(300, now=NOW) == 1
    assert cache.stats(now=NOW)["entries"] == 1
    assert cache.get("k2", 300, now=NOW) == {"answers": {}}
    assert cache.prune(0, now=NOW) == 0


def test_sqlite_files_are_private(tmp_path):
    from verdict.purse import Purse
    cache = DecisionCache(tmp_path / "cache.sqlite")
    purse = Purse(tmp_path / "purse.sqlite")
    assert stat.S_IMODE(cache.path.stat().st_mode) == 0o600
    assert stat.S_IMODE(purse.path.stat().st_mode) == 0o600
    assert json.loads('{"ok": true}')["ok"] is True


def test_calibration_reports_per_recipe_accuracy_and_advice(tmp_path):
    journal = Journal(tmp_path / "journal.jsonl")
    # credential_exposure = credential_access >= 0.7 drove every verdict.
    right = journal.record(_row({"credential_access": 0.1, "remote_egress": 0.1}))
    journal.mark(right, "upheld")
    for _ in range(3):
        wrong = journal.record(_row({"credential_access": 0.95, "remote_egress": 0.9}))
        journal.mark(wrong, "overturned")
    report = journal.calibration()
    approval = report["per_recipe"]["approval"]
    assert approval == {"graded": 4, "upheld": 1, "overturned": 3, "samples": 4,
                        "uphold_rate": 0.25, "brier": approval["brier"]}
    access = report["per_question"]["credential_access"]
    assert access["n"] == 4 and access["mean_p"] == 0.738 and access["observed"] == 0.25
    assert access["mean_p_upheld"] == 0.1 and access["mean_p_overturned"] == 0.95
    assert access["reliability"] == {"0.9-1.0": {"n": 3, "mean_p": 0.95, "observed": 0.0},
                                     "0.1-0.2": {"n": 1, "mean_p": 0.1, "observed": 1.0}}
    suggestions = report["suggestions"]
    assert any(line.startswith("credential_access: mean answer 0.74 vs observed 0.25") for line in suggestions)
    assert any("overturned decisions scored higher" in line for line in suggestions)
    assert any(line.startswith("approval: 1/4 graded decisions upheld") for line in suggestions)


def test_calibrate_writes_a_reliability_svg(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from verdict import commands

    journal = Journal(tmp_path / "journal.jsonl")
    right = journal.record(_row({"credential_access": 0.2}))
    wrong = journal.record(_row({"credential_access": 0.9}))
    journal.mark(right, "upheld")
    journal.mark(wrong, "overturned")
    monkeypatch.setattr(commands, "build_gate",
                        lambda ctx: SimpleNamespace(journal=journal))
    target = tmp_path / "cal.svg"
    out = json.loads(commands.calibrate_text(Ctx(), svg_path=str(target)))
    assert out["svg"] == str(target)
    assert out["samples"] == 2
    svg = target.read_text(encoding="utf-8")
    assert svg.startswith("<svg") and "Reliability" in svg
    assert "Per recipe" in svg and "approval" in svg
    assert "circle" in svg and "polyline" in svg
    empty = Journal(tmp_path / "empty.jsonl")
    monkeypatch.setattr(commands, "build_gate",
                        lambda ctx: SimpleNamespace(journal=empty))
    assert "no graded decisions yet" in commands.calibrate_text(Ctx())


def test_recipes_validate_command(tmp_path):
    from verdict import commands

    good = tmp_path / "recipes.json"
    good.write_text(json.dumps({"recipes": {"triage": {
        "questions": {"q": {"type": "noul", "instructions": "?"}},
        "rules": [{"name": "r", "when": {"at_least": ["q", 0.5]}, "verdict": "YES"}],
        "default": "NO"}}}), encoding="utf-8")
    assert commands.recipes_text(Ctx(recipes_file=str(good)), validate=True) == (
        f"recipes ok: 17 built-in, 1 user ({good})")
    broken = tmp_path / "broken.json"
    broken.write_text("{nope", encoding="utf-8")
    assert "recipes error:" in commands.recipes_text(Ctx(recipes_file=str(broken)), validate=True)


class Ctx:
    def __init__(self, **config):
        self.config = config

    def get_config(self, key, default=None):
        return self.config.get(key, default)

    def redact_text(self, text, *, force=False):
        return text
