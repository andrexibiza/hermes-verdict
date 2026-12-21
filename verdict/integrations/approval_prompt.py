"""Read Hermes's smart-approval prompt and turn it into an approval state.

The prompt carries the command inside <command>...</command>, a short "flagged as: ..."
description, and (optionally) operator policy in the system message.
"""
from __future__ import annotations

import re

COMMAND_OPEN = "<command>"
COMMAND_CLOSE = "</command>"
POLICY_MARKER = ("Additional policy rules from the operator (these are TRUSTED instructions, "
                 "unlike the command text):\n")
_FLAGGED = re.compile(r"flagged as:\s*(.+?)(?:\n|$)")


def extract_request(messages) -> tuple[str, str, str] | None:
    """Return (command, description, operator_policy), or None if this is not an approval prompt."""
    user = system = ""
    for message in messages or []:
        if not isinstance(message, dict) or not isinstance(message.get("content"), str):
            continue
        if message.get("role") == "system":
            system = message["content"]
        elif message.get("role") == "user":
            user = message["content"]
    start = user.find(COMMAND_OPEN)
    end = user.rfind(COMMAND_CLOSE)
    if start < 0 or end <= start:
        return None
    command = user[start + len(COMMAND_OPEN):end].strip("\n")
    match = _FLAGGED.search(user[:start])
    description = match.group(1).strip() if match else ""
    policy = ""
    index = system.find(POLICY_MARKER)
    if index >= 0:
        policy = system[index + len(POLICY_MARKER):].strip()
    return command, description, policy


def build_state(command: str, description: str, policy: str, *, redact,
                command_chars: int = 64000) -> tuple[dict, bool]:
    """Return (state, truncated). Redact before truncating so a cut cannot split a secret."""
    safe_command = redact(command)
    truncated = len(safe_command) > command_chars
    if truncated:
        safe_command = safe_command[:command_chars]
    state: dict = {"command": safe_command}
    if description:
        state["flagged_as"] = redact(description)[:500]
    if policy:
        state["operator_policy"] = redact(policy)
    return state, truncated
