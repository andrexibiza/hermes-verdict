import pytest

from verdict.settings import DEFAULTS, Settings


def test_defaults():
    s = Settings.from_mapping({})
    assert s.provider == "opencode_go"
    assert s.per_call_cap_usd == 0.05
    assert s.daily_cap_usd == 0.5
    assert s.total_cap_usd == 5.0
    assert s.hourly_cap_usd == -1.0 and s.monthly_cap_usd == -1.0
    assert s.cache_ttl_s == 300
    assert s.retries == 1
    assert s.effort_levels == ("low", "medium", "high")
    assert s.pretool_gate == "off"
    assert s.pretool_gate_tools == ("terminal", "write_file", "patch")
    assert s.skill_router_roster == 12
    assert s.posttool_review == "off" and s.posttool_review_tools == ()
    assert s.posttool_review_chars == 2000 and s.recipes_file == ""
    assert s.memory_gate == "off" and s.memory_gate_chars == 20000


def test_mapping_coercions():
    s = Settings.from_mapping({
        "provider": " opencode_go:jev-1.14, typesafe ",
        "model_name": "jev-1.16", "usd_per_mtok": "1.5",
        "daily_cap_usd": "0.25", "hourly_cap_usd": 2, "retries": "2",
        "cache_ttl_s": "0", "log_payloads": "true", "effort_enabled": "yes",
        "effort_models": "deepseek, gemini",
        "pretool_gate": "ENFORCE", "pretool_gate_tools": ["terminal"],
        "skill_router_threshold": "0.8", "posttool_review": "hint", "recipes_file": "/tmp/r.yaml",
        "memory_gate": "BLOCK", "memory_gate_chars": "900",
    })
    assert s.provider == "opencode_go:jev-1.14, typesafe"
    assert s.usd_per_mtok == pytest.approx(1.5)
    assert s.hourly_cap_usd == pytest.approx(2.0)
    assert s.retries == 2 and s.cache_ttl_s == 0
    assert s.log_payloads is True and s.effort_enabled is True
    assert s.effort_models == ("deepseek", "gemini")
    assert s.pretool_gate == "enforce" and s.pretool_gate_tools == ("terminal",)
    assert s.skill_router_threshold == pytest.approx(0.8)
    assert s.posttool_review == "hint" and s.recipes_file == "/tmp/r.yaml"
    assert s.memory_gate == "block" and s.memory_gate_chars == 900


def test_memory_gate_choices():
    assert Settings.from_mapping({"memory_gate": "SHADOW"}).memory_gate == "shadow"
    # An unrecognized mode is the strictest mode, never off: the operator asked for the gate.
    assert Settings.from_mapping({"memory_gate": "loud"}).memory_gate == "block"


def test_posttool_review_choices():
    assert Settings.from_mapping({"posttool_review": "HINT"}).posttool_review == "hint"
    assert Settings.from_mapping({"posttool_review": "loud"}).posttool_review == "hint"


def test_bad_values_fall_back_to_defaults():
    # A gate mode that is not a mode resolves to the strictest mode (with a warning), so a
    # typo like `enforce` for a gate that calls it `block` never disables the gate.
    s = Settings.from_mapping({"pretool_gate": "loud", "retries": "many", "daily_cap_usd": None,
                               "effort_levels": []})
    assert s.pretool_gate == "enforce"
    assert s.retries == DEFAULTS["retries"]
    assert s.daily_cap_usd == DEFAULTS["daily_cap_usd"]
    assert s.effort_levels == DEFAULTS["effort_levels"]


def test_model_alias_only_in_plain_mappings():
    assert Settings.from_mapping({"model": "jev-1.14"}).model == "jev-1.14"
    assert Settings.from_mapping({"model_name": "a", "model": "b"}).model == "a"


def test_from_ctx_never_asks_for_the_reserved_model_key():
    class Ctx:
        def __init__(self):
            self.keys = []

        def get_config(self, key, default=None):
            self.keys.append(key)
            if key == "model":
                raise AssertionError("reserved key read")
            return {"provider": "typesafe", "cache_ttl_s": 0}.get(key, default)

    ctx = Ctx()
    s = Settings.from_ctx(ctx)
    assert s.provider == "typesafe" and s.cache_ttl_s == 0
    assert "model" not in ctx.keys and "model_name" in ctx.keys
