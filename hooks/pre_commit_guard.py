"""PreToolUse (Bash): guard every `git commit` in the command.

- Blocks a commit on main/master (exit 2, reason on stderr). A repository opts
  out with a .claude/allow-main-commits file. The first commit of a new
  repository is allowed.
- Reports lint failures to Claude without blocking and without changing files.

The hook runs before the command, so it follows the command's own `cd`,
`git -C` and branch switches to learn where and on which branch each commit
will land: `git switch -c feature/x && git commit` is a commit on feature/x.
A directory or branch that comes from a variable or a substitution cannot be
read from the unexpanded command; the commit is then judged by what is known
so far.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import hook_io
import shell_parse

PROTECTED = {"main", "master"}
OPT_OUT = os.path.join(".claude", "allow-main-commits")
UNKNOWN = ""  # a branch that cannot be read, or a detached HEAD; never protected
LINT_TIMEOUT_SECONDS = 60

_GIT_VALUE_OPTIONS = {
    "-C",
    "-c",
    "--git-dir",
    "--work-tree",
    "--namespace",
    "--super-prefix",
}
_GIT_LOCATION_OPTIONS = ("-C", "--git-dir", "--work-tree")
_NEW_BRANCH_OPTIONS = {"-c", "-C", "--create", "--force-create", "--orphan", "-b", "-B"}
_DETACH_OPTIONS = {"-d", "--detach"}
_COMMIT_VALUE_OPTIONS = {
    "-m", "--message", "-F", "--file", "-c", "--reedit-message", "-C", "--reuse-message",
    "--author", "--date", "-t", "--template", "--fixup", "--squash", "--cleanup", "--trailer",
}  # fmt: skip
_LINTERS: List[Tuple[str, Tuple[str, ...], List[str]]] = [
    (
        "ruff check",
        ("pyproject.toml", "ruff.toml", ".ruff.toml"),
        ["ruff", "check", "."],
    ),
    ("cargo clippy", ("Cargo.toml",), ["cargo", "clippy", "--all-targets", "--quiet"]),
    ("golangci-lint", ("go.mod",), ["golangci-lint", "run"]),
    ("eslint", ("package.json",), ["eslint", "."]),
]


@dataclass
class GitCall:
    location: List[str]
    subcommand: str
    args: List[str]


@dataclass
class State:
    directories: List[str]
    previous: str = ""
    pushed: List[str] = field(default_factory=list)
    pending_branch: Dict[str, str] = field(default_factory=dict)
    linted: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)

    @property
    def directory(self) -> str:
        return self.directories[-1]

    def move_to(self, directory: str) -> None:
        self.previous = self.directory
        self.directories[-1] = directory


def is_literal(text: str) -> bool:
    return bool(text) and not any(
        mark in text for mark in ("$", "`", shell_parse.UNKNOWN_VALUE)
    )


def change_directory(state: State, program: str, args: List[str]) -> None:
    """Follow cd, pushd and popd. A target that is not literal leaves the directory as known."""
    if program == "popd":
        if state.pushed:
            state.move_to(state.pushed.pop())
        return
    targets = [a for a in args if not a.startswith("-") or a == "-"]
    target = targets[0] if targets else "~"
    if target == "-":
        if state.previous:
            state.move_to(state.previous)
        return
    if not is_literal(target):
        return
    if program == "pushd":
        state.pushed.append(state.directory)
    state.move_to(
        os.path.normpath(os.path.join(state.directory, os.path.expanduser(target)))
    )


def parse_git(args: List[str]) -> Optional[GitCall]:
    """Split `git <global options> <subcommand> <args>`; keep the options that say where.

    A location that is not literal (`-C "$(pwd)"`) is dropped, so the call is
    judged in the directory known so far.
    """
    location: List[str] = []
    index = 0
    while index < len(args):
        arg = args[index]
        if not arg.startswith("-"):
            return GitCall(location, arg, args[index + 1 :])
        takes_next = arg in _GIT_VALUE_OPTIONS
        if arg.split("=", 1)[0] in _GIT_LOCATION_OPTIONS:
            # The shell expands a leading ~ before git sees it.
            option = (
                [arg, *(os.path.expanduser(a) for a in args[index + 1 : index + 2])]
                if takes_next
                else [arg]
            )
            if all(is_literal(part) for part in option):
                location.extend(option)
        index += 2 if takes_next else 1
    return None


def existing_directory(directory: str) -> str:
    """The directory, or its nearest existing parent: `mkdir -p docs && cd docs` has not run yet."""
    while not os.path.isdir(directory):
        parent = os.path.dirname(directory)
        if parent == directory:
            break
        directory = parent
    return directory


def _existing_locations(directory: str, location: List[str]) -> List[str]:
    """Point `-C <dir>` at the nearest existing parent when the command creates <dir> first."""
    resolved = list(location)
    for index, option in enumerate(resolved[:-1]):
        if option == "-C":
            resolved[index + 1] = existing_directory(
                os.path.join(directory, resolved[index + 1])
            )
    return resolved


def git_output(directory: str, call: GitCall, *query: str) -> Optional[str]:
    try:
        result = subprocess.run(
            ["git", *call.location, *query],
            cwd=directory,
            capture_output=True,
            text=True,
            check=False,
        )
    except (OSError, ValueError):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def _positionals(args: List[str]) -> List[str]:
    before_separator = args[: args.index("--")] if "--" in args else args
    return [a for a in before_separator if not a.startswith("-") or a == "-"]


def _resolve_name(directory: str, call: GitCall, name: str) -> Optional[str]:
    """Return the branch a bare name switches to, UNKNOWN, or None when HEAD stays."""

    def verified(ref: str) -> Optional[str]:
        return git_output(directory, call, "rev-parse", "--verify", "-q", ref)

    if name == "-":
        # No previous branch: the switch fails and HEAD stays.
        return git_output(directory, call, "rev-parse", "--abbrev-ref", "@{-1}")
    if not is_literal(name):
        return UNKNOWN
    if verified(f"refs/heads/{name}") is not None:
        return name
    if call.subcommand == "checkout":
        tracked = git_output(directory, call, "ls-files", "--error-unmatch", "--", name)
        if tracked is not None or os.path.exists(os.path.join(directory, name)):
            return None  # `git checkout <path>` restores a file
    if verified(f"refs/remotes/origin/{name}") is not None or name in PROTECTED:
        return name
    if verified(f"{name}^{{commit}}") is not None:
        return UNKNOWN  # a commit: detached HEAD
    return None  # not a ref: the command fails and HEAD stays


def switch_target(directory: str, call: GitCall) -> Optional[str]:
    """Return the branch a checkout/switch moves to, UNKNOWN, or None when HEAD stays."""
    args = call.args
    for index, arg in enumerate(args[:-1]):
        if arg in _NEW_BRANCH_OPTIONS:
            return args[index + 1]
    if any(arg in _DETACH_OPTIONS for arg in args):
        return UNKNOWN
    positional = _positionals(args)
    if call.subcommand == "checkout":
        has_paths = "--" in args and bool(args[args.index("--") + 1 :])
        if has_paths or len(positional) >= 2:
            return None  # `git checkout [<tree>] [--] <paths>` restores files
    if not positional:
        return None
    return _resolve_name(directory, call, positional[0])


def is_dry_run(args: List[str]) -> bool:
    """True when --dry-run is an option, not the value of -m or another option."""
    index = 0
    while index < len(args):
        if args[index] == "--dry-run":
            return True
        index += 2 if args[index] in _COMMIT_VALUE_OPTIONS else 1
    return False


def lint(state: State, top: str) -> None:
    """Record failing linters for this repository, once per command."""
    if top in state.linted:
        return
    state.linted.append(top)
    for label, markers, command in _LINTERS:
        if not shutil.which(command[0]) or not any(
            os.path.exists(os.path.join(top, m)) for m in markers
        ):
            continue
        try:
            result = subprocess.run(
                command,
                cwd=top,
                capture_output=True,
                text=True,
                check=False,
                timeout=LINT_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired:
            state.notes.append(
                f"[pre-commit lint] {label} did not finish in {LINT_TIMEOUT_SECONDS}s in {top}"
            )
            continue
        if result.returncode != 0:
            tail = "\n".join((result.stdout + result.stderr).strip().splitlines()[-20:])
            state.notes.append(
                f"[pre-commit lint, not blocking] {label} failed in {top}:\n{tail}"
            )


def handle_git(state: State, call: GitCall) -> None:
    directory = existing_directory(state.directory)
    call = GitCall(
        _existing_locations(directory, call.location), call.subcommand, call.args
    )
    top = git_output(directory, call, "rev-parse", "--show-toplevel")
    if top is None:
        return
    if call.subcommand in ("switch", "checkout"):
        target = switch_target(directory, call)
        if target is not None:
            state.pending_branch[top] = target
        return
    if call.subcommand != "commit" or is_dry_run(call.args):
        return
    head = (
        git_output(directory, call, "symbolic-ref", "--short", "-q", "HEAD") or UNKNOWN
    )
    branch = state.pending_branch.get(top, head)
    has_commits = (
        git_output(directory, call, "rev-parse", "--verify", "-q", "HEAD") is not None
    )
    if (
        branch in PROTECTED
        and has_commits
        and not os.path.exists(os.path.join(top, OPT_OUT))
    ):
        hook_io.block(
            f"direct commit to {branch} in {top}. Create a branch first: git switch -c feature/<name>"
        )
    lint(state, top)


def handle(state: State, event: shell_parse.Event) -> None:
    if event.kind == shell_parse.OPEN:
        state.directories.append(state.directory)
    elif event.kind == shell_parse.CLOSE:
        if len(state.directories) > 1:  # a stray `)` has no matching open
            state.directories.pop()
    elif event.kind == shell_parse.COMMAND:
        simple = shell_parse.simplify(event.words)
        if simple is None:
            return
        if simple.program in ("cd", "pushd", "popd"):
            change_directory(state, simple.program, simple.args)
        elif simple.program == "git":
            call = parse_git(simple.args)
            if call is not None:
                handle_git(state, call)


def guard(parsed: List[shell_parse.Event], directory: str) -> int:
    """Walk the parsed command line; blocks from inside, otherwise reports lint notes."""
    state = State([directory or os.getcwd()])
    for event in parsed:
        handle(state, event)
    if state.notes:
        hook_io.emit_context("PreToolUse", "\n".join(state.notes))
    return hook_io.ALLOW


def main() -> int:
    data = hook_io.read_input()
    command = hook_io.get_str(data, "tool_input", "command")
    if "git" not in command:
        return hook_io.ALLOW
    try:
        parsed = list(shell_parse.events(command))
    except shell_parse.ParseError as error:
        hook_io.fail(
            f"could not read the command ({error}); the commit guard did not run"
        )
    return guard(parsed, hook_io.get_str(data, "cwd"))


if __name__ == "__main__":
    sys.exit(main())
