"""PostToolUse (Edit|Write): format the edited file with its language's formatter.

A formatter that is not installed is skipped. A formatter that fails reports
its own exit code, which Claude Code shows as a non-blocking hook error.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from typing import List, Optional

import hook_io

_PRETTIER_SUFFIXES = (".ts", ".tsx", ".js", ".jsx")


def local_prettier(path: str) -> Optional[str]:
    """Find node_modules/.bin/prettier in the file's directory or a parent."""
    directory = os.path.dirname(os.path.abspath(path))
    while True:
        candidate = os.path.join(directory, "node_modules", ".bin", "prettier")
        if os.path.isfile(candidate):
            return candidate
        parent = os.path.dirname(directory)
        if parent == directory:
            return None
        directory = parent


def formatter_for(path: str) -> Optional[List[str]]:
    """Return the command that formats this file, or None when there is none to run."""
    if path.endswith(".py") and shutil.which("ruff"):
        return ["ruff", "format", path]
    if path.endswith(".rs") and shutil.which("rustfmt"):
        return ["rustfmt", path]
    if path.endswith(".go") and shutil.which("gofmt"):
        return ["gofmt", "-w", path]
    if path.endswith(_PRETTIER_SUFFIXES):
        # The project's own prettier first; never `npx`, which fails or downloads
        # when the project has none.
        prettier = local_prettier(path) or shutil.which("prettier")
        if prettier:
            return [prettier, "--write", path]
    return None


def main() -> int:
    path = hook_io.get_str(hook_io.read_input(), "tool_input", "file_path")
    if not path or not os.path.isfile(path):
        return hook_io.ALLOW
    command = formatter_for(path)
    if command is None:
        return hook_io.ALLOW
    result = subprocess.run(
        command, cwd=os.path.dirname(path) or ".", stdout=subprocess.DEVNULL
    )
    return hook_io.ALLOW if result.returncode == 0 else hook_io.ERROR


if __name__ == "__main__":
    sys.exit(main())
