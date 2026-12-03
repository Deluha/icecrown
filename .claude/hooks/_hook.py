"""Shared by the Claude Code hooks: reading the payload, running a check, reporting a finding.

A hook reports through JSON on stdout and always exits 0. Its command in ``.claude/settings.json``
ends in ``|| true``: ``uv`` exits 2 on its own errors (an outdated ``uv``, for one), which Claude
Code would read as a blocking finding, so a launcher that fails must not block the session.
"""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

MAX_LINES = 60
TIMEOUT_SECONDS = 45  # under a minute, so the hook gives up before Claude Code cancels it
_UNSAFE = re.compile(r"[^A-Za-z0-9_-]")


def read_payload(raw: bytes) -> dict[str, object]:
    """Return the hook payload, or an empty mapping if it is not a JSON object.

    It takes the bytes of stdin: Claude Code sends UTF-8, whatever the console's code page is.
    """
    try:
        data = json.loads(raw)
    except ValueError:  # not JSON, or not UTF-8
        return {}
    return data if isinstance(data, dict) else {}


def edit_marker(payload: dict[str, object]) -> Path | None:
    """Return the file whose presence says the session edited the project since its last stop.

    The post-edit hook creates it and the Stop hook removes it, so the Stop hook checks only after
    an edit. It lives in the temporary directory and is named after the session; a payload that
    names no session has no marker.
    """
    session = _UNSAFE.sub("", str(payload.get("session_id", "")))
    return Path(tempfile.gettempdir()) / f"icecrown-edited-{session}" if session else None


def run(command: Sequence[str], cwd: Path) -> subprocess.CompletedProcess[str] | None:
    """Run a check and return its result, or None if it could not start or took too long."""
    try:
        return subprocess.run(
            list(command),
            capture_output=True,
            text=True,
            check=False,
            cwd=cwd,
            timeout=TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def capped(text: str) -> str:
    """Return ``text`` in at most ``MAX_LINES`` lines, the last one counting what was left out."""
    lines = text.rstrip().splitlines()
    if len(lines) <= MAX_LINES:
        return "\n".join(lines)
    kept = MAX_LINES - 1
    return "\n".join([*lines[:kept], f"... {len(lines) - kept} more line(s) not shown"])


def block(reason: str) -> str:
    """Return the JSON that asks Claude Code to feed ``reason``, capped, back to the session."""
    return json.dumps({"decision": "block", "reason": capped(reason)})
