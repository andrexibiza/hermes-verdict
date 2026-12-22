"""pre_llm_call hook: suggest at most one skill for the turn (advisory, fail-closed).

The roster is shortlisted lexically before asking, so the question stays small even when a
profile has dozens of skills installed. If routing is enabled and cannot run, the hook says
so in its context line instead of passing the turn off as unrouted.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path

from ..recipes import skill_recipe
from ..runtime import build_gate
from ..settings import Settings

logger = logging.getLogger(__name__)
_FRONT = re.compile(r"^---\s*\n(.*?)\n---", re.DOTALL)
_FIELD = re.compile(r"^(name|description):\s*(.+?)\s*$", re.MULTILINE)
_WORD = re.compile(r"[a-z0-9][a-z0-9_+-]{2,}")


def load_skill_roster(skills_dir) -> list[tuple[str, str]]:
    root = Path(skills_dir)
    roster: list[tuple[str, str]] = []
    if not root.is_dir():
        return roster
    for path in sorted(root.glob("**/SKILL.md")):
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        block = _FRONT.search(text)
        if not block:
            continue
        fields = {key: value.strip().strip('"').strip("'")
                  for key, value in _FIELD.findall(block.group(1))}
        name = fields.get("name") or path.parent.name
        if name:
            roster.append((name, fields.get("description", "")[:160]))
    return roster[:200]


def default_skills_dir() -> Path:
    try:
        from hermes_constants import get_hermes_home
        return Path(get_hermes_home()) / "skills"
    except Exception:
        return Path.home() / ".hermes" / "skills"


def _tokens(text: str) -> set[str]:
    return set(_WORD.findall((text or "").lower()))


def shortlist(roster: list[tuple[str, str]], text: str, limit: int = 12) -> list[tuple[str, str]]:
    """Keep the most lexically relevant skills (by name/description overlap), capped at `limit`."""
    wanted = _tokens(text)
    scored = []
    for index, (name, description) in enumerate(roster):
        words = _tokens(name.replace("_", " ").replace("-", " ")) | _tokens(description)
        score = len(wanted & words)
        scored.append((-score, index, name, description))
    scored.sort()
    return [(name, description) for _, _, name, description in scored[:max(2, int(limit))]]


_FALLBACK = ("[verdict] Skill routing could not run this turn; check the skill list "
             "directly if a skill may apply.")


def make_hook(ctx, *, gate_factory=None, skills_dir=None):
    def pre_llm_call(user_message: str = "", **kwargs):
        settings = None
        try:
            settings = Settings.from_ctx(ctx)
            if not settings.skill_router_enabled:
                return None
            text = str(user_message or "").strip()
            if not text:
                return None
            roster = load_skill_roster(skills_dir or default_skills_dir())
            if len(roster) < 2:
                return None
            picks = shortlist(roster, text, settings.skill_router_roster)
            recipe = skill_recipe(dict(picks))
            gate = gate_factory() if gate_factory else build_gate(ctx)
            decision = gate.run(recipe, {"request": text[:4000],
                                         "skills": {name: desc for name, desc in picks}},
                                context={"threshold": settings.skill_router_threshold},
                                tag="skill_route")
            if decision.outcome is None:
                raise RuntimeError("no usable verdict")
            chosen = decision.outcome.verdict
            if not chosen:
                return None
            return {"context": (f"[verdict] Skill hint: `{chosen}` looks relevant to this "
                                "request. Load it if it fits; ignore this hint otherwise.")}
        except Exception as exc:
            logger.warning("verdict skill router: failing closed (%s: %s)",
                           type(exc).__name__, exc)
            if settings is not None and not settings.skill_router_enabled:
                return None
            return {"context": _FALLBACK}
    return pre_llm_call
