"""Assemble the Gate from a Hermes plugin ctx. Hermes imports stay inside functions."""
from __future__ import annotations

import stat
from pathlib import Path

from .breaker import Breaker
from .cache import DecisionCache
from .gate import Gate
from .improve import Improver, LearningStore
from .journal import Journal
from .purse import Purse
from .settings import Settings
from .transport import HttpTransport

VERSION = "0.8.9"


def get_secret(name: str) -> str:
    try:
        from agent.secret_scope import get_secret as _get
        return str(_get(name) or "")
    except Exception:
        return ""


def _default_data_dir() -> Path:
    from plugins.plugin_storage import plugin_data_dir
    return Path(plugin_data_dir("verdict"))


def _private_directory(directory: Path) -> None:
    """Plugin data holds spend records and prompt-derived answers: keep it owner-only."""
    directory.mkdir(parents=True, exist_ok=True)
    try:
        directory.chmod(stat.S_IRWXU)
    except OSError:
        pass


def build_gate(ctx, *, data_dir=None, transport=None, get_secret_fn=None,
               version: str = VERSION, now=None, settings_override: Settings | None = None) -> Gate:
    settings = settings_override or Settings.from_ctx(ctx)
    directory = Path(data_dir) if data_dir is not None else _default_data_dir()
    _private_directory(directory)

    def redact(text: str) -> str:
        # No fallback to the original text: the gate refuses the call when this raises,
        # because sending an unredacted state is worse than sending nothing.
        return ctx.redact_text(text, force=True)

    breaker_kwargs = {"failures": settings.breaker_failures, "cooldown_s": settings.breaker_cooldown_s}
    gate_kwargs = {}
    if now is not None:
        breaker_kwargs["now"] = now
        gate_kwargs["now"] = now
    return Gate(
        settings,
        transport=transport or HttpTransport(timeout=settings.timeout_s, retries=settings.retries),
        purse=Purse(directory / "purse.sqlite"),
        cache=DecisionCache(directory / "cache.sqlite"),
        journal=Journal(directory / "journal.sqlite"),
        breaker=Breaker(directory / "breaker.json", **breaker_kwargs),
        get_secret=get_secret_fn or get_secret,
        redact=redact,
        version=version,
        payload_path=(directory / "payloads.jsonl") if settings.log_payloads else None,
        improver=Improver(LearningStore(directory / "learned.sqlite"), settings, now=now),
        **gate_kwargs,
    )
