"""Stop hook: run the fast gates before Claude Code ends its turn.

Runs the verify command for its fast rows only: the convention and guidance checkers and the two
ruff rows. It never runs mypy, the docs-sync check or the test suite. On a failing row it blocks the
stop once, with the capped table and output; when Claude Code is already continuing because of this
hook, it lets the stop through. An environment that is not synced yet, a verify command that cannot
run, or one that takes too long does not block.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from importlib.util import find_spec
from pathlib import Path

from _hook import block

FAST_STEPS = ("conventions", "guidance", "ruff-check", "ruff-format")
VERIFY_FOUND_PROBLEMS = 1  # verify's exit code for a failing row; other codes mean it could not run
TIMEOUT_SECONDS = 60


def already_blocked(payload: str) -> bool:
    """Return whether Claude Code is continuing because a Stop hook already blocked."""
    try:
        data = json.loads(payload)
    except json.JSONDecodeError:
        return False
    return isinstance(data, dict) and data.get("stop_hook_active") is True


def main() -> int:
    """Run the hook; it always returns 0 and blocks through its JSON output."""
    project_dir = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path.cwd())
    verify = project_dir / "tools" / "verify.py"
    if already_blocked(sys.stdin.read()) or not verify.is_file() or find_spec("ruff") is None:
        return 0
    command = [sys.executable, str(verify)]
    for step in FAST_STEPS:
        command += ["--only", step]
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            check=False,
            cwd=project_dir,
            timeout=TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return 0
    if result.returncode == VERIFY_FOUND_PROBLEMS:
        block(
            "The fast gates fail. Fix them, or say why they are left failing, before stopping.\n"
            f"{result.stdout}{result.stderr}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
