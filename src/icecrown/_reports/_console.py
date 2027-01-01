"""The console report: the text of a result, and the values on request."""

from __future__ import annotations

from typing import TYPE_CHECKING

from icecrown._findings import first_line, render
from icecrown._reports._model import summary
from icecrown._reports._values import MOST_MOVES, key_text, shown, shown_keys
from icecrown._row_diff import other_findings, row_details

if TYPE_CHECKING:
    from collections.abc import Sequence

    from icecrown._reports._model import Report
    from icecrown._value_diff import ColumnChange


def as_console(reports: Sequence[Report], *, values: bool) -> str:
    """Return the console form of reports, one after the other, and a summary of more than one.

    Args:
        reports: The reports.
        values: Whether it shows keys and other cell values. Without them, that of one report is the
            text of the result.
    """
    texts = [_text(report, values=values) for report in reports]
    if len(reports) > 1:
        ended = [(report.snapshot or "", report.outcome) for report in reports]
        texts.append(f"{summary(ended, names=True)}.")
    return "\n".join(texts)


def error_line(snapshot: str, exit_code: int) -> str:
    """Return the line for a snapshot that ended in an error, whose message is elsewhere."""
    return first_line(snapshot, (f"error, exit code {exit_code}",))


def _text(report: Report, *, values: bool) -> str:
    if report.error is not None:
        return error_line(report.snapshot or "", report.error.exit_code)

    def moves(change: ColumnChange) -> list[str]:
        return [
            f"    {key_text(report.key, move.key)}: {shown(move.before)} -> {shown(move.after)}"
            for move in change.moves[:MOST_MOVES]
        ]

    verified = report.snapshot if report.check == "verify" else None
    within_tolerance = report.rows.within_tolerance if report.rows else None
    details = row_details(report.columns, within_tolerance, moves if values else None)
    if values:
        # The parts of a key of several columns have the comma between them.
        separator = "; " if len(report.key) > 1 else ", "
        details += [
            f"  {label}: {separator.join([*keys, *rest])}"
            for label, keys, rest in shown_keys(report)
        ]
    findings = other_findings(report.findings, report.columns)
    return render(
        first_line(verified or report.check, (report.outcome, *report.counts)), findings, details
    )
