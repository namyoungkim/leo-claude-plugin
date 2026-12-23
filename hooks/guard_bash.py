"""PreToolUse (Bash): the entry point hooks.json runs for every Bash call.

It reads the command once and runs both Bash checks in one process:
block_dangerous_commands, then pre_commit_guard. One interpreter start per
Bash call instead of two.
"""

from __future__ import annotations

import sys

import block_dangerous_commands
import hook_io
import pre_commit_guard
import shell_parse


def main() -> int:
    data = hook_io.read_input()
    command = hook_io.get_str(data, "tool_input", "command")
    if not command:
        return hook_io.ALLOW
    try:
        parsed = list(shell_parse.events(command))
    except shell_parse.ParseError as error:
        hook_io.fail(
            f"could not read the command ({error}); dangerous-command blocking and the commit guard did not run"
        )
    reason = block_dangerous_commands.find_reason(parsed)
    if reason:
        hook_io.block(reason)
    if "git" not in command:
        return hook_io.ALLOW
    return pre_commit_guard.guard(parsed, hook_io.get_str(data, "cwd"))


if __name__ == "__main__":
    sys.exit(main())
