from verdict.breaker import Breaker

NOW = 1_700_000_000.0


def make(tmp_path, clock, **kwargs):
    return Breaker(tmp_path / "breaker.json", now=lambda: clock["t"], **kwargs)


def test_opens_after_threshold_and_cools_down(tmp_path):
    clock = {"t": NOW}
    breaker = make(tmp_path, clock, failures=2, cooldown_s=30)
    assert breaker.is_open("p") is False
    breaker.fail("p")
    assert breaker.is_open("p") is False
    breaker.fail("p")
    assert breaker.is_open("p") is True
    assert breaker.snapshot()["p"]["open"] is True
    clock["t"] += 31
    assert breaker.is_open("p") is False


def test_success_resets(tmp_path):
    clock = {"t": NOW}
    breaker = make(tmp_path, clock, failures=2)
    breaker.fail("p")
    breaker.success("p")
    breaker.fail("p")
    assert breaker.is_open("p") is False


def test_state_is_shared_between_instances(tmp_path):
    clock = {"t": NOW}
    first = make(tmp_path, clock, failures=1)
    first.fail("p")
    second = make(tmp_path, clock, failures=1)
    assert second.is_open("p") is True
    second.success("p")
    assert first.is_open("p") is False


def test_corrupt_file_is_ignored(tmp_path):
    (tmp_path / "breaker.json").write_text("not json", encoding="utf-8")
    breaker = make(tmp_path, {"t": NOW})
    assert breaker.is_open("p") is False
    breaker.fail("p")
    assert breaker.snapshot()["p"]["fails"] == 1
