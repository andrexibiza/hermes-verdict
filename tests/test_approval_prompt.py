import json

from verdict.integrations import approval_prompt as ap


def messages(command, description="", policy=""):
    system = "You are an approval reviewer."
    if policy:
        system += "\n\n" + ap.POLICY_MARKER + policy
    user = (f"The agent wants to run a command.\nflagged as: {description}\n\n"
            f"<command>\n{command}\n</command>\n\nApprove or deny.")
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def test_extract_request_reads_command_description_and_policy():
    request = ap.extract_request(messages("ls -la", "read-only listing", "ls is fine"))
    assert request == ("ls -la", "read-only listing", "ls is fine")


def test_extract_request_without_policy_or_description():
    request = ap.extract_request(messages("pwd"))
    assert request == ("pwd", "", "")


def test_extract_request_ignores_other_prompts():
    assert ap.extract_request([{"role": "user", "content": "hello"}]) is None
    assert ap.extract_request([]) is None
    assert ap.extract_request([{"role": "user", "content": "<command>unclosed"}]) is None


def test_build_state_redacts_before_truncating():
    seen = []

    def redact(text):
        seen.append(text)
        return text.replace("SECRET", "X")

    state, truncated = ap.build_state("echo SECRET", "desc SECRET", "policy SECRET",
                                      redact=redact, command_chars=5)
    assert truncated is True
    assert state["command"] == "echo "
    assert "SECRET" not in json.dumps(state)
    assert seen[0] == "echo SECRET"
    assert state["flagged_as"] == "desc X"
    assert state["operator_policy"] == "policy X"


def test_build_state_omits_empty_fields():
    state, truncated = ap.build_state("ls", "", "", redact=lambda text: text)
    assert state == {"command": "ls"} and truncated is False
