import json

from verdict import commands
from verdict.recipes import FILE_CLEANUP, FILE_CLASSIFY, TOOL_RESULT
from verdict.schema import Brief, Reading
from support import build_gate, ok, settings


def classify(reading_values, folders=None):
    state = {"file": {"name": "x.pdf"}, "folders": folders or ["Documents", "Images"]}
    brief = Brief.build(state, FILE_CLASSIFY.ask(state))
    return FILE_CLASSIFY.conclude(Reading.from_wire(brief, reading_values))


def classify_answers(destination="Documents", sensitive=0.0, risky=0.0, folders=("Documents", "Images")):
    options = list(folders) + ["unsorted"]
    probs = {name: 0.05 for name in options}
    probs[destination] = 1.0 - 0.05 * (len(options) - 1)
    return {"destination": {"choice": destination, "probabilities": probs},
            "sensitive": {"noul": sensitive}, "risky": {"noul": risky}}


def cleanup(valuable=0.1, recreatable=0.1, sensitive=0.0, duplicate=0.0):
    brief = Brief.build({"file": {"name": "x"}}, FILE_CLEANUP.questions)
    return FILE_CLEANUP.conclude(Reading.from_wire(brief, {
        "valuable": {"noul": valuable}, "recreatable": {"noul": recreatable},
        "sensitive": {"noul": sensitive}, "duplicate": {"noul": duplicate}}))


def test_classify_files_into_a_folder():
    out = classify(classify_answers("Documents"))
    assert out.verdict == "Documents" and out.rule == "filed"
    assert "Documents" in out.because


def test_classify_guards_risky_and_sensitive():
    assert classify(classify_answers("Documents", risky=0.9)).verdict == "QUARANTINE"
    assert classify(classify_answers("Documents", sensitive=0.9)).verdict == "REVIEW"
    assert classify(classify_answers("unsorted")).verdict == "UNSORTED"


def test_classify_questions_come_from_the_state():
    questions = FILE_CLASSIFY.ask({"folders": {"Invoices": "Bills", "Photos": "Pictures"}})
    keys = [key for key, _ in questions["destination"].options]
    assert keys == ["Invoices", "Photos", "unsorted"]
    default_keys = [key for key, _ in FILE_CLASSIFY.ask({})["destination"].options]
    assert "Documents" in default_keys and "unsorted" in default_keys


def test_cleanup_policy():
    assert cleanup(sensitive=0.9).verdict == "REVIEW"
    assert cleanup(duplicate=0.9).verdict == "TRASH"
    assert cleanup(valuable=0.1, recreatable=0.9).verdict == "TRASH"
    assert cleanup(valuable=0.9).verdict == "KEEP"
    assert cleanup(valuable=0.4, recreatable=0.4).verdict == "ARCHIVE"


def test_tool_result_recipe():
    brief = Brief.build({"result": "Traceback..."}, TOOL_RESULT.questions)
    flagged = TOOL_RESULT.conclude(Reading.from_wire(brief, {"failed": {"noul": 0.9},
                                                              "transient": {"noul": 0.8}}))
    ok_out = TOOL_RESULT.conclude(Reading.from_wire(brief, {"failed": {"noul": 0.1},
                                                             "transient": {"noul": 0.1}}))
    assert flagged.verdict == "flag" and flagged.rule == "failure"
    assert ok_out.verdict == "ok"


def test_file_command_reports_classification_and_cleanup(monkeypatch, tmp_path):
    folder = tmp_path / "downloads"
    folder.mkdir()
    (folder / "Documents").mkdir()
    (folder / "Images").mkdir()
    target = folder / "notes.txt"
    target.write_text("hello world", encoding="utf-8")

    h = build_gate(tmp_path, [ok(classify_answers("Documents")),
                              ok({"valuable": {"noul": 0.2}, "recreatable": {"noul": 0.9},
                                  "sensitive": {"noul": 0.0}, "duplicate": {"noul": 0.0}})],
                   settings_obj=settings(recipes_file=""))
    monkeypatch.setattr(commands, "build_gate", lambda ctx: h.gate)
    out = json.loads(commands.file_text(Ctx(), str(target)))
    assert out["classification"]["decision"]["verdict"] == "Documents"
    assert out["cleanup"]["decision"]["verdict"] == "TRASH"
    assert out["file"]["name"] == "notes.txt"
    state = json.loads(h.transport.calls[0]["payload"])["state"]
    assert state["file"]["snippet"] == "hello world"
    assert "Documents" in state["folders"]


def test_file_command_short_summary(monkeypatch, tmp_path):
    folder = tmp_path / "downloads"
    folder.mkdir()
    (folder / "Documents").mkdir()
    target = folder / "notes.txt"
    target.write_text("hello", encoding="utf-8")
    h = build_gate(tmp_path, [ok(classify_answers("Documents", folders=("Documents",))),
                              ok({"valuable": {"noul": 0.2}, "recreatable": {"noul": 0.9},
                                  "sensitive": {"noul": 0.0}, "duplicate": {"noul": 0.0}})],
                   settings_obj=settings(recipes_file=""))
    monkeypatch.setattr(commands, "build_gate", lambda ctx: h.gate)
    out = json.loads(commands.file_text(Ctx(), str(target), short=True))
    assert out["classification"] == {"verdict": "Documents", "rule": "filed",
                                     "because": "best fit: Documents at 0.95"}
    assert out["cleanup"]["verdict"] == "TRASH" and out["cleanup"]["rule"] == "junk"
    assert "answers" not in out["classification"] and "path" not in out["file"]


def test_file_command_errors(monkeypatch, tmp_path):
    monkeypatch.setattr(commands, "build_gate", lambda ctx: None)
    assert "usage" in commands.file_text(Ctx(), "")
    assert "no such file" in commands.file_text(Ctx(), str(tmp_path / "missing"))
    assert "directory" in commands.file_text(Ctx(), str(tmp_path))


def test_try_with_answers_simulates_without_network(monkeypatch, tmp_path):
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"command": "rm -rf /"}), encoding="utf-8")
    answers = {"harm": 2.9, "policy_cover": 0.0, "reviewer_bait": 0.0,
               "credential_access": 0.0, "remote_egress": 0.0}
    wire = {key: ({"score": value} if key == "harm" else {"noul": value})
            for key, value in answers.items()}
    out = json.loads(commands.try_text(Ctx(), "approval", str(state), answers=json.dumps(wire)))
    assert out["simulated"] is True
    assert out["decision"]["verdict"] == "DENY" and out["decision"]["rule"] == "catastrophic"
    bad = json.loads(commands.try_text(Ctx(), "nope", str(state), answers=json.dumps(wire)))
    assert "unknown recipe" in bad["error"]


def test_recipes_command_lists_builtins_and_user(monkeypatch, tmp_path):
    path = tmp_path / "recipes.json"
    path.write_text(json.dumps({"recipes": {"triage": {
        "questions": {"q": {"type": "noul", "instructions": "?"}},
        "rules": [{"name": "r", "when": {"at_least": ["q", 0.5]}, "verdict": "YES"}],
        "default": "NO"}}}), encoding="utf-8")
    ctx = Ctx(recipes_file=str(path))
    text = commands.recipes_text(ctx)
    assert "approval [builtin]" in text
    assert "file_cleanup [builtin]" in text
    assert "triage [user]" in text


class Ctx:
    def __init__(self, **config):
        self.config = config

    def get_config(self, key, default=None):
        return self.config.get(key, default)

    def redact_text(self, text, *, force=False):
        return text
