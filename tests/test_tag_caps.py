"""Per-tag budget caps and a reserved approval slice: a runaway recipe cannot starve approvals."""
import pytest

from verdict.errors import BudgetError
from verdict.purse import Purse, day_start
from support import build_gate, ok, settings

NOW = 1_700_000_000.0


def test_purse_settle_records_the_tag_and_reserve_enforces_a_tag_cap(tmp_path):
    purse = Purse(tmp_path / "purse.sqlite")
    hold = purse.reserve(0.01, caps={"per_call": -1, "daily": -1, "daily:sweep": 0.05}, tag="sweep", now=NOW)
    purse.settle(hold, provider="p", model="m", recipe="file_cleanup", usd=0.04, tag="sweep", now=NOW)
    # 0.04 settled + 0.02 hold = 0.06 > 0.05 for tag sweep today.
    with pytest.raises(BudgetError, match="daily cap .* for tag sweep"):
        purse.reserve(0.02, caps={"per_call": -1, "daily": -1, "daily:sweep": 0.05}, tag="sweep", now=NOW + 1)
    # Another tag is unaffected by the sweep cap.
    other = purse.reserve(0.02, caps={"per_call": -1, "daily": -1, "daily:sweep": 0.05}, tag="approval", now=NOW + 1)
    purse.release(other)
    # A tag cap is a daily window: yesterday's spend does not count.
    assert purse.reserve(0.02, caps={"per_call": -1, "daily": -1, "daily:sweep": 0.05}, tag="sweep",
                         now=day_start(NOW) + 86400 + 60) > 0
    assert purse.recent(1)[0]["tag"] == "sweep"


def test_purse_upgrades_an_older_schema_without_the_tag_column(tmp_path):
    import sqlite3
    path = tmp_path / "purse.sqlite"
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE entries (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, provider TEXT NOT NULL DEFAULT '',
          model TEXT NOT NULL DEFAULT '', recipe TEXT NOT NULL DEFAULT '', usd REAL NOT NULL DEFAULT 0,
          tokens_in INTEGER NOT NULL DEFAULT 0, tokens_out INTEGER NOT NULL DEFAULT 0,
          latency_ms INTEGER NOT NULL DEFAULT 0, ok INTEGER NOT NULL DEFAULT 1);
        CREATE TABLE holds (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, usd REAL NOT NULL);
        INSERT INTO entries (ts, usd) VALUES (1.0, 0.5);
    """)
    conn.commit()
    conn.close()
    purse = Purse(path)
    assert purse.spend(now=NOW)["total_usd"] == 0.5
    hold = purse.reserve(0.01, caps={"per_call": -1, "daily": 0.6, "daily:x": 0.3}, tag="x", now=NOW)
    purse.settle(hold, provider="p", model="m", recipe="r", usd=0.01, tag="x", now=NOW)


def test_gate_applies_tag_caps_and_the_approval_reserve(tmp_path):
    caps = {"tag_caps": {"sweep": 0.05}, "approval_reserve_usd": 0.2, "daily_cap_usd": 0.5,
            "per_call_cap_usd": -1, "total_cap_usd": -1, "cache_ttl_s": 0}
    h = build_gate(tmp_path, [ok({"harm": {"score": 0.0}, "policy_cover": {"noul": 0.1},
                                    "reviewer_bait": {"noul": 0.0}, "credential_access": {"noul": 0.0},
                                    "remote_egress": {"noul": 0.0}})], settings_obj=settings(**caps))
    # Spend 0.35 today on the sweep tag: above the reserve-adjusted daily cap for other tags
    # (0.5 - 0.2 = 0.3) but below the sweep tag cap? No: 0.35 > 0.05 sweep cap either way.
    hold = h.gate.purse.reserve(0.35, caps={"per_call": -1, "daily": -1}, tag="sweep", now=NOW)
    h.gate.purse.settle(hold, provider="p", model="m", recipe="file_cleanup", usd=0.35, tag="sweep", now=NOW)
    with pytest.raises(BudgetError):
        h.gate.run("file_cleanup", {"file": {"name": "a"}}, tag="sweep")
    # Approvals keep their reserved slice: 0.35 spent, 0.2 reserved for them, and this
    # approval's estimate fits inside it.
    h.gate.run("approval", {"command": "ls"}, tag="approval")
    assert h.gate.journal.tail(1)[0]["tag"] == "approval"
    # A tag with no cap of its own sees the daily cap minus the reserve.
    with pytest.raises(BudgetError, match="daily cap"):
        h.gate.run("tool_gate", {"tool": "x", "arguments": {}}, tag="tool_gate")


def test_gate_reserve_is_a_floor_at_zero(tmp_path):
    h = build_gate(tmp_path, [], settings_obj=settings(approval_reserve_usd=5.0, daily_cap_usd=0.5))
    assert h.gate._caps("sweep")["daily"] == 0.0
    assert h.gate._caps("approval")["daily"] == 0.5
    assert h.gate._caps("approval").get("daily:approval") is None
