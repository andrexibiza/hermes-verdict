import pytest

from verdict.endpoints import CATALOG, check_url, parse_chain, resolve_chain


def test_parse_chain_default_and_models():
    assert parse_chain("") == [("opencode_go", "")]
    assert parse_chain("opencode_go", "jev-1.14") == [("opencode_go", "jev-1.14")]
    assert parse_chain("opencode_go:jev-1.16, typesafe:jev-latest") == [
        ("opencode_go", "jev-1.16"), ("typesafe", "jev-latest")]
    assert parse_chain("opencode_go, opencode_go") == [("opencode_go", "")]
    assert parse_chain("OPENCODE_GO") == [("opencode_go", "")]


def test_resolve_default_route():
    routes = resolve_chain("opencode_go")
    assert len(routes) == 1
    route = routes[0]
    assert route.name == "opencode_go"
    assert route.model == "jev-1.16"
    assert route.url == CATALOG["opencode_go"].url
    assert route.price_per_token == pytest.approx(0.021 / 1_000_000)
    assert route.key_env == "OPENCODE_GO_API_KEY"


def test_resolve_chain_order_and_per_entry_model():
    routes = resolve_chain("opencode_go:jev-1.14,typesafe:jev-latest")
    assert [(r.name, r.model) for r in routes] == [("opencode_go", "jev-1.14"), ("typesafe", "jev-latest")]
    assert routes[0].price_per_token == pytest.approx(0.042 / 1_000_000)


def test_model_override_applies_to_entries_without_a_model():
    routes = resolve_chain("opencode_go,typesafe", model="gemini-decision-2")
    assert [r.model for r in routes] == ["gemini-decision-2", "gemini-decision-2"]


def test_unknown_provider_is_rejected():
    with pytest.raises(ValueError):
        resolve_chain("nope")


def test_fixed_host_rejects_base_url():
    with pytest.raises(ValueError):
        resolve_chain("opencode_go", base_url="https://evil.example/x")
    with pytest.raises(ValueError):
        resolve_chain("typesafe", base_url="https://evil.example/x")


def test_custom_needs_url_model_and_price():
    with pytest.raises(ValueError):
        resolve_chain("custom")
    with pytest.raises(ValueError):
        resolve_chain("custom", base_url="https://decide.example/v1/systemone", usd_per_mtok=1.0)
    with pytest.raises(ValueError):
        resolve_chain("custom", base_url="https://decide.example/v1/systemone", model="m")
    routes = resolve_chain("custom", base_url="https://decide.example/v1/systemone", model="m",
                           usd_per_mtok=1.0)
    assert routes[0].model == "m" and routes[0].price_per_token == pytest.approx(1e-6)
    assert routes[0].key_env == "VERDICT_API_KEY"


def test_ollama_allows_loopback_http_and_is_free():
    routes = resolve_chain("ollama")
    assert routes[0].url.startswith("http://127.0.0.1")
    assert routes[0].price_per_token == 0.0
    assert routes[0].key_optional is True
    assert routes[0].limits.max_questions == 64


def test_check_url_rules():
    check_url("https://example.com/v1/systemone")
    check_url("http://localhost:11434/v1/systemone")
    for bad in ("ftp://example.com", "http://example.com", "https://user:pw@example.com",
                "https://example.com/?q=1", "https://example.com/#x", "not a url"):
        with pytest.raises(ValueError):
            check_url(bad)
