from pathlib import Path

import yaml

from verdict.recipes import TOOL_RECIPES
from verdict.settings import DEFAULTS

ROOT = Path(__file__).resolve().parents[1]


def manifest():
    return yaml.safe_load((ROOT / "plugin.yaml").read_text(encoding="utf-8"))


def test_manifest_identity_and_surfaces():
    m = manifest()
    assert m["name"] == "verdict"
    assert m["version"] == "0.3.0"
    assert m["manifest_version"] == 2
    assert m["provides_tools"] == ["decide"]
    assert set(m["provides_hooks"]) == {"pre_tool_call", "pre_llm_call"}
    assert m["provides_middleware"] == ["llm_request"]
    assert m["license"] == "MIT"
    assert m["homepage"] == "https://github.com/andrexibiza/hermes-verdict"


def test_schema_covers_every_setting():
    schema = manifest()["config_schema"]
    missing = set(DEFAULTS) - set(schema)
    assert not missing, missing
    for key, value in DEFAULTS.items():
        entry = schema[key]
        assert "type" in entry and "label" in entry
        if isinstance(value, bool):
            assert entry["type"] == "bool"
        elif isinstance(value, int):
            assert entry["type"] == "int"
        elif isinstance(value, float):
            assert entry["type"] == "float"
        elif isinstance(value, str):
            assert entry["type"] == "str"
        if isinstance(value, (bool, int, float, str)):
            assert entry.get("default") == value, key


def test_secret_settings_are_declared_as_env_secrets():
    schema = manifest()["config_schema"]
    for key in ("opencode_go_api_key", "typesafe_api_key", "custom_api_key", "ollama_api_key"):
        assert schema[key]["type"] == "secret" and schema[key]["env"]


def test_tool_recipe_enum_matches_the_registry():
    from verdict import tool
    enum = tool.SCHEMA["parameters"]["properties"]["recipe"]["enum"]
    assert tuple(enum) == TOOL_RECIPES


def test_skill_document_exists():
    assert (ROOT / "skills" / "verdict" / "SKILL.md").exists()
