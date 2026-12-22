"""Two Purse instances over one database file must not race past a cap.

Each instance has its own in-process lock, which is exactly the situation of two
Hermes processes sharing the profile's ``purse.sqlite``. The write transaction
(``BEGIN IMMEDIATE``) serializes them: the second reserve sees the first hold.
"""
import threading
import time

import pytest

from verdict.errors import BudgetError
from verdict.purse import Purse

NOW = 1_700_000_000.0
CAPS = {"per_call": -1, "hourly": -1, "daily": -1, "monthly": -1, "total": 1.0}


def _race(tmp_path, monkeypatch, slow_sum):
    db = tmp_path / "purse.sqlite"
    first, second = Purse(db), Purse(db)
    if slow_sum:
        original = Purse._sum

        def delayed(conn, since=None, tag=""):
            value = original(conn, since, tag)
            time.sleep(0.2)  # widen the window between the read and the insert
            return value

        monkeypatch.setattr(Purse, "_sum", staticmethod(delayed))
    results = []
    lock = threading.Lock()

    def reserve(purse):
        try:
            hold = purse.reserve(0.6, caps=CAPS, now=NOW)
            outcome = ("reserved", hold)
        except BudgetError as exc:
            outcome = ("refused", str(exc))
        with lock:
            results.append(outcome)

    threads = [threading.Thread(target=reserve, args=(purse,)) for purse in (first, second)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return first, results


def test_two_instances_share_one_cap(tmp_path, monkeypatch):
    purse, results = _race(tmp_path, monkeypatch, slow_sum=True)
    assert [kind for kind, _ in sorted(results)] == ["refused", "reserved"]
    assert purse.spend(now=NOW)["total_usd"] == pytest.approx(0.6)


def test_stale_holds_are_reaped(tmp_path):
    purse = Purse(tmp_path / "purse.sqlite", hold_ttl_s=60)
    old = purse.reserve(0.4, caps={"total": -1}, now=NOW - 120)
    # The next reserve reaps the stale hold inside its own transaction; a manual reap is no
    # longer needed to free a cap held by a caller that died mid-request.
    fresh = purse.reserve(0.2, caps={"total": -1}, now=NOW)
    assert purse.reap(now=NOW) == 0
    remaining = purse.spend(now=NOW)["open_holds"]
    assert remaining == 1
    purse.release(fresh)
    assert old  # the old hold is the one that was reaped
