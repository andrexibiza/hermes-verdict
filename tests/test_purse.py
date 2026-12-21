import pytest

from verdict.errors import BudgetError
from verdict.purse import Purse, day_start, month_start

NOW = 1_700_000_000.0
CAPS = {"per_call": 1.0, "hourly": -1, "daily": -1, "monthly": -1, "total": -1}


def test_reserve_settle_release(tmp_path):
    purse = Purse(tmp_path / "purse.sqlite")
    hold = purse.reserve(0.01, caps=CAPS, now=NOW)
    assert purse.spend(now=NOW)["open_holds"] == 1
    assert purse.spend(now=NOW)["total_usd"] == pytest.approx(0.01)
    purse.settle(hold, provider="p", model="m", recipe="r", usd=0.004, now=NOW)
    spend = purse.spend(now=NOW)
    assert spend["open_holds"] == 0 and spend["calls"] == 1
    assert spend["total_usd"] == pytest.approx(0.004)
    hold2 = purse.reserve(0.01, caps=CAPS, now=NOW)
    purse.release(hold2)
    assert purse.spend(now=NOW)["open_holds"] == 0


def test_per_call_cap(tmp_path):
    purse = Purse(tmp_path / "purse.sqlite")
    with pytest.raises(BudgetError):
        purse.reserve(0.2, caps={"per_call": 0.1}, now=NOW)


def test_total_and_daily_caps(tmp_path):
    purse = Purse(tmp_path / "purse.sqlite")
    hold = purse.reserve(0.4, caps={"daily": 1.0, "total": 1.0}, now=NOW)
    purse.settle(hold, provider="p", model="m", recipe="r", usd=0.4, now=NOW)
    with pytest.raises(BudgetError):
        purse.reserve(0.7, caps={"daily": 1.0, "total": 5.0}, now=NOW)
    with pytest.raises(BudgetError):
        purse.reserve(0.7, caps={"daily": 5.0, "total": 1.0}, now=NOW)
    # a disabled cap does not block
    purse.reserve(0.7, caps={"daily": -1, "total": -1}, now=NOW)


def test_hourly_window_rolls(tmp_path):
    purse = Purse(tmp_path / "purse.sqlite")
    hold = purse.reserve(0.5, caps={"hourly": 0.6}, now=NOW)
    purse.settle(hold, provider="p", model="m", recipe="r", usd=0.5, now=NOW)
    with pytest.raises(BudgetError):
        purse.reserve(0.2, caps={"hourly": 0.6}, now=NOW + 1800)
    # after the rolling hour has passed the old spend is outside the window
    purse.reserve(0.2, caps={"hourly": 0.6}, now=NOW + 3601)


def test_day_and_month_boundaries():
    assert day_start(NOW, 0) <= NOW < day_start(NOW, 0) + 86400
    assert month_start(NOW, 0) <= NOW
    # a positive offset moves the UTC instant of the local midnight
    assert day_start(NOW, 6) != day_start(NOW, 0)
    assert day_start(NOW, 6) <= NOW


def test_daily_cap_resets_at_the_day_boundary(tmp_path):
    purse = Purse(tmp_path / "purse.sqlite")
    hold = purse.reserve(0.9, caps={"daily": 1.0}, now=NOW)
    purse.settle(hold, provider="p", model="m", recipe="r", usd=0.9, now=NOW)
    next_day = day_start(NOW, 0) + 86400 + 1
    purse.reserve(0.9, caps={"daily": 1.0}, now=next_day)


def test_spend_reports_windows(tmp_path):
    purse = Purse(tmp_path / "purse.sqlite")
    hold = purse.reserve(0.3, caps=CAPS, now=NOW)
    purse.settle(hold, provider="p", model="m", recipe="r", usd=0.3, now=NOW)
    spend = purse.spend(now=NOW)
    assert spend["hour_usd"] == pytest.approx(0.3)
    assert spend["today_usd"] == pytest.approx(0.3)
    assert spend["month_usd"] == pytest.approx(0.3)
    assert spend["total_usd"] == pytest.approx(0.3)
    assert spend["calls"] == 1


def test_recent_lists_entries(tmp_path):
    purse = Purse(tmp_path / "purse.sqlite")
    hold = purse.reserve(0.01, caps=CAPS, now=NOW)
    purse.settle(hold, provider="opencode_go", model="jev-1.16", recipe="approval", usd=0.01,
                 tokens_in=10, tokens_out=0, latency_ms=5, now=NOW)
    rows = purse.recent(5)
    assert len(rows) == 1 and rows[0]["recipe"] == "approval"
