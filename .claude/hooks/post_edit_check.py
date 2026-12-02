"""PostToolUse hook: lint a Python file right after Claude Code edits it.

Reads the hook payload from stdin. For an edited file inside the project it leaves the marker the
Stop hook looks for; for a ``.py`` file it then runs the ruff installed from ``uv.lock`` in the
project's ``.venv`` on that file and, on a finding, reports the capped, one-line-per-finding output
back to the session. Any other file, an environment that is not synced yet, or a ruff that cannot
run does not block.
"""

from __future__ import annotations

import os
import sys
from contextlib import suppress
from pathlib import Path

from _hook import block, edit_marker, read_payload, run

RUFF_FOUND_PROBLEMS = 1  # ruff's exit code for findings; other codes mean it could not run


def edited_file(payload: dict[str, object], project_dir: Path) -> Path | None:
    """Return the edited file if it exists inside ``project_dir``, else None."""
    tool_input = payload.get("tool_input")
    raw = tool_input.get("file_path") if isinstance(tool_input, dict) else None
    if not isinstance(raw, str):
        return None
    path = Path(raw).resolve()
    if not path.is_file() or not path.is_relative_to(project_dir.resolve()):
        return None
    return path


def locked_ruff(project_dir: Path) -> Path | None:
    """Return the ruff installed from ``uv.lock`` in the project's ``.venv``, if there is one."""
    for relative in (".venv/bin/ruff", ".venv/Scripts/ruff.exe"):
        candidate = project_dir / relative
        if candidate.is_file():
            return candidate
    return None


def main() -> int:
    """Run the hook; it always returns 0 and reports a finding through its JSON output."""
    project_dir = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path.cwd())
    payload = read_payload(sys.stdin.buffer.read())
    path = edited_file(payload, project_dir)
    if path is None:
        return 0
    marker = edit_marker(payload)
    if marker is not None:
        with suppress(OSError):  # without the marker the Stop hook only skips its check
            marker.touch()
    ruff = locked_ruff(project_dir)
    if path.suffix != ".py" or ruff is None:
        return 0
    result = run(
        [str(ruff), "check", "--quiet", "--force-exclude", "--output-format", "concise", str(path)],
        project_dir,
    )
    if result is not None and result.returncode == RUFF_FOUND_PROBLEMS:
        report = f"ruff check found problems in {path.name}:\n{result.stdout}{result.stderr}"
        sys.stdout.write(block(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
