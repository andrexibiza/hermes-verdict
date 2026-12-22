"""Plugin settings: one frozen dataclass, read from ctx.get_config on every call."""
from __future__ import annotations

from dataclasses import dataclass

DEFAULTS = {
    "provider": "opencode_go", "model_name": "", "base_url": "", "usd_per_mtok": 0.0,
    "per_call_cap_usd": 0.05, "hourly_cap_usd": -1.0, "daily_cap_usd": 0.5,
    "monthly_cap_usd": -1.0, "total_cap_usd": 5.0, "cap_utc_offset_hours": 0,
    "timeout_s": 3.0, "retries": 1, "max_state_chars": 200000, "cache_ttl_s": 300.0,
    "log_payloads": False, "breaker_failures": 3, "breaker_cooldown_s": 60.0,
    "effort_enabled": False, "effort_levels": ("low", "medium", "high"), "effort_models": (),
    "skill_router_enabled": False, "skill_router_threshold": 0.7, "skill_router_roster": 12,
    "pretool_gate": "off", "pretool_gate_tools": ("terminal", "write_file", "patch"),
    "pretool_gate_fail": "closed", "journal_max_rows": 0,
    "posttool_review": "off", "posttool_review_tools": (), "posttool_review_chars": 2000,
    "memory_gate": "off", "memory_gate_chars": 1500,
    "recipes_file": "", "approval_command_chars": 64000,
}


def _bool(value, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return default


def _float(value, default: float) -> float:
    try:
        if value is None or value == "" or isinstance(value, bool):
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _int(value, default: int) -> int:
    try:
        if value is None or value == "" or isinstance(value, bool):
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def _tuple(value, default) -> tuple:
    if isinstance(value, (list, tuple)):
        out = tuple(str(item).strip() for item in value if str(item).strip())
    elif isinstance(value, str):
        out = tuple(part.strip() for part in value.split(",") if part.strip())
    else:
        out = ()
    return out or tuple(default)


@dataclass(frozen=True)
class Settings:
    provider: str
    model: str
    base_url: str
    usd_per_mtok: float
    per_call_cap_usd: float
    hourly_cap_usd: float
    daily_cap_usd: float
    monthly_cap_usd: float
    total_cap_usd: float
    cap_utc_offset_hours: int
    timeout_s: float
    retries: int
    max_state_chars: int
    cache_ttl_s: float
    log_payloads: bool
    breaker_failures: int
    breaker_cooldown_s: float
    effort_enabled: bool
    effort_levels: tuple
    effort_models: tuple
    skill_router_enabled: bool
    skill_router_threshold: float
    skill_router_roster: int
    pretool_gate: str
    pretool_gate_tools: tuple
    pretool_gate_fail: str
    journal_max_rows: int
    posttool_review: str
    posttool_review_tools: tuple
    posttool_review_chars: int
    memory_gate: str
    memory_gate_chars: int
    recipes_file: str
    approval_command_chars: int

    @classmethod
    def from_ctx(cls, ctx) -> "Settings":
        return cls.from_mapping({key: ctx.get_config(key, None) for key in DEFAULTS})

    @classmethod
    def from_mapping(cls, values) -> "Settings":
        mapping = values or {}
        gate = str(mapping.get("pretool_gate") or "off").strip().lower()
        review = str(mapping.get("posttool_review") or "off").strip().lower()
        memory = str(mapping.get("memory_gate") or "off").strip().lower()
        # "model" is a reserved plugin-settings root (ctx.get_config("model") raises), so the
        # setting is named model_name; accept "model" only in plain mappings (tests, callers).
        model_value = mapping.get("model_name")
        if model_value is None:
            model_value = mapping.get("model")
        return cls(
            provider=str(mapping.get("provider") or DEFAULTS["provider"]).strip(),
            model=str(model_value or "").strip(),
            base_url=str(mapping.get("base_url") or "").strip(),
            usd_per_mtok=_float(mapping.get("usd_per_mtok"), 0.0),
            per_call_cap_usd=_float(mapping.get("per_call_cap_usd"), DEFAULTS["per_call_cap_usd"]),
            hourly_cap_usd=_float(mapping.get("hourly_cap_usd"), DEFAULTS["hourly_cap_usd"]),
            daily_cap_usd=_float(mapping.get("daily_cap_usd"), DEFAULTS["daily_cap_usd"]),
            monthly_cap_usd=_float(mapping.get("monthly_cap_usd"), DEFAULTS["monthly_cap_usd"]),
            total_cap_usd=_float(mapping.get("total_cap_usd"), DEFAULTS["total_cap_usd"]),
            cap_utc_offset_hours=_int(mapping.get("cap_utc_offset_hours"), 0),
            timeout_s=_float(mapping.get("timeout_s"), DEFAULTS["timeout_s"]),
            retries=_int(mapping.get("retries"), DEFAULTS["retries"]),
            max_state_chars=_int(mapping.get("max_state_chars"), DEFAULTS["max_state_chars"]),
            cache_ttl_s=_float(mapping.get("cache_ttl_s"), DEFAULTS["cache_ttl_s"]),
            log_payloads=_bool(mapping.get("log_payloads"), False),
            breaker_failures=_int(mapping.get("breaker_failures"), DEFAULTS["breaker_failures"]),
            breaker_cooldown_s=_float(mapping.get("breaker_cooldown_s"), DEFAULTS["breaker_cooldown_s"]),
            effort_enabled=_bool(mapping.get("effort_enabled"), False),
            effort_levels=_tuple(mapping.get("effort_levels"), DEFAULTS["effort_levels"]),
            effort_models=_tuple(mapping.get("effort_models"), ()),
            skill_router_enabled=_bool(mapping.get("skill_router_enabled"), False),
            skill_router_threshold=_float(mapping.get("skill_router_threshold"), 0.7),
            skill_router_roster=_int(mapping.get("skill_router_roster"), 12),
            pretool_gate=gate if gate in ("off", "shadow", "enforce") else "off",
            pretool_gate_tools=_tuple(mapping.get("pretool_gate_tools"), DEFAULTS["pretool_gate_tools"]),
            pretool_gate_fail=(str(mapping.get("pretool_gate_fail") or DEFAULTS["pretool_gate_fail"]).strip().lower()
                               if str(mapping.get("pretool_gate_fail") or "").strip().lower() in ("open", "closed")
                               else DEFAULTS["pretool_gate_fail"]),
            journal_max_rows=_int(mapping.get("journal_max_rows"), DEFAULTS["journal_max_rows"]),
            posttool_review=review if review in ("off", "shadow", "hint") else "off",
            posttool_review_tools=_tuple(mapping.get("posttool_review_tools"), ()),
            posttool_review_chars=_int(mapping.get("posttool_review_chars"), DEFAULTS["posttool_review_chars"]),
            memory_gate=memory if memory in ("off", "shadow", "block") else "off",
            memory_gate_chars=_int(mapping.get("memory_gate_chars"), DEFAULTS["memory_gate_chars"]),
            recipes_file=str(mapping.get("recipes_file") or "").strip(),
            approval_command_chars=_int(mapping.get("approval_command_chars"), DEFAULTS["approval_command_chars"]),
        )
