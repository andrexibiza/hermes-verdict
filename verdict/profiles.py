"""Recommended activation profiles for the opt-in gates.

Each profile is a small set of ``plugins.entries.verdict.settings`` values that can be
printed with ``hermes verdict profile [name]`` and copied into Hermes's config. Profiles
only choose gate modes and the self-improvement mode; budgets, providers and routes stay
as configured.
"""
from __future__ import annotations

from typing import Any

CONFIG_ROOT = "plugins.entries.verdict.settings"

PROFILES: dict[str, dict[str, Any]] = {
    "observe": {
        "label": "Observe",
        "recommended": False,
        "summary": "Every newer gate runs in shadow mode: real decisions are journaled and "
                   "graded, nothing is blocked or rewritten; self-improvement records proposals "
                   "without applying them.",
        "settings": {
            "pretool_gate": "shadow",
            "posttool_review": "shadow",
            "memory_gate": "shadow",
            "verify_gate": "shadow",
            "inbound_triage": "shadow",
            "grounding": "shadow",
            "approval_outcomes": True,
            "self_improve": "report",
        },
        "notes": [
            "Use this first for a day or more, then inspect `hermes verdict status` and "
            "`hermes verdict calibrate` before enforcing anything.",
            "Shadow modes still call the decision model and journal each decision (billed "
            "normally); budgets apply.",
        ],
    },
    "guarded": {
        "label": "Guarded (recommended production)",
        "recommended": True,
        "summary": "Core safety gates enforce: the pre-tool gate blocks dangerous or egress "
                   "calls, the memory gate allows only safe stores, completion keeps working "
                   "until results are reported, and grounding marks unsupported replies. "
                   "Inbound triage stays shadow because its enforced action drops messages.",
        "settings": {
            "pretool_gate": "enforce",
            "posttool_review": "hint",
            "memory_gate": "block",
            "verify_gate": "enforce",
            "inbound_triage": "shadow",
            "grounding": "mark",
            "approval_outcomes": True,
            "self_improve": "apply",
        },
        "notes": [
            "Review shadow inbound triage output first; move to the strict profile (or set "
            "inbound_triage: enforce) only if dropping matching messages is acceptable.",
            "The pre-tool gate reviews terminal, write_file and patch by default; adjust "
            "pretool_gate_tools if your tool names differ.",
        ],
    },
    "strict": {
        "label": "Strict",
        "recommended": False,
        "summary": "All guarded gates plus inbound triage enforced; self-improvement records "
                   "threshold proposals without applying them.",
        "settings": {
            "pretool_gate": "enforce",
            "posttool_review": "hint",
            "memory_gate": "block",
            "verify_gate": "enforce",
            "inbound_triage": "enforce",
            "grounding": "mark",
            "approval_outcomes": True,
            "self_improve": "report",
        },
        "notes": [
            "Inbound triage drops messages it judges spam or unaddressed group chatter; a "
            "message it cannot judge is still dispatched.",
            "Keep self_improve at report until you have enough human-resolved outcomes to "
            "review proposals, then set apply if automatic threshold changes are wanted.",
        ],
    },
}

ALIASES = {
    "shadow": "observe",
    "production": "guarded",
    "recommended": "guarded",
    "lockdown": "strict",
}


def _canonical(name: str) -> str:
    key = str(name or "").strip().lower()
    return ALIASES.get(key, key)


def names() -> list[str]:
    return list(PROFILES)


def get_profile(name: str) -> dict[str, Any]:
    key = _canonical(name)
    if key not in PROFILES:
        choices = ", ".join(names())
        raise KeyError(f"unknown profile {name!r}; choose one of {choices}")
    entry = PROFILES[key]
    return {
        "name": key,
        "config_root": CONFIG_ROOT,
        "label": entry["label"],
        "recommended": bool(entry["recommended"]),
        "summary": entry["summary"],
        "settings": dict(entry["settings"]),
        "notes": list(entry["notes"]),
    }


def profile_list() -> dict[str, Any]:
    return {
        "config_root": CONFIG_ROOT,
        "profiles": [
            {
                "name": key,
                "label": entry["label"],
                "recommended": bool(entry["recommended"]),
                "summary": entry["summary"],
                "settings": dict(entry["settings"]),
            }
            for key, entry in PROFILES.items()
        ],
    }
