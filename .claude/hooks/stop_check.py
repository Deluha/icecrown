"""Stop hook: run the fast gates before Claude Code ends a turn that edited the project.

Runs the verify command for its fast rows only: the convention and guidance checkers and the two
ruff rows. It never runs mypy, the docs-sync check or the test suite. On a failing row it blocks the
stop once, with the capped table and output. It does nothing when the session edited no file since
its last stop (the post-edit hook leaves a marker), when Claude Code is already continuing because
a Stop hook blocked, when the environment is not synced yet, or when the verify command cannot run,
takes too long or crashes.
"""

from __future__ import annotations

import os
import re
import sys
from importlib.util import find_spec
from pathlib import Path

from _hook import block, edit_marker, read_payload, run

FAST_STEPS = ("conventions", "guidance", "ruff-check", "ruff-format")
VERIFY_FOUND_PROBLEMS = 1  # verify's exit code for a failing row, and Python's for a crash
TABLE_START = "| Check"  # verify printed its table, so exit code 1 is a failing row
# A checker that crashed is not a finding. Only a line that is the header counts (an exception
# group indents and prefixes it): ruff quotes source lines behind a line number, and a quoted line
# may hold these words.
CRASH = re.compile(
    r"^\s*(?:\+ Exception Group )?Traceback \(most recent call last\):", re.MULTILINE
)


def edited_since_last_stop(payload: dict[str, object]) -> bool:
    """Return whether the post-edit hook left its marker, and remove the marker."""
    marker = edit_marker(payload)
    if marker is None:
        return False
    try:
        marker.unlink()
    except OSError:
        return False
    return True


def main() -> int:
    """Run the hook; it always returns 0 and blocks through its JSON output."""
    project_dir = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path.cwd())
    payload = read_payload(sys.stdin.buffer.read())
    verify = project_dir / "tools" / "verify.py"
    if (
        not edited_since_last_stop(payload)
        or payload.get("stop_hook_active") is True
        or not verify.is_file()
        or find_spec("ruff") is None
    ):
        return 0
    command = [sys.executable, str(verify)]
    for step in FAST_STEPS:
        command += ["--only", step]
    result = run(command, project_dir)
    if (
        result is not None
        and result.returncode == VERIFY_FOUND_PROBLEMS
        and result.stdout.startswith(TABLE_START)
        and not CRASH.search(result.stdout)
    ):
        report = (
            "The fast gates fail, and this session edited files since its last stop. Fix what "
            "this session caused; leave what predates it or belongs to another session, and say "
            f"so.\n{result.stdout}"
        )
        sys.stdout.write(block(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
