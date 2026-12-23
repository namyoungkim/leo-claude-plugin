"""PreToolUse (Edit|Write): block edits to files that usually hold secrets.

Blocks with exit 2; the reason on stderr is what Claude sees. Matching is on
whole file names and directory names, so `src/credentials.py` or
`design-token.json` stay editable.
"""

from __future__ import annotations

import re
import sys
from pathlib import PurePosixPath

import hook_io

_TEMPLATE_SUFFIXES = (".example", ".sample", ".template", ".dist")
_SECRET_DIRS = {".ssh", ".aws"}
_KEY_SUFFIXES = (".pem", ".key")
_PRIVATE_KEY_NAMES = {"id_rsa", "id_dsa", "id_ecdsa", "id_ed25519"}
_EXACT_NAMES = {"token.json", "kubeconfig"}
# Source and prose files inside secrets/ or named *credentials* are code about
# secrets, not secrets.
_CODE_SUFFIXES = {
    ".py",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".go",
    ".rs",
    ".java",
    ".rb",
    ".md",
    ".rst",
    ".html",
}
_DOTENV = re.compile(r"^\.env(\..+)?$")


def is_sensitive(path: str) -> bool:
    parts = PurePosixPath(path.lower().replace("\\", "/")).parts
    if not parts:
        return False
    name = parts[-1]
    directories = set(parts[:-1])
    suffix = PurePosixPath(name).suffix
    stem = name[: -len(suffix)] if suffix else name

    if name.endswith(_TEMPLATE_SUFFIXES) or name.endswith(".pub"):
        return False
    if _DOTENV.match(name) or name in _EXACT_NAMES or name in _PRIVATE_KEY_NAMES:
        return True
    if name.endswith(_KEY_SUFFIXES) or name.endswith(".kubeconfig"):
        return True
    if directories & _SECRET_DIRS:
        return True
    if suffix in _CODE_SUFFIXES:
        return False
    return "secrets" in directories or stem.endswith("credentials")


def main() -> int:
    path = hook_io.get_str(hook_io.read_input(), "tool_input", "file_path")
    if path and is_sensitive(path):
        hook_io.block(
            f"{path} looks like a secrets file. Ask the user to edit it themselves."
        )
    return hook_io.ALLOW


if __name__ == "__main__":
    sys.exit(main())
