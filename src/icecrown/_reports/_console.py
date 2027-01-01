"""The console report: the text of a result, and the values on request."""

from __future__ import annotations

from typing import TYPE_CHECKING

from icecrown._findings import first_line, render
from icecrown._reports._values import MOST_MOVES, key_text, shown, shown_keys
from icecrown._row_diff import other_findings, row_details

if TYPE_CHECKING:
    from icecrown._reports._model import Report
    from icecrown._value_diff import ColumnChange


def as_console(report: Report, *, values: bool) -> str:
    """Return the console form of a report.

    Args:
        report: The report.
        values: Whether it shows keys and other cell values. Without them it is the text of the
            result.
    """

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
