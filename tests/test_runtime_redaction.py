"""runtime.build_gate: the redactor's failure must not fall through to the original text."""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[1]))

from verdict.errors import SpecError  # noqa: E402
from verdict.runtime import build_gate  # noqa: E402
from verdict.schema import Brief, Question  # noqa: E402


class Ctx:
    def __init__(self, redact):
        self._redact = redact

    def get_config(self, key, default=None):
        return default

    def redact_text(self, text, *, force=False):
        return self._redact(text)


def test_a_raising_ctx_redactor_refuses_the_call(tmp_path):
    def boom(text):
        raise RuntimeError("redactor down")

    gate = build_gate(Ctx(boom), data_dir=tmp_path, get_secret_fn=lambda name: "k")
    with pytest.raises(SpecError):
        gate.ask(Brief.build({"text": "secret"}, {"q": Question.truth("?")}))


def test_data_directory_is_private(tmp_path):
    import stat
    target = tmp_path / "data"
    build_gate(Ctx(lambda text: text), data_dir=target, get_secret_fn=lambda name: "k")
    assert stat.S_IMODE(target.stat().st_mode) == 0o700
    gate = build_gate(Ctx(lambda text: text), data_dir=target, get_secret_fn=lambda name: "k")
    assert stat.S_IMODE(gate.purse.path.stat().st_mode) == 0o600
