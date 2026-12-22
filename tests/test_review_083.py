"""Regression contracts for the third review (journal, CLI, recipes) — fixed in 0.8.3."""
from __future__ import annotations

import io
import json
import os
import sys
import time
from pathlib import Path

import pytest

from tests.support import FakeCtx
from verdict import commands, journal as journal_module
from verdict.journal import Journal

LEGACY = [{"id": "d-old1", "ts": 1_700_000_000.0, "recipe": "approval", "verdict": "ALLOW", "rule": "default",
           "answers": {"harm": 0.1}, "provider": "opencode_go", "model": "jev-1.16", "usd": 0.00001}]


# -- J1: the runtime path imports a legacy journal -----------------------------------------------

def test_runtime_path_imports_a_legacy_jsonl_pair_next_to_the_database(tmp_path):
    (tmp_path / "journal.jsonl").write_text("\n".join(json.dumps(r) for r in LEGACY), encoding="utf-8")
    (tmp_path / "outcomes.jsonl").write_text(json.dumps({"id": "d-old1", "outcome": "upheld", "ts": 2.0}), encoding="utf-8")
    journal = Journal(tmp_path / "journal.sqlite")          # what runtime.py builds
    assert [row["id"] for row in journal.rows()] == ["d-old1"]
    assert journal.outcomes() == {"d-old1": "upheld"}
    assert not (tmp_path / "journal.jsonl").exists() and (tmp_path / "journal.jsonl.migrated").exists()
    # Opening again does not import twice.
    assert len(Journal(tmp_path / "journal.sqlite").rows()) == 1


def test_a_fresh_install_without_legacy_files_is_untouched(tmp_path):
    journal = Journal(tmp_path / "journal.sqlite")
    assert journal.rows() == [] and not (tmp_path / "journal.jsonl.migrated").exists()


# -- J2: prune archives the human outcomes it removes --------------------------------------------

def test_prune_archives_outcomes_with_their_decisions(tmp_path):
    journal = Journal(tmp_path / "journal.sqlite")
    older = journal.record({"recipe": "approval", "verdict": "DENY", "rule": "x", "answers": {"harm": 0.9}, "ts": 1.0})
    time.sleep(0.01)
    journal.record({"recipe": "approval", "verdict": "ALLOW", "rule": "default", "answers": {"harm": 0.1}})
    journal.mark(older, "upheld", choice="deny")
    assert journal.prune(1) == 1
    lines = [json.loads(line) for line in (tmp_path / "journal.pruned.jsonl").read_text(encoding="utf-8").splitlines()]
    assert lines[0]["id"] == older
    outcome = next(line for line in lines if line.get("kind") == "outcome")
    assert outcome["id"] == older and outcome["outcome"] == "upheld" and outcome["choice"] == "deny"
    assert journal.outcomes() == {}


# -- J3: a colliding id never replaces an older decision ------------------------------------------

def test_record_regenerates_the_id_on_a_collision(tmp_path, monkeypatch):
    journal = Journal(tmp_path / "journal.sqlite")
    real = journal_module.secrets.token_hex
    calls = {"n": 0, "sizes": set()}

    def once(n):
        calls["n"] += 1
        calls["sizes"].add(n)
        return "abcdef01" if calls["n"] in (1, 2) else real(n)

    monkeypatch.setattr(journal_module.secrets, "token_hex", once)
    first = journal.record({"recipe": "approval", "verdict": "DENY", "rule": "x", "answers": {"harm": 0.9}})
    second = journal.record({"recipe": "approval", "verdict": "ALLOW", "rule": "default", "answers": {"harm": 0.1}})
    assert first != second and len(journal.rows()) == 2 and calls["n"] == 3
    journal.mark(first, "upheld", choice="deny")
    assert journal.outcomes() == {first: "upheld"} and journal.find(first)["verdict"] == "DENY"
    assert calls["sizes"] == {8}  # ids are 64-bit now, not 32


# -- C5: sweep never follows symlinks out of the directory ---------------------------------------

def test_sweep_skips_symlinked_files(tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("secret outside content", encoding="utf-8")
    root = tmp_path / "sweep"
    root.mkdir()
    os.symlink(outside, root / "notes.txt")
    (root / "real.txt").write_text("real", encoding="utf-8")
    old = time.time() - 40 * 86400
    for path in (outside, root / "real.txt"):
        os.utime(path, (old, old))
    names = [p.name for p in commands._sweep_candidates(root, limit=10, min_age_days=30)]
    assert names == ["real.txt"]


# -- C15: graph over a list is bounded and says so -------------------------------------------------

class CountingGate:
    def __init__(self):
        self.calls = 0

    def run(self, *a, **k):
        from verdict.gate import Decision
        from verdict.policy import Outcome
        from verdict.schema import Reading
        self.calls += 1
        return Decision(recipe="kg_ingest", reading=Reading(values={}, raw={}, spreads={}, confidences={}),
                        outcome=Outcome("ADD", "add", ""), route="x", model="x", usd=0.00001, latency_ms=1,
                        cached=False, decision_id="d")


def test_graph_list_is_capped_and_reports_truncation(monkeypatch):
    gate = CountingGate()
    monkeypatch.setattr(commands, "build_gate", lambda ctx: gate)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps([{"candidate": {"text": f"item {i}"}} for i in range(50)])))
    out = json.loads(commands.graph_text(FakeCtx({}), "ingest -", limit=20))
    assert gate.calls == 20 and out["count"] == 20 and out["truncated"] is True and out["total"] == 50


# -- C13: the CLI exits non-zero on an error, zero on a fail-closed decision -----------------------

def _run(action, text=()):
    return commands.make_cli(FakeCtx({}))(type("Args", (), {"action": action, "text": list(text), "limit": None})())


def test_cli_exit_status_distinguishes_errors_from_fail_closed_decisions(monkeypatch):
    code = _run("outcome", ["d-nope", "upheld"])
    assert code == 2  # no such decision: an error
    monkeypatch.setattr(sys, "stdin", io.StringIO("not json"))
    code = _run("gate-cron", ["-"])
    assert code == 0  # fail_closed is a normal decision
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps([1, 2])))
    gate = CountingGate()
    monkeypatch.setattr(commands, "build_gate", lambda ctx: gate)
    assert _run("graph", ["ingest", "-"]) == 0
