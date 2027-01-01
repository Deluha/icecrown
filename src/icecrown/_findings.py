"""Findings: what a comparison found, in one form for every report, and their console rendering."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

from icecrown._messages import bounded, printable

if TYPE_CHECKING:
    from collections.abc import Sequence


class Severity(StrEnum):
    """How much a finding matters.

    Attributes:
        BREAKING: The two sides do not agree.
        WARNING: A difference that is allowed, and that may not be intended.
        INFO: Worth knowing, and no reason to stop.
    """

    BREAKING = "breaking"
    WARNING = "warning"
    INFO = "info"


class FindingKind(StrEnum):
    """What a finding says.

    Attributes:
        CHANGED: The values of a column changed.
        ADDED: Only the new side has the column.
        REMOVED: Only the old side has the column.
        RETYPED: The column has another logical type.
        UNFIT: The column does not fit the type declared for it.
        REORDERED: The columns that both sides have are in another order.
        PAIRED: The columns hold the same values, paired differently across rows.
        UNATTRIBUTED: The content differs, and without column fingerprints in the baseline
            nothing says in which columns.
        CONVERTED: The column arrived as one logical type, and the declared schema makes it another.
        TIME_ZONE: The column has another time zone.
        SCALE: The column has another decimal scale.
        STORAGE: The column has the same logical type, and is stored as another Arrow type.
        NULLS: The column holds nulls on one side only.
        UNCOMPARED: The rows were not compared, because the columns that this needs differ.
        ROWS_REORDERED: The rows that both sides have are in another order.
        UNKEYED: Rows differ, and without a key they are only counted.
        TOLERANCES_UNAPPLIED: The content differs, and the rows could not be compared to apply the
            tolerances.
    """

    CHANGED = "changed"
    ADDED = "added"
    REMOVED = "removed"
    RETYPED = "retyped"
    UNFIT = "unfit"
    REORDERED = "reordered"
    PAIRED = "paired"
    UNATTRIBUTED = "unattributed"
    CONVERTED = "converted"
    TIME_ZONE = "time_zone"
    SCALE = "scale"
    STORAGE = "storage"
    NULLS = "nulls"
    UNCOMPARED = "uncompared"
    ROWS_REORDERED = "rows_reordered"
    UNKEYED = "unkeyed"
    TOLERANCES_UNAPPLIED = "tolerances_unapplied"


@dataclass(frozen=True, slots=True, kw_only=True)
class Finding:
    """One thing that a comparison found. It never holds a cell value or a hash.

    Attributes:
        kind: What it says.
        severity: How much it matters.
        column: The column it is about, or None for the whole table.
        before: What was there before, such as a logical type, or None if there is nothing to name.
        after: What is there now, in the same form.
        detail: A sentence for what the other fields cannot say, such as why a column does not fit
            its declared type.
    """

    kind: FindingKind
    severity: Severity
    column: str | None = None
    before: str | None = None
    after: str | None = None
    detail: str | None = None


# The kinds that a report gathers in one line of column names, in the order of these lines.
_COLUMN_KINDS = (
    FindingKind.CHANGED,
    FindingKind.ADDED,
    FindingKind.REMOVED,
    FindingKind.RETYPED,
    FindingKind.UNFIT,
)

# The sentence of each kind that such a line does not cover, for a finding without a detail.
_SENTENCES = {
    FindingKind.REORDERED: "the columns are in another order",
    FindingKind.PAIRED: "the same values, paired differently across rows",
    FindingKind.UNATTRIBUTED: (
        "the baseline has no column fingerprints, so whether and which columns changed is unknown"
    ),
    FindingKind.CONVERTED: "{0.column} arrived as {0.before}, and the schema makes it {0.after}",
    FindingKind.TIME_ZONE: "{0.column} time zone was {0.before}, now {0.after}",
    FindingKind.SCALE: "{0.column} decimal scale was {0.before}, now {0.after}",
    FindingKind.STORAGE: "{0.column} storage was {0.before}, now {0.after}",
    FindingKind.UNCOMPARED: (
        "the rows were not compared, because no column is on both sides with the same type"
    ),
    FindingKind.ROWS_REORDERED: "the rows are in another order",
    FindingKind.UNKEYED: "without a key, rows are only counted; a key tells which rows changed",
}


def sentence(finding: Finding) -> str | None:
    """Return what a finding says in words, or None if the line of its kind says it all."""
    if finding.detail is not None:
        return finding.detail
    if finding.kind is FindingKind.NULLS:
        gained = finding.before == "none"
        said = "holds nulls now, and held none" if gained else "held nulls, and holds none now"
        return f"{finding.column} {said}"
    template = _SENTENCES.get(finding.kind)
    return None if template is None else template.format(finding)


def first_line(title: str, said: Sequence[str]) -> str:
    """Return the first line of a report: what was compared, the outcome, and the counts."""
    return f"{title}: {'. '.join(said)}."


def named_columns(findings: Sequence[Finding]) -> list[tuple[str, list[str]]]:
    """Return the columns that a report only names, each group with its label."""
    groups = []
    for kind in _COLUMN_KINDS:
        for severity, mark in ((Severity.BREAKING, ""), (Severity.WARNING, " (warning)")):
            names = [
                _named(one) for one in findings if (one.kind, one.severity) == (kind, severity)
            ]
            if names:
                groups.append((f"{kind}{mark}", names))
    return groups


def sentences(findings: Sequence[Finding]) -> list[tuple[str, list[str]]]:
    """Return the sentences of a report, the warnings and then the notes, with their labels.

    The notes of breaking findings come first, so that information never pushes them out of the ten
    that a report holds.
    """
    said = [(one.severity, text) for one in findings if (text := sentence(one)) is not None]
    warnings = [text for severity, text in said if severity is Severity.WARNING]
    notes = [text for severity, text in said if severity is Severity.BREAKING]
    notes += [text for severity, text in said if severity is Severity.INFO]
    return [("warning", warnings), ("note", notes)]


def render(headline: str, findings: Sequence[Finding], details: Sequence[str] = ()) -> str:
    """Return a report: the headline, a line for each kind of column finding, then the sentences.

    The details are lines that the caller has bounded, and follow the headline.

    A line names at most ten columns, and at most ten warnings and ten notes follow, each with a
    count of the rest. A name or a sentence of more than 300 characters loses its middle. An
    unprintable character, such as a line break in a column name, is escaped.
    """
    lines = [headline, *details]
    lines += [f"  {label}: {', '.join(bounded(names))}" for label, names in named_columns(findings)]
    for label, texts in sentences(findings):
        lines += [f"  {label}: {text}" for text in bounded(texts)]
    # Else a column name could forge a line of the report.
    return "\n".join(printable(line) for line in lines)


def _named(finding: Finding) -> str:
    """Return the name of the column of a finding, with its types if they are the difference."""
    if finding.kind is FindingKind.RETYPED:
        return f"{finding.column} (was {finding.before}, now {finding.after})"
    return str(finding.column)
