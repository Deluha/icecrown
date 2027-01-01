"""The Lich King: every declared snapshot runs as one, with one report and one exit code."""

from __future__ import annotations

from typing import TYPE_CHECKING

from icecrown._command import GATE, ExitCode, Outcome, explain
from icecrown._config import load_config
from icecrown._errors import ConfigError
from icecrown._reports import error_line, error_report, summary
from icecrown._store import baseline_path

if TYPE_CHECKING:
    from pathlib import Path

    from icecrown._config import Config, Snapshot

# The word of a summary for a snapshot that a command without a report has done.
_DONE = {"freeze": "frozen", "accept": "accepted"}


def run_suite(command: str, path: Path) -> Outcome:
    """Freeze, verify or accept every declared snapshot, in the order of the file.

    An error of one snapshot stops none of the others. `freeze` leaves one with a baseline as it is.

    Args:
        command: One of `GATE`.
        path: The path of the configuration file.

    Returns:
        What each snapshot gave, with the highest of their exit codes.

    Raises:
        ConfigError: If the file is not valid or declares no snapshot. Nothing has run then.
    """
    config = load_config(path)
    if not config.snapshots:
        msg = (
            f"{path} declares no snapshots, so there is nothing to {command}. This is an error, "
            "because a check of nothing would always pass. Declare each snapshot with two lines, "
            'such as [snapshots.orders] and source = "orders.parquet", or give the path of another '
            "file with --config."
        )
        raise ConfigError(msg)
    ended, outcomes = [], []
    for snapshot in config.snapshots:
        word, outcome = _run(command, config, snapshot)
        ended.append((snapshot.name, word))
        outcomes.append(outcome)
    lines = [line for outcome in outcomes for line in outcome.lines]
    if command in _DONE and len(outcomes) > 1:
        lines.append(f"{summary(ended, names=True)}.")
    return Outcome(
        max(outcome.code for outcome in outcomes),
        reports=tuple(report for outcome in outcomes for report in outcome.reports),
        lines=tuple(lines),
        errors=tuple(error for outcome in outcomes for error in outcome.errors),
    )


def _run(command: str, config: Config, snapshot: Snapshot) -> tuple[str, Outcome]:
    """Return the word of a summary for how a snapshot ended, and its outcome."""
    name = snapshot.name
    try:
        if command == "freeze" and baseline_path(config.directory, name).exists():
            line = f"{name}: left as it is, because it has a baseline."
            return "left as it is", Outcome(ExitCode.MATCH, lines=(line,))
        return _DONE.get(command, ""), GATE[command](config, snapshot)
    except Exception as err:  # noqa: BLE001  # the others still run, also after a bug
        # As text at once, because an error holds the frames that it came through, and their data.
        code, message = explain(err)
    errors = (f"{name}: {message}",)
    if command in _DONE:
        return "error", Outcome(code, lines=(error_line(name, code),), errors=errors)
    return "error", Outcome(code, reports=(error_report(name, code, message),), errors=errors)
