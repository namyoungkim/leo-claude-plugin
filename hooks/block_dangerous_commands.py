"""PreToolUse (Bash): block a short list of commands that destroy a machine.

Blocks with exit 2; the reason on stderr is what Claude sees. The command is
read with shell_parse, so text in strings, here-docs and comments is ignored.
"""

from __future__ import annotations

import os
import re
import sys
from typing import List, Optional, Set

import hook_io
import shell_parse

_DISK_DEVICE = re.compile(
    r"^/dev/(r?disk\d|sd[a-z]|hd[a-z]|x?vd[a-z]|nvme\d|mmcblk\d|mapper/)"
)
_OPEN_MODE = re.compile(r"^(0?777|(a|ugo)?[+=]rwx)$")
_RECURSIVE_SHORT = re.compile(r"^-[A-Za-z]*[rR][A-Za-z]*$")


def _is_root_or_home(target: str) -> bool:
    """True for / or the home directory itself, with or without a trailing / or /*."""
    path = target[:-2] if target.endswith("/*") else target
    path = path.rstrip("/") or "/"
    home = os.path.expanduser("~").rstrip("/")
    return path in {"/", "~", "$HOME", "${HOME}", home}


def _rm_reason(args: List[str]) -> Optional[str]:
    options = [a for a in args if a.startswith("-") and a != "--"]
    recursive = any(o == "--recursive" or _RECURSIVE_SHORT.match(o) for o in options)
    targets = [a for a in args if not a.startswith("-")]
    if recursive and any(_is_root_or_home(t) for t in targets):
        return "recursive rm on / or the home directory."
    return None


def _chmod_reason(args: List[str]) -> Optional[str]:
    modes = [a for a in args if not a.startswith("-")][:1]
    if any(_OPEN_MODE.match(m) for m in modes):
        return "chmod 777. Grant only the permissions that are needed."
    return None


def _dd_reason(args: List[str]) -> Optional[str]:
    outputs = [a[3:] for a in args if a.startswith("of=")]
    if any(_DISK_DEVICE.match(o) for o in outputs):
        return "dd writing to a disk device."
    return None


def _find_exec_reason(args: List[str]) -> Optional[str]:
    """find ... -exec <command> ; runs that command."""
    for index, arg in enumerate(args[:-1]):
        if arg not in ("-exec", "-execdir", "-ok", "-okdir"):
            continue
        inner = args[index + 1 :]
        stops = [i for i, a in enumerate(inner) if a in (";", "+")]
        inner = inner[: stops[0]] if stops else inner
        simple = shell_parse.simplify([shell_parse.Word(a) for a in inner])
        reason = reason_for(simple) if simple else None
        if reason:
            return reason
    return None


def reason_for(command: shell_parse.Simple) -> Optional[str]:
    """Return why this simple command is blocked, or None."""
    program, args = command.program, command.args
    if any(
        ">" in op and _DISK_DEVICE.match(target) for op, target in command.redirects
    ):
        return "redirect onto a disk device."
    if program in ("sudo", "doas"):
        return f"{program}. Ask the user to run privileged commands themselves."
    if program == "find":
        return _find_exec_reason(args)
    if program == "rm":
        return _rm_reason(args)
    if program == "chmod":
        return _chmod_reason(args)
    if program == "mkfs" or program.startswith("mkfs."):
        return "mkfs formats a disk."
    if program == "dd":
        return _dd_reason(args)
    if program == "tee" and any(_DISK_DEVICE.match(a) for a in args):
        return "tee writing to a disk device."
    return None


def is_fork_bomb(parsed: List[shell_parse.Event]) -> bool:
    """A function that pipes into itself in the background: f() { f | f & }."""
    functions: Set[str] = {e.name for e in parsed if e.kind == shell_parse.FUNCTION}
    commands = [e for e in parsed if e.kind == shell_parse.COMMAND]
    for first, second in zip(commands, commands[1:]):
        left, right = (
            shell_parse.simplify(first.words),
            shell_parse.simplify(second.words),
        )
        if left is None or right is None or left.program not in functions:
            continue
        if (
            left.program == right.program
            and first.terminator == "|"
            and second.terminator == "&"
        ):
            return True
    return False


def find_reason(parsed: List[shell_parse.Event]) -> Optional[str]:
    """Return why the parsed command line is blocked, or None."""
    if is_fork_bomb(parsed):
        return "fork bomb."
    for event in parsed:
        if event.kind != shell_parse.COMMAND:
            continue
        simple = shell_parse.simplify(event.words)
        reason = reason_for(simple) if simple else None
        if reason:
            return reason
    return None


def main() -> int:
    command = hook_io.get_str(hook_io.read_input(), "tool_input", "command")
    if not command:
        return hook_io.ALLOW
    try:
        parsed = list(shell_parse.events(command))
    except shell_parse.ParseError as error:
        hook_io.fail(
            f"could not read the command ({error}); dangerous-command blocking did not run"
        )
    reason = find_reason(parsed)
    if reason:
        hook_io.block(reason)
    return hook_io.ALLOW


if __name__ == "__main__":
    sys.exit(main())
