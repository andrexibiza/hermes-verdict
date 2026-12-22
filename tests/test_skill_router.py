from verdict.gate import Decision
from verdict.integrations import skill_router
from verdict.policy import Outcome
from support import FakeCtx, FakeGate


def write_skill(root, name, description):
    folder = root / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {description}\n---\n\nBody\n", encoding="utf-8")


def make_roster(tmp_path):
    root = tmp_path / "skills"
    write_skill(root, "excel", "Create and edit Excel spreadsheets and formulas")
    write_skill(root, "pdf", "Read, merge and fill PDF files")
    write_skill(root, "poetry", "Write poems and song lyrics")
    return root


def decision(verdict="excel", rule="picked", because="picked excel"):
    return Decision(recipe="skill_route", reading=None, outcome=Outcome(verdict, rule, because, ()),
                    route="opencode_go", model="jev-1.16", usd=0.0, latency_ms=1, cached=False,
                    decision_id="d")


def ctx(**overrides):
    config = {"skill_router_enabled": True, "skill_router_threshold": 0.7}
    config.update(overrides)
    return FakeCtx(config)


def test_load_roster_reads_frontmatter(tmp_path):
    roster = skill_router.load_skill_roster(make_roster(tmp_path))
    assert [name for name, _ in roster] == ["excel", "pdf", "poetry"]
    assert "spreadsheets" in dict(roster)["excel"].lower()


def test_shortlist_prefers_lexical_matches_and_caps(tmp_path):
    roster = skill_router.load_skill_roster(make_roster(tmp_path))
    picks = skill_router.shortlist(roster, "build an excel spreadsheet with formulas", 12)
    assert picks[0][0] == "excel"
    assert len(skill_router.shortlist(roster, "excel", 2)) == 2


def test_hook_returns_one_hint(tmp_path):
    gate = FakeGate(decision("excel"))
    hook = skill_router.make_hook(ctx(), gate_factory=lambda: gate, skills_dir=make_roster(tmp_path))
    result = hook(user_message="Create an Excel spreadsheet with a budget table")
    assert "Skill hint: `excel`" in result["context"]
    kind, recipe, state, kwargs = gate.calls[0]
    assert kind == "run" and recipe.name == "skill_route"
    assert kwargs["context"] == {"threshold": 0.7}
    options = {key for key, _ in recipe.questions["skill"].options}
    assert "excel" in options and "none" in options
    assert state["skills"]["excel"].startswith("Create")


def test_hook_returns_none_when_no_skill_fits(tmp_path):
    gate = FakeGate(decision("", "none", "no listed skill is a clear fit"))
    hook = skill_router.make_hook(ctx(), gate_factory=lambda: gate, skills_dir=make_roster(tmp_path))
    assert hook(user_message="Write a poem") is None


def test_hook_skips_when_disabled_or_roster_is_small(tmp_path):
    gate = FakeGate(decision("excel"))
    hook = skill_router.make_hook(ctx(skill_router_enabled=False), gate_factory=lambda: gate,
                                  skills_dir=make_roster(tmp_path))
    assert hook(user_message="excel") is None
    empty = tmp_path / "empty"
    empty.mkdir()
    hook = skill_router.make_hook(ctx(), gate_factory=lambda: gate, skills_dir=empty)
    assert hook(user_message="excel") is None
    assert gate.calls == []


def test_hook_says_so_when_routing_cannot_run(tmp_path):
    hook = skill_router.make_hook(ctx(), gate_factory=lambda: FakeGate(exc=RuntimeError("boom")),
                                  skills_dir=make_roster(tmp_path))
    result = hook(user_message="excel spreadsheet")
    assert "Skill routing could not run" in result["context"]
