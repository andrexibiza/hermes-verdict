"""Endpoint catalog and route chains.

The `provider` setting is a chain: `opencode_go` or `opencode_go:jev-1.16,typesafe:jev-latest`.
Routes are tried in order; the first one that answers wins. A vendor key is only ever sent
to its own fixed host.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Mapping
from urllib.parse import urlsplit
_LOOPBACK = {"localhost", "127.0.0.1", "::1"}


@dataclass(frozen=True)
class Limits:
    kinds: frozenset = frozenset({"noul", "choice", "score"})
    max_questions: int | None = None
    max_body: int | None = None


@dataclass(frozen=True)
class Endpoint:
    name: str
    url: str
    default_model: str
    key_env: str
    prices: Mapping[str, float]      # model -> USD per 1M input tokens; "*" is the fallback
    models: tuple = ()
    limits: Limits | None = None
    key_optional: bool = False
    url_fixed: bool = True
    model_required: bool = False
    wire: str = "systemone"          # request/response format (see verdict.wire)

    def price(self, model: str) -> float | None:
        if model in self.prices:
            return float(self.prices[model])
        return self.prices.get("*")


_JEV = Limits()
_OLLAMA = Limits(max_questions=64, max_body=65_536)

CATALOG: dict[str, Endpoint] = {
    "opencode_go": Endpoint(
        name="opencode_go",
        url="https://opencode.ai/inference/go/systemone/v1/systemone",
        default_model="jev-1.16",
        key_env="OPENCODE_GO_API_KEY",
        prices={"jev-1.16": 0.021, "jev-1.14": 0.042, "gemini-decision-2": 0.10,
                "gemini-decision-1": 0.10, "*": 0.042},
        models=("jev-1.16", "jev-1.14", "gemini-decision-2", "gemini-decision-1"),
        limits=_JEV,
    ),
    "typesafe": Endpoint(
        name="typesafe",
        url="https://api.typesafe.ai/v1/systemone",
        default_model="jev-latest",
        key_env="TYPESAFE_API_KEY",
        prices={"*": 0.042},
        models=("jev-latest", "jev-1.14.0"),
        limits=_JEV,
    ),
    "openai": Endpoint(
        name="openai",
        url="https://api.openai.com/v1/decisions",
        default_model="gpt-6-luna",
        key_env="OPENAI_API_KEY",
        prices={"gpt-6-luna": 0.10, "*": 0.10},
        models=("gpt-6-luna",),
        limits=Limits(max_questions=400),
        wire="openai_decisions",
    ),
    "ollama": Endpoint(
        name="ollama",
        url="http://127.0.0.1:11434/v1/systemone",
        default_model="laya",
        key_env="VERDICT_OLLAMA_API_KEY",
        prices={"*": 0.0},
        models=("laya", "tev1"),
        limits=_OLLAMA,
        key_optional=True,
        url_fixed=False,
    ),
    "custom": Endpoint(
        name="custom",
        url="",
        default_model="",
        key_env="VERDICT_API_KEY",
        prices={},
        limits=None,
        url_fixed=False,
        model_required=True,
    ),
}


def check_url(url: str) -> None:
    parts = urlsplit(url)
    if not parts.scheme or not parts.hostname:
        raise ValueError("endpoint must be an absolute URL")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError("endpoint must not contain credentials, a query or a fragment")
    if parts.scheme == "https":
        return
    if parts.scheme == "http" and parts.hostname in _LOOPBACK:
        return
    raise ValueError("endpoint must be https:// (plain http:// is allowed only for localhost)")


@dataclass(frozen=True)
class Route:
    name: str
    url: str
    model: str
    key_env: str
    price_per_token: float
    limits: Limits | None
    key_optional: bool
    wire: str = "systemone"
    local: bool = False


def parse_chain(spec: str, default_model: str = "") -> list[tuple[str, str]]:
    """Parse `a, b:model` into [(name, model), ...], preserving order and removing duplicates."""
    text = (spec or "").strip() or "opencode_go"
    out: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for part in re.split(r"[,\s]+", text):
        if not part:
            continue
        name, _, model = part.partition(":")
        name = name.strip().lower()
        if not name:
            raise ValueError(f"provider chain entry {part!r} has no provider name")
        pair = (name, model.strip() or default_model)
        if pair not in seen:
            seen.add(pair)
            out.append(pair)
    if not out:
        raise ValueError("provider chain is empty")
    return out


def resolve_chain(spec: str, *, model: str = "", base_url: str = "",
                  usd_per_mtok: float = 0.0) -> list[Route]:
    """Turn the provider setting into concrete routes. Raises ValueError on bad configuration."""
    routes: list[Route] = []
    for name, entry_model in parse_chain(spec, model):
        endpoint = CATALOG.get(name)
        if endpoint is None:
            raise ValueError(f"unknown provider {name!r}; choose one of: {', '.join(sorted(CATALOG))}")
        url = endpoint.url
        if (base_url or "").strip():
            if endpoint.url_fixed:
                raise ValueError(
                    f"endpoint can't be changed for provider {name!r} (it would redirect {endpoint.key_env})")
            url = base_url.strip()
        if not url:
            raise ValueError(f"provider {name!r} needs base_url in the plugin settings")
        check_url(url)
        mdl = (entry_model or endpoint.default_model).strip()
        if not mdl and endpoint.model_required:
            raise ValueError(f"provider {name!r} needs a model in the plugin settings")
        rate = usd_per_mtok if (usd_per_mtok and usd_per_mtok > 0) else endpoint.price(mdl)
        if rate is None:
            raise ValueError(f"no price known for {name}/{mdl}; set usd_per_mtok in the plugin settings")
        routes.append(Route(name=name, url=url, model=mdl, key_env=endpoint.key_env,
                            price_per_token=float(rate) / 1_000_000, limits=endpoint.limits,
                            key_optional=endpoint.key_optional, wire=endpoint.wire,
                            local=(name == "ollama" or (urlsplit(url).hostname or "").lower() in _LOOPBACK)))
    return routes
