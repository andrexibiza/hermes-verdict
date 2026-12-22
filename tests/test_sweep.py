import json
import os
import time

from verdict import commands
from support import build_gate, ok, settings


def cleanup_answers(valuable=0.2, recreatable=0.9, sensitive=0.0, duplicate=0.0):
    return {"valuable": {"noul": valuable}, "recreatable": {"noul": recreatable},
            "sensitive": {"noul": sensitive}, "duplicate": {"noul": duplicate}}


def make_file(path, content, age_days):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    stamp = time.time() - age_days * 86400
    os.utime(path, (stamp, stamp))
    return path


def test_sweep_files_picks_old_files_and_returns_verdicts(monkeypatch, tmp_path):
    root = tmp_path / "downloads"
    make_file(root / "old.txt", "a" * 100, age_days=100)
    make_file(root / "older-big.txt", "b" * 500, age_days=200)
    make_file(root / "fresh.txt", "c", age_days=1)
    h = build_gate(tmp_path, [ok(cleanup_answers()), ok(cleanup_answers())],
                   settings_obj=settings(recipes_file=""))
    monkeypatch.setattr(commands, "build_gate", lambda ctx: h.gate)
    out = json.loads(commands.sweep_text(Ctx(), f"files {root}", short=True, limit=10,
                                         min_age_days=30))
    assert out["candidates"] == 2
    names = [item["file"]["name"] for item in out["results"]]
    assert names == ["older-big.txt", "old.txt"]
    assert all(item["verdict"] == "TRASH" and item["rule"] == "junk" for item in out["results"])
    assert out["results"][0]["file"]["size_bytes"] == 500
    assert out["results"][0]["file"]["age_days"] >= 199


def test_sweep_respects_limit_age_and_recursion(monkeypatch, tmp_path):
    root = tmp_path / "downloads"
    make_file(root / "a.txt", "a" * 10, age_days=90)
    make_file(root / "b.txt", "b" * 10, age_days=90)
    make_file(root / "sub" / "nested.txt", "c" * 10, age_days=90)
    make_file(root / "new.txt", "d", age_days=0)

    h = build_gate(tmp_path, [ok(cleanup_answers())] * 12, settings_obj=settings(recipes_file=""))
    monkeypatch.setattr(commands, "build_gate", lambda ctx: h.gate)
    limited = json.loads(commands.sweep_text(Ctx(), f"files {root}", short=True, limit=1))
    assert limited["candidates"] == 1
    fresh = json.loads(commands.sweep_text(Ctx(), f"files {root}", short=True, limit=10,
                                           min_age_days=0))
    assert fresh["candidates"] == 3  # a, b, new — nested is not included without --recursive
    nested = json.loads(commands.sweep_text(Ctx(), f"files {root}", short=True, limit=10,
                                            min_age_days=0, recursive=True))
    assert nested["candidates"] == 4
    assert "nested.txt" in [item["file"]["name"] for item in nested["results"]]


def test_sweep_full_output_embeds_the_decision(monkeypatch, tmp_path):
    root = tmp_path / "downloads"
    make_file(root / "old.txt", "a" * 10, age_days=60)
    h = build_gate(tmp_path, [ok(cleanup_answers())], settings_obj=settings(recipes_file=""))
    monkeypatch.setattr(commands, "build_gate", lambda ctx: h.gate)
    out = json.loads(commands.sweep_text(Ctx(), f"files {root}"))
    entry = out["results"][0]
    assert entry["decision"]["decision"]["verdict"] == "TRASH"
    assert entry["decision"]["recipe"] == "file_cleanup"
    state = json.loads(h.transport.calls[0]["payload"])["state"]
    assert state["file"]["name"] == "old.txt"


def test_sweep_empty_and_errors(monkeypatch, tmp_path):
    monkeypatch.setattr(commands, "build_gate", lambda ctx: None)
    assert "usage: hermes verdict sweep files" in commands.sweep_text(Ctx(), "")
    assert "usage: hermes verdict sweep files" in commands.sweep_text(Ctx(), "graph x")
    assert "not a directory" in commands.sweep_text(Ctx(), f"files {tmp_path / 'missing'}")
    empty = tmp_path / "empty"
    empty.mkdir()
    out = json.loads(commands.sweep_text(Ctx(), f"files {empty}"))
    assert out["candidates"] == 0 and out["results"] == []


class Ctx:
    def __init__(self, **config):
        self.config = config

    def get_config(self, key, default=None):
        return self.config.get(key, default)

    def redact_text(self, text, *, force=False):
        return text
