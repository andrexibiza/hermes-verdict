"""Assemble the Gate from a Hermes plugin ctx. Hermes imports stay inside functions."""
from __future__ import annotations

from pathlib import Path

from .breaker import Breaker
from .cache import DecisionCache
from .gate import Gate
from .journal import Journal
from .purse import Purse
from .settings import Settings
from .transport import HttpTransport

VERSION = "0.2.0"


def get_secret(name: str) -> str:
    try:
        from agent.secret_scope import get_secret as _get
        return str(_get(name) or "")
    except Exception:
        return ""


def _default_data_dir() -> Path:
    from plugins.plugin_storage import plugin_data_dir
    return Path(plugin_data_dir("verdict"))


def build_gate(ctx, *, data_dir=None, transport=None, get_secret_fn=None,
               version: str = VERSION, now=None) -> Gate:
    settings = Settings.from_ctx(ctx)
    directory = Path(data_dir) if data_dir is not None else _default_data_dir()
    directory.mkdir(parents=True, exist_ok=True)

    def redact(text: str) -> str:
        try:
            return ctx.redact_text(text, force=True)
        except Exception:
            return text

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
        journal=Journal(directory / "journal.jsonl"),
        breaker=Breaker(directory / "breaker.json", **breaker_kwargs),
        get_secret=get_secret_fn or get_secret,
        redact=redact,
        version=version,
        payload_path=(directory / "payloads.jsonl") if settings.log_payloads else None,
        **gate_kwargs,
    )
