"""The Markdown report, for a pull request comment or a job summary.

Every text that can come from the data is a code span, in which GitHub looks for no mention, issue
number, link, emoji or HTML. A backslash before such a character would not help: GitHub looks for
mentions after it has removed the backslashes.
"""

from __future__ import annotations

import re
from itertools import count
from typing import TYPE_CHECKING

from icecrown._findings import named_columns, sentences
from icecrown._messages import beyond, bounded, counted
from icecrown._reports._model import summary
from icecrown._reports._values import MOST_MOVES, key_text, readable, shown, shown_keys
from icecrown._row_diff import other_findings
from icecrown._value_diff import largest_move, most_changed

if TYPE_CHECKING:
    from collections.abc import Sequence

    from icecrown._reports._model import Report

# A comment on GitHub holds 65,536 characters, and whoever posts the report may add some.
_LONGEST_REPORT = 60_000
_CUT = f"The report ends here, because it is longer than {_LONGEST_REPORT:,} characters."

_SNAPSHOTS_HEAD = ["| Snapshot | Outcome |", "|---|---|"]
_COLUMNS_HEAD = ["| Column | Rows changed | Largest move |", "|---|---:|---:|"]
_MOVES_HEAD = ["| Column | Key | Before | After |", "|---|---|---|---|"]


def as_markdown(reports: Sequence[Report], *, values: bool) -> str:
    """Return the Markdown form of reports, one after the other, in at most 60,000 characters.

    A summary of more than one comes first, so that the cut of a long report never hides that one
    drifted. With hundreds of snapshots, the table of the summary can lose rows too.

    Args:
        reports: The reports.
        values: Whether it shows keys and other cell values.
    """
    sections = _summary(reports) if len(reports) > 1 else []
    sections += [section for report in reports for section in _sections(report, values=values)]
    text = "\n\n".join("\n".join(section) for section in sections)
    return text if len(text) <= _LONGEST_REPORT else _cut(text)


def _summary(reports: Sequence[Report]) -> list[list[str]]:
    ended = [(report.snapshot or "", report.outcome) for report in reports]
    rows = [f"| {_cell(name)} | {outcome} |" for name, outcome in ended]
    return [[f"### {summary(ended, names=False)}"], [*_SNAPSHOTS_HEAD, *rows]]


def _sections(report: Report, *, values: bool) -> list[list[str]]:
    """Return the lines of each part of a report that has something to say."""
    name = f"{_code(report.snapshot)} " if report.snapshot is not None else ""
    changes = most_changed(report.columns)
    columns = [
        f"| {_cell(change.column)} | {change.count} | {largest_move(change)} |"
        for change in changes
    ]
    columns += [f"| {rest} | | |" for rest in beyond(len(report.columns))]
    moves = [
        f"| {_cell(change.column)} | {_cell(key_text(report.key, move.key))} "
        f"| {_cell(shown(move.before))} | {_cell(shown(move.after))} |"
        for change in (changes if values else ())
        for move in change.moves[:MOST_MOVES]
    ]
    sections = [
        [f"### {name}{report.check}: {report.outcome}"],
        [f"{'. '.join(report.counts)}."] if report.counts else [],
        [f"Exit code {report.error.exit_code}: {_code(report.error.message)}"]
        if report.error
        else [],
        [*_COLUMNS_HEAD, *columns] if columns else [],
        [*_MOVES_HEAD, *moves] if moves else [],
        _bullets(report, values=values),
    ]
    return [section for section in sections if section]


def _bullets(report: Report, *, values: bool) -> list[str]:
    lines = []
    if report.rows and report.rows.within_tolerance:
        lines.append(f"- within tolerance: {counted(report.rows.within_tolerance, 'row')}")
    if values:
        lines += [
            f"- {label}: {', '.join([*map(_code, keys), *rest])}"
            for label, keys, rest in shown_keys(report)
        ]
    findings = other_findings(report.findings, report.columns)
    lines += [
        f"- {label}: {', '.join(bounded(names, _code))}" for label, names in named_columns(findings)
    ]
    for label, texts in sentences(findings):
        lines += [f"- {label}: {text}" for text in bounded(texts, _code)]
    return lines


def _code(text: str) -> str:
    """Return a text as a code span, in which nothing of it is markup."""
    if not text:
        # Two backticks are no code span. Outside of one, this is no name either.
        return "(empty)"
    text = readable(text)
    # Only a run of backticks exactly as long as the fence would end the span. The shortest other
    # length it is, because GitHub knows no fence of more than 80.
    runs = set(re.findall("`+", text))
    fence = next(fence for length in count(1) if (fence := "`" * length) not in runs)
    # A renderer removes a space from both ends, unless there is nothing else, and would take a
    # backtick there for a part of the fence.
    pad = " " if text.strip() and {text[0], text[-1]} & {" ", "`"} else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def _cell(text: str) -> str:
    """Return a text as a code span in a table, where a pipe would end the cell."""
    return _code(text).replace("|", r"\|")


def _cut(text: str) -> str:
    """Return the first lines of a text that is too long, and a last line that says so."""
    end = f"\n\n{_CUT}"
    lines = text[: _LONGEST_REPORT - len(end) + 1].split("\n")[:-1]
    # A table without a row says nothing, and without its second line it is none.
    while not lines[-1] or lines[-1] in (*_SNAPSHOTS_HEAD, *_COLUMNS_HEAD, *_MOVES_HEAD):
        lines.pop()
    return "\n".join(lines) + end
