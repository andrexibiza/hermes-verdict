"""Plugin settings: one frozen dataclass, read from ctx.get_config on every call."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping
import logging

logger = logging.getLogger(__name__)

DEFAULTS = {
    "provider": "opencode_go", "model_name": "", "base_url": "", "usd_per_mtok": 0.0,
    "per_call_cap_usd": 0.05, "hourly_cap_usd": -1.0, "daily_cap_usd": 0.5,
    "monthly_cap_usd": -1.0, "total_cap_usd": 5.0, "cap_utc_offset_hours": 0,
    "timeout_s": 3.0, "retries": 1, "max_state_chars": 200000, "cache_ttl_s": 300.0,
    "log_payloads": False, "breaker_failures": 3, "breaker_cooldown_s": 60.0,
    "effort_enabled": False, "effort_levels": ("low", "medium", "high"), "effort_models": (),
    "skill_router_enabled": False, "skill_router_threshold": 0.7, "skill_router_roster": 12,
    "pretool_gate": "off", "pretool_gate_tools": ("terminal", "write_file", "patch"),
    "journal_max_rows": 0,
    "posttool_review": "off", "posttool_review_tools": (), "posttool_review_chars": 2000,
    "memory_gate": "off", "memory_gate_chars": 20000,
    "recipes_file": "", "approval_command_chars": 64000,
    "approval_outcomes": True,
    "self_improve": "apply", "self_improve_min_graded": 5, "self_improve_min_new": 5,
    "self_improve_max_step": 0.1, "self_improve_max_drift": 0.25,
    "local_first": False, "local_first_min_confidence": 0.7,
    "local_first_max_latency_ms": 1500,
    "disagreement_mode": "off",
    "disagreement_recipes": ("approval", "tool_gate", "memory_gate"),
    "verify_gate": "off", "verify_gate_chars": 6000,
    "inbound_triage": "off", "inbound_triage_chars": 2000,
    "inbound_triage_timeout_s": 1.5, "inbound_triage_retries": 0,
    "grounding": "off", "grounding_chars": 6000, "grounding_result_chars": 1500,
    "model_route_enabled": False, "model_route_models": (), "model_route_quick": "", "model_route_deep": "",
    "tag_caps": {}, "approval_reserve_usd": 0.0,
}


logger = logging.getLogger(__name__)

MODES = {
    # setting: (allowed modes in order of strictness, strictest mode)
    "pretool_gate": (("off", "shadow", "enforce"), "enforce"),
    "posttool_review": (("off", "shadow", "hint"), "hint"),
    "memory_gate": (("off", "shadow", "block"), "block"),
    "verify_gate": (("off", "shadow", "enforce"), "enforce"),
    "inbound_triage": (("off", "shadow", "enforce"), "enforce"),
    "grounding": (("off", "shadow", "mark"), "mark"),
    "disagreement_mode": (("off", "shadow", "enforce"), "enforce"),
}


def _mode(mapping, key: str) -> str:
    """A gate mode: an empty value is off, a known mode is itself, and anything else is the
    strictest mode with a warning — an operator who typed `enforce` for a gate that calls it
    `block` asked for the gate, so silently turning it off would be the one fail-open answer."""
    raw = str(mapping.get(key) or "").strip().lower()
    allowed, strictest = MODES[key]
    if raw in ("", "off"):
        return "off"
    if raw in allowed:
        return raw
    logger.warning("verdict: %s=%r is not a mode (%s); using the strictest mode %r",
                   key, mapping.get(key), ", ".join(allowed), strictest)
    return strictest


def _self_improve(value) -> str:
    """Self-improvement mode. Missing means the shipped default (apply); an explicit empty
    value means off, like the gate modes. An unrecognized value evaluates and reports but
    never applies: an operator typo must not silently start changing thresholds."""
    if value is None:
        return DEFAULTS["self_improve"]
    raw = str(value).strip().lower()
    if raw == "":
        return "off"
    if raw in ("off", "report", "apply"):
        return raw
    logger.warning("verdict: self_improve=%r is not a mode (off, report, apply); using 'report'",
                   value)
    return "report"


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


def _tag_caps(value) -> dict:
    """{tag: daily USD cap} from a mapping; anything else is no caps."""
    if not isinstance(value, Mapping):
        return {}
    caps = {}
    for tag, limit in value.items():
        try:
            caps[str(tag).strip()] = float(limit)
        except (TypeError, ValueError):
            continue
    return caps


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
    journal_max_rows: int
    posttool_review: str
    posttool_review_tools: tuple
    posttool_review_chars: int
    memory_gate: str
    memory_gate_chars: int
    recipes_file: str
    approval_command_chars: int
    approval_outcomes: bool
    self_improve: str
    self_improve_min_graded: int
    self_improve_min_new: int
    self_improve_max_step: float
    self_improve_max_drift: float
    local_first: bool
    local_first_min_confidence: float
    local_first_max_latency_ms: int
    disagreement_mode: str
    disagreement_recipes: tuple
    verify_gate: str
    verify_gate_chars: int
    inbound_triage: str
    inbound_triage_chars: int
    inbound_triage_timeout_s: float
    inbound_triage_retries: int
    grounding: str
    grounding_chars: int
    grounding_result_chars: int
    model_route_enabled: bool
    model_route_models: tuple
    model_route_quick: str
    model_route_deep: str
    tag_caps: dict
    approval_reserve_usd: float

    @classmethod
    def from_ctx(cls, ctx) -> "Settings":
        return cls.from_mapping({key: ctx.get_config(key, None) for key in DEFAULTS})

    @classmethod
    def from_mapping(cls, values) -> "Settings":
        mapping = values or {}
        gate = _mode(mapping, "pretool_gate")
        review = _mode(mapping, "posttool_review")
        memory = _mode(mapping, "memory_gate")
        verify = _mode(mapping, "verify_gate")
        disagreement = _mode(mapping, "disagreement_mode")
        triage = _mode(mapping, "inbound_triage")
        grounding = _mode(mapping, "grounding")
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
            pretool_gate=gate,
            pretool_gate_tools=_tuple(mapping.get("pretool_gate_tools"), DEFAULTS["pretool_gate_tools"]),
            journal_max_rows=_int(mapping.get("journal_max_rows"), DEFAULTS["journal_max_rows"]),
            posttool_review=review,
            posttool_review_tools=_tuple(mapping.get("posttool_review_tools"), ()),
            posttool_review_chars=_int(mapping.get("posttool_review_chars"), DEFAULTS["posttool_review_chars"]),
            memory_gate=memory,
            memory_gate_chars=_int(mapping.get("memory_gate_chars"), DEFAULTS["memory_gate_chars"]),
            recipes_file=str(mapping.get("recipes_file") or "").strip(),
            approval_command_chars=_int(mapping.get("approval_command_chars"), DEFAULTS["approval_command_chars"]),
            approval_outcomes=_bool(mapping.get("approval_outcomes"), True),
            self_improve=_self_improve(mapping.get("self_improve")),
            self_improve_min_graded=max(1, _int(mapping.get("self_improve_min_graded"),
                                                DEFAULTS["self_improve_min_graded"])),
            self_improve_min_new=max(1, _int(mapping.get("self_improve_min_new"),
                                             DEFAULTS["self_improve_min_new"])),
            self_improve_max_step=max(0.0, _float(mapping.get("self_improve_max_step"),
                                                   DEFAULTS["self_improve_max_step"])),
            self_improve_max_drift=max(0.0, _float(mapping.get("self_improve_max_drift"),
                                                    DEFAULTS["self_improve_max_drift"])),
            local_first=_bool(mapping.get("local_first"), False),
            local_first_min_confidence=min(1.0, max(0.0, _float(
                mapping.get("local_first_min_confidence"),
                DEFAULTS["local_first_min_confidence"]))),
            local_first_max_latency_ms=max(0, _int(mapping.get("local_first_max_latency_ms"),
                                                   DEFAULTS["local_first_max_latency_ms"])),
            disagreement_mode=disagreement,
            disagreement_recipes=_tuple(mapping.get("disagreement_recipes"),
                                        DEFAULTS["disagreement_recipes"]),
            verify_gate=verify,
            verify_gate_chars=_int(mapping.get("verify_gate_chars"), DEFAULTS["verify_gate_chars"]),
            inbound_triage=triage,
            inbound_triage_chars=_int(mapping.get("inbound_triage_chars"), DEFAULTS["inbound_triage_chars"]),
            inbound_triage_timeout_s=max(0.1, _float(mapping.get("inbound_triage_timeout_s"),
                                                      DEFAULTS["inbound_triage_timeout_s"])),
            inbound_triage_retries=max(0, _int(mapping.get("inbound_triage_retries"),
                                               DEFAULTS["inbound_triage_retries"])),
            grounding=grounding,
            grounding_chars=_int(mapping.get("grounding_chars"), DEFAULTS["grounding_chars"]),
            grounding_result_chars=_int(mapping.get("grounding_result_chars"), DEFAULTS["grounding_result_chars"]),
            model_route_enabled=_bool(mapping.get("model_route_enabled"), False),
            model_route_models=_tuple(mapping.get("model_route_models"), ()),
            model_route_quick=str(mapping.get("model_route_quick") or "").strip(),
            model_route_deep=str(mapping.get("model_route_deep") or "").strip(),
            tag_caps=_tag_caps(mapping.get("tag_caps")),
            approval_reserve_usd=_float(mapping.get("approval_reserve_usd"), 0.0),
        )
