"""Shared by the Claude Code hooks: how a hook reports a finding back to the session.

A hook reports through JSON on stdout and always exits 0. Its command in ``.claude/settings.json``
ends in ``|| true``, so a launcher that cannot start (a missing or outdated ``uv`` exits 2, which
Claude Code would read as a blocking error) never blocks the session.
"""

from __future__ import annotations

import json
import sys

MAX_LINES = 60


def capped(text: str, limit: int = MAX_LINES) -> str:
    """Return ``text`` cut to ``limit`` lines, with a count of the lines left out."""
    lines = text.rstrip().splitlines()
    if len(lines) <= limit:
        return "\n".join(lines)
    return "\n".join([*lines[:limit], f"... {len(lines) - limit} more line(s) not shown"])


def block(reason: str) -> None:
    """Ask Claude Code to feed ``reason``, capped, back to the session."""
    sys.stdout.write(json.dumps({"decision": "block", "reason": capped(reason)}))
