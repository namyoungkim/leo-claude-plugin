"""Input and output helpers shared by the hook scripts.

Claude Code passes hook input as JSON on stdin (tool_input.file_path,
tool_input.command, cwd). It sets no CLAUDE_FILE_PATH or CLAUDE_BASH_COMMAND
variable: a hook that reads those sees empty strings and passes every input
without an error.

Exit codes: 0 allows, 2 blocks (stderr is shown to Claude), 1 is a visible
non-blocking error. Input that cannot be read exits 1, never 0, because a
silent pass is the failure these hooks exist to prevent.
"""

from __future__ import annotations

import json
import sys
from typing import Any, Dict, NoReturn

ALLOW = 0
ERROR = 1
BLOCK = 2


def fail(message: str) -> NoReturn:
    """Report a hook that could not do its job, without blocking the tool call."""
    print(f"leo-claude-plugin hook error: {message}", file=sys.stderr)
    sys.exit(ERROR)


def block(reason: str) -> NoReturn:
    print(f"Blocked: {reason}", file=sys.stderr)
    sys.exit(BLOCK)


def read_input() -> Dict[str, Any]:
    raw = sys.stdin.read()
    try:
        data = json.loads(raw)
    except ValueError:
        fail("hook input is not valid JSON")
    if not isinstance(data, dict):
        fail("hook input is not a JSON object")
    return data


def get_str(data: Dict[str, Any], *keys: str) -> str:
    """Return the string at the key path, or "" when the path is absent."""
    value: Any = data
    for key in keys:
        if not isinstance(value, dict) or key not in value:
            return ""
        value = value[key]
    if value is None:
        return ""
    if not isinstance(value, str):
        fail(f"hook input field {'.'.join(keys)} is not a string")
    return value


def emit_context(event: str, text: str) -> None:
    """Hand text to Claude without blocking. Plain stdout on exit 0 is not shown to it."""
    print(
        json.dumps(
            {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}
        )
    )
