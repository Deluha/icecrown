"""The report model: what every form of a report says of one result."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Literal

from icecrown._gate import VerifyResult, verify_outcome
from icecrown._messages import bounded, counted
from icecrown._row_diff import TableDiff, table_outcome
from icecrown._schema_diff import SchemaDiff, schema_outcome

if TYPE_CHECKING:
    from collections.abc import Sequence

    import pyarrow as pa

    from icecrown._findings import Finding
    from icecrown._value_diff import ColumnChange

Check = Literal["verify", "diff", "schema"]

# The words for how a snapshot ended, in the order of a summary, and whether that names it.
_ENDED = {
    "match": False,
    "drift": True,
    "frozen": False,
    "accepted": False,
    "left as it is": False,
    "error": True,
}


@dataclass(frozen=True, slots=True, kw_only=True)
class ReportedError:
    """Why a snapshot has no result.

    Attributes:
        exit_code: The exit code of the command for that error.
        message: The message, which holds neither a URL nor a cell value.
    """

    exit_code: int
    message: str


@dataclass(frozen=True, slots=True, kw_only=True)
class RowCounts:
    """How many rows there are and how many differ. A count is None when it is unknown.

    Attributes:
        before: The rows of the first side or the baseline.
        after: The rows of the second side or the table.
        added: The rows that only the second side has.
        removed: The rows that only the first side has.
        changed: The rows with the same key and another value, beyond the tolerance of its column.
        within_tolerance: The other rows with the same key that differ.
    """

    before: int
    after: int
    added: int | None = None
    removed: int | None = None
    changed: int | None = None
    within_tolerance: int | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Report:
    """What a report says of one result. Its `repr` holds neither a key nor another cell value.

    Attributes:
        check: What was done.
        snapshot: The name of the snapshot, or None when two references were compared.
        outcome: The word for the outcome.
        passed: Whether the exit code is 0.
        counts: The counts of the headline, in words.
        rows: The counts of rows, or None for a schema.
        key: The names of the key columns that the rows were matched by, none without a key.
        columns: What changed in each column, in the order of the first side.
        added: The keys of the added rows, or None without a key or a comparison of rows, as for
            the two below.
        removed: The keys of the removed rows.
        changed: The keys of the changed rows.
        findings: Each finding of the result.
        error: The error that ended the check, or None when there is a result.
    """

    check: Check
    snapshot: str | None
    outcome: str
    passed: bool
    counts: tuple[str, ...]
    rows: RowCounts | None = None
    key: tuple[str, ...] = ()
    columns: tuple[ColumnChange, ...] = ()
    added: pa.Table | None = field(default=None, repr=False)
    removed: pa.Table | None = field(default=None, repr=False)
    changed: pa.Table | None = field(default=None, repr=False)
    findings: tuple[Finding, ...] = ()
    error: ReportedError | None = None


def error_report(snapshot: str, exit_code: int, message: str) -> Report:
    """Return the report of a verification that ended in an error.

    Args:
        snapshot: The name of the snapshot.
        exit_code: The exit code for the error.
        message: The message, as it is shown to the user.
    """
    return Report(
        check="verify",
        snapshot=snapshot,
        outcome="error",
        passed=False,
        counts=(),
        error=ReportedError(exit_code=int(exit_code), message=message),
    )


def summary(ended: Sequence[tuple[str, str]], *, names: bool) -> str:
    """Return how the snapshots ended, such as `2 snapshots: 1 match, 1 drift (orders)`.

    Args:
        ended: The name of each snapshot and the word for how it ended, one of `_ENDED`.
        names: Whether the snapshots that drifted or ended in an error are named.
    """
    parts = []
    for word, named in _ENDED.items():
        found = [name for name, one in ended if one == word]
        if found:
            which = f" ({', '.join(bounded(found))})" if names and named else ""
            parts.append(f"{len(found)} {word}{which}")
    return f"{counted(len(ended), 'snapshot')}: {', '.join(parts)}"


def report_of(
    result: VerifyResult | TableDiff | SchemaDiff, snapshot: str | None, *, passed: bool
) -> Report:
    """Return the report of a result.

    Args:
        result: What `verify`, `diff` or `diff_schema` found.
        snapshot: The name of the snapshot, or None when two references were compared.
        passed: Whether the exit code is 0, which for a warning the caller decides.
    """
    check: Check
    compared: TableDiff | None = None
    rows: RowCounts | None = None
    if isinstance(result, SchemaDiff):
        check, said = "schema", schema_outcome(result)
    elif isinstance(result, TableDiff):
        check, said, compared = "diff", table_outcome(result), result
    else:
        check, said, compared = "verify", verify_outcome(result), result.diff
        rows = RowCounts(before=result.baseline.row_count, after=result.actual.row_count)
    report = Report(
        check=check,
        snapshot=snapshot,
        outcome=said[0],
        passed=passed,
        counts=said[1:],
        rows=rows,
        findings=result.findings,
    )
    if compared is None:
        return report
    return replace(
        report,
        rows=RowCounts(
            before=compared.rows_before,
            after=compared.rows_after,
            added=compared.rows_added,
            removed=compared.rows_removed,
            changed=compared.rows_changed,
            within_tolerance=compared.rows_within_tolerance,
        ),
        key=compared.key,
        columns=compared.columns,
        added=compared.added,
        removed=compared.removed,
        changed=compared.changed,
    )
