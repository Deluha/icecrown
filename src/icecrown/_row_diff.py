"""The row diff: which rows of two tables were added, removed or changed, and in which columns.

Rows are matched by looking up the hash of the key and compared by the hash of the row, and neither
hash leaves this module. Nothing here joins tables with pyarrow: its thread pools made the
interpreter hang at exit.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from functools import reduce
from pathlib import Path
from typing import TYPE_CHECKING

import pyarrow as pa
import pyarrow.compute as pc

from icecrown._canon import settle
from icecrown._errors import OptionError, UnsupportedDataError
from icecrown._findings import Finding, FindingKind, Severity, first_line, render
from icecrown._fingerprint import fingerprint
from icecrown._frozen import read_copy
from icecrown._messages import counted
from icecrown._options import given_options, not_a_float
from icecrown._schema_diff import (
    by_name,
    capture_side,
    comparable_columns,
    options_beside,
    require_reference,
    schema_findings,
)
from icecrown._soul import CaptureOptions, Soul
from icecrown._types import LogicalType
from icecrown._value_diff import (
    ColumnChange,
    Tolerance,
    compare_column,
    declared_tolerances,
    describe,
    require_tolerant,
)

if TYPE_CHECKING:
    import os
    from collections.abc import Callable, Collection, Iterable, Mapping

    import pandas as pd

    from icecrown._soul import Capture

# An old pyarrow cannot select from a view, and joins the chunks of a column to select from it,
# which can pass the 2 GiB that 32-bit offsets reach.
_SELECTABLE = {
    pa.string(): pa.large_string(),
    pa.string_view(): pa.large_string(),
    pa.binary(): pa.large_binary(),
    pa.binary_view(): pa.large_binary(),
}


@dataclass(frozen=True, slots=True, kw_only=True)
class TableDiff:
    """What `diff` found: how the columns of two tables differ, and which rows and values do.

    It is true in a condition when no row differs and no finding is breaking, and its text is a
    short report. Neither the text nor the `repr` holds a key or another cell value; the size of the
    largest move, which the text gives, is derived from two of them.

    A count is None when it is unknown: all of them when the rows were not compared, which a finding
    of the kind `uncompared` then says, and without a key all but `rows_added` and `rows_removed`,
    because a changed row then counts as one removed and one added.

    Attributes:
        findings: Each difference that is not one of a row, and what else there is to know.
        key: The names of the key columns, none without a key.
        rows_before: The number of rows of the first table.
        rows_after: The number of rows of the second table.
        rows_added: How many rows only the second table has.
        rows_removed: How many rows only the first table has.
        rows_changed: How many rows have the same key in both tables and another value, beyond the
            tolerance of its column.
        rows_within_tolerance: How many other rows have the same key and differ only within the
            tolerances. They are no difference.
        columns: What changed in each column with a changed value, in the order of the first table.
            Empty without a key.
        added: The key columns of the added rows, in the order of the second table. None without a
            key or when the rows were not compared, as for the two below.
        removed: The key columns of the removed rows, in the order of the first table.
        changed: The key columns of the changed rows, as the first table has them and in its order.
    """

    findings: tuple[Finding, ...]
    key: tuple[str, ...]
    rows_before: int
    rows_after: int
    rows_added: int | None = None
    rows_removed: int | None = None
    rows_changed: int | None = None
    rows_within_tolerance: int | None = None
    columns: tuple[ColumnChange, ...] = ()
    added: pa.Table | None = field(default=None, repr=False)
    removed: pa.Table | None = field(default=None, repr=False)
    changed: pa.Table | None = field(default=None, repr=False)

    def __bool__(self) -> bool:
        """Return whether no row differs and no finding is breaking."""
        rows_differ = any((self.rows_added, self.rows_removed, self.rows_changed))
        breaks = any(finding.severity is Severity.BREAKING for finding in self.findings)
        return not rows_differ and not breaks

    def __str__(self) -> str:
        """Return the report: the outcome with the counts of rows, the changes, then the findings.

        The ten columns that changed most have a line each, with a count of the rest. Each kind of
        finding names at most ten columns, and at most ten warnings and ten notes follow, with a
        count of the rest. A line or a name of more than 300 characters loses its middle. An
        unprintable character, such as a line break in a column name, is escaped.
        """
        details = row_details(self.columns, self.rows_within_tolerance)
        return render(first_line("diff", table_outcome(self)), self.findings, details)


class UnmatchableKeyError(OptionError):
    """A key that is null or not unique in the data, which `verify` reports instead of raising."""


def table_outcome(found: TableDiff) -> tuple[str, ...]:
    """Return the word for the outcome, then what a report counts, in words."""
    if found:
        return "equal", counted(found.rows_after, "row")
    differ, sizes = row_counts(found)
    return ("different", differ, sizes) if differ else ("different", sizes)


def row_counts(found: TableDiff) -> tuple[str, str]:
    """Return how many rows differ, in words and empty when none does, and the size of each side."""
    # Without a key, a row that seems new may be one that changed.
    added, removed = ("added", "removed") if found.key else ("appeared", "disappeared")
    counts = {added: found.rows_added, removed: found.rows_removed, "changed": found.rows_changed}
    differ = ", ".join(f"{counted(count, 'row')} {verb}" for verb, count in counts.items() if count)
    sizes = f"{counted(found.rows_before, 'row')} before, {counted(found.rows_after, 'row')} after"
    return differ, sizes


def row_details(
    changes: Sequence[ColumnChange],
    within_tolerance: int | None,
    under: Callable[[ColumnChange], Sequence[str]] | None = None,
) -> list[str]:
    """Return the lines of a report on the columns that changed and the rows within tolerance.

    Args:
        changes: What changed in each column.
        within_tolerance: The number of rows within tolerance, or None when it is unknown.
        under: As for `describe`.
    """
    details = describe(changes, under)
    if within_tolerance:
        details.append(f"  within tolerance: {counted(within_tolerance, 'row')}")
    return details


def other_findings(
    findings: Sequence[Finding], changes: Sequence[ColumnChange]
) -> Sequence[Finding]:
    """Return the findings that a report of the changed columns does not say already."""
    if not changes:
        return findings
    return [one for one in findings if one.kind is not FindingKind.CHANGED]


def diff(  # noqa: PLR0913  # the capture options, by keyword
    before: Soul | pa.Table | pd.DataFrame | str | os.PathLike[str],
    after: pa.Table | pd.DataFrame | str | os.PathLike[str],
    *,
    key: str | Sequence[str] | None = None,
    tolerances: Mapping[str, Tolerance] | None = None,
    schema: pa.Schema | None = None,
    rounding: Mapping[str, int] | None = None,
    nan_is_null: bool | None = None,
    index: bool | None = None,
    url_env: str | None = None,
    directory: str | os.PathLike[str] = ".icecrown",
) -> TableDiff:
    """Compare the rows of two tables.

    With a key, the diff tells which rows were added, removed and changed, and which of their values
    changed. Without one it counts the rows that appeared and disappeared. Only columns that both
    sides have with the same logical type take part; the findings name the others.

    Args:
        before: The table to compare with, a reference to it as for `freeze`, or a soul, which
            stands for its frozen copy. With a soul, `after` is captured with its options, so that
            what `verify` calls equal is equal here too.
        after: The table that may have changed, or a reference to it.
        key: The name of the column, or the names of the columns, whose values together identify a
            row. No row may lack one, and no two rows of a side may share them.
        tolerances: How far the values of a column may move, by the name of the column. Only with a
            key, and only for integers, floats, decimals and timestamps. The unrounded values count.
        schema: The Arrow type to convert each named column of both sides to. Like the two options
            below, it is refused beside a soul, which has recorded it.
        rounding: The number of decimal places, from 0 to 15, of each float column to round before
            the comparison.
        nan_is_null: Whether a NaN is a missing value; None means that it is.
        index: Whether the index of a DataFrame is data. None takes what the soul recorded; without
            one, it drops the default index and refuses any other.
        url_env: The name of the environment variable that holds the URL of a database, never the
            URL itself. Only when a side is a reference; None means `ICECROWN_DB_URL`.
        directory: The store folder with the frozen copy of a soul.

    Returns:
        Which rows and columns differ. A difference is a result, not an exception.

    Raises:
        OptionError: If an option is invalid, names a column that neither side has, or is given
            beside a soul that recorded it; if a tolerance is given without a key, for a key column
            or for a type that cannot have it; if a key is null or not unique on a side; if
            `url_env` is given and no side is a reference; or if nothing says whether the index of a
            DataFrame is data.
        DeclaredSchemaError: If a declared type is unsupported.
        SnapshotNameError: If the name of the soul is not one that the store format allows.
        FrozenCopyError: If the soul has no frozen copy in `directory`, or not one that can be
            trusted.
        ConfigError: If a reference is malformed or names no known source, or if a database needs
            an extra or an environment variable that is missing.
        SourceError: If the source that a reference names cannot be read.
        UnsupportedDataError: If a side is none of these, or holds something that cannot be
            fingerprinted.
    """
    if isinstance(after, Soul):
        msg = (
            "The side after is a soul, which holds no rows. Give a table or a reference, and the "
            "soul as the side before, where it stands for its frozen copy."
        )
        raise UnsupportedDataError(msg)
    names = key_names(key)
    limits = declared_tolerances(tolerances, names)
    given = given_options(schema, rounding=rounding, nan_is_null=nan_is_null)
    if isinstance(before, Soul):
        _refuse_recorded(given)
        options = options_beside(before, index=index)
    else:
        options = CaptureOptions(index=index, **given)  # type: ignore[arg-type]  # checked when it runs
    require_reference(url_env, before, after)

    if isinstance(before, Soul):
        # Not the soul of the copy, which can store a column as another type than it arrived as.
        old = replace(read_copy(Path(directory), before), soul=before)
    else:
        old = capture_side(before, options, url_env, rows=True)
    new = capture_side(after, options, url_env, rows=True)
    unfit = {**old.unfit, **new.unfit}
    refuse_unusable(options, names, limits, (old.soul, new.soul), unfit)
    return compare_rows(old, new, names, limits)


def compare_rows(
    old: Capture, new: Capture, key: tuple[str, ...], tolerances: Mapping[str, Tolerance]
) -> TableDiff:
    """Compare the rows of two captures, after `refuse_unusable` has checked the options.

    Args:
        old: The capture to compare with, with its row hashes.
        new: The capture that may have changed, made with the same options and its row hashes.
        key: The names of the key columns, none without a key.
        tolerances: How far the values of a column may move.

    Raises:
        UnmatchableKeyError: If a key is null or not unique on a side.
    """
    was, now, options = old.soul, new.soul, new.soul.options
    unfit = {**old.unfit, **new.unfit}
    comparable = [column.name for column in comparable_columns(was, now, unfit)]
    found = TableDiff(
        findings=tuple(schema_findings(was, now, unfit)),
        key=key,
        rows_before=was.row_count,
        rows_after=now.row_count,
    )
    everything = len(comparable) == len(was.columns) == len(now.columns)
    apart = [name for name in key if name not in comparable]
    if apart or not (comparable or everything):
        return _with_finding(found, FindingKind.UNCOMPARED, detail=_why_uncompared(apart))
    old_rows, new_rows = (
        side.row_hashes if everything else _hashes(side.values.select(comparable), options)
        for side in (old, new)
    )
    if not key:
        return _count_rows(found, old_rows, new_rows, options)
    before_side, after_side = old.values.select(comparable), new.values.select(comparable)
    return _match_rows(found, (before_side, old_rows), (after_side, new_rows), options, tolerances)


def _match_rows(
    found: TableDiff,
    before: tuple[pa.Table, pa.ChunkedArray],
    after: tuple[pa.Table, pa.ChunkedArray],
    options: CaptureOptions,
    tolerances: Mapping[str, Tolerance],
) -> TableDiff:
    """Add the rows and values that differ to a diff.

    Args:
        found: The diff with its key and without rows.
        before: The comparable columns of the first table, and the hashes of its rows.
        after: Those of the second table.
        options: The options that both were captured with.
        tolerances: How far the values of a column may move.
    """
    (old, old_rows), (new, new_rows) = before, after
    old_keys, new_keys = old.select(found.key), new.select(found.key)
    old_hashes = _key_hashes(old_keys, "before", options)
    new_hashes = _key_hashes(new_keys, "after", options)
    # Where the second table has the row of each key of the first one, or null. In one chunk,
    # because an old pyarrow copies a whole column for each chunk of places that it takes from it.
    places = pc.index_in(old_hashes, value_set=new_hashes).combine_chunks()
    is_new = pc.is_null(pc.index_in(new_hashes, value_set=old_hashes))
    # Null for a removed row, which a selection leaves out.
    differs = pc.not_equal(old_rows, new_rows.take(places))
    keys = _select(old_keys, differs)
    partners = pa.chunked_array([places]).filter(differs).combine_chunks()

    columns = []
    beyond = pa.chunked_array([pa.array([False] * keys.num_rows, pa.bool_())])
    # One column at a time, so that the values of only one are held twice.
    for name in old.column_names:
        if name not in found.key and keys.num_rows:
            sides = (
                _selectable(old.column(name)).filter(differs),
                _selectable(new.column(name)).take(partners),
            )
            change, changed = compare_column(name, keys, sides, options, tolerances.get(name))
            if change.count:
                columns.append(change)
                beyond = pc.or_(beyond, changed)

    added = _select(new_keys, is_new)
    removed = _select(old_keys, pc.is_null(places))
    changed = keys.filter(beyond)
    found = replace(
        found,
        rows_added=added.num_rows,
        rows_removed=removed.num_rows,
        rows_changed=changed.num_rows,
        rows_within_tolerance=keys.num_rows - changed.num_rows,
        columns=tuple(columns),
        added=added,
        removed=removed,
        changed=changed,
    )
    if options.row_order and not _is_increasing(pc.drop_null(places)):
        return _with_finding(found, FindingKind.ROWS_REORDERED)
    return found


def _count_rows(
    found: TableDiff, before: pa.ChunkedArray, after: pa.ChunkedArray, options: CaptureOptions
) -> TableDiff:
    """Add how many rows appeared and disappeared to a diff, given the row hashes of each side."""
    old, new = pc.value_counts(before), pc.value_counts(after)
    places = pc.index_in(old.field(0), value_set=new.field(0))
    # A row that one side repeats more often is shared as often as the other has it.
    shared = pc.min_element_wise(old.field(1), new.field(1).take(places), skip_nulls=False)
    count = pc.sum(shared).as_py() or 0
    found = replace(found, rows_added=len(after) - count, rows_removed=len(before) - count)
    if found.rows_added or found.rows_removed:
        return _with_finding(found, FindingKind.UNKEYED, Severity.INFO)
    if options.row_order and not before.equals(after):
        return _with_finding(found, FindingKind.ROWS_REORDERED)
    return found


def _with_finding(
    found: TableDiff,
    kind: FindingKind,
    severity: Severity = Severity.BREAKING,
    detail: str | None = None,
) -> TableDiff:
    """Add a finding about the rows, first, so that no list of columns pushes it out of a report."""
    finding = Finding(kind=kind, severity=severity, detail=detail)
    return replace(found, findings=(finding, *found.findings))


def _why_uncompared(apart: Sequence[str]) -> str | None:
    if not apart:
        return None
    return (
        "the rows were not compared, because these key columns are not on both sides with the "
        f"same type: {', '.join(apart)}"
    )


def _key_hashes(keys: pa.Table, side: str, options: CaptureOptions) -> pa.ChunkedArray:
    """Return the hash of the key of each row.

    Raises:
        UnmatchableKeyError: If a key is null or not unique.
    """
    names = ", ".join(f'"{name}"' for name in keys.column_names)
    # As it is hashed, so that a NaN is missing when the options say so.
    settled = (settle(one, places=None, nan_is_null=options.nan_is_null) for one in keys.columns)
    nulls = pc.sum(reduce(pc.or_, map(pc.is_null, settled))).as_py() or 0
    if nulls:
        msg = (
            f"The key {names} is null in {counted(nulls, 'row')} of the side {side}, and a null "
            "identifies no row. Choose columns without nulls, or leave those rows out."
        )
        raise UnmatchableKeyError(msg)
    hashes = _hashes(keys, options)
    repeated = len(hashes) - pc.count_distinct(hashes).as_py()
    if repeated:
        msg = (
            f"The key {names} is not unique in the side {side}: the number of rows with the key of "
            f"an earlier row is {repeated}. Add a column that tells them apart to the key, or "
            "remove the duplicates."
        )
        raise UnmatchableKeyError(msg)
    return hashes


def _hashes(table: pa.Table, options: CaptureOptions) -> pa.ChunkedArray:
    """Return the hash of each row of some columns of a side."""
    result = fingerprint(
        table,
        rounding=options.rounding,
        row_order=options.row_order,
        column_order=options.column_order,
        nan_is_null=options.nan_is_null,
        column_fingerprints=False,
        keep_row_hashes=True,
    )
    return result.row_hashes


def _select(keys: pa.Table, wanted: pa.ChunkedArray) -> pa.Table:
    """Return the rows of a table where a flag is true, and not false or null."""
    columns = [_selectable(one).filter(wanted) for one in keys.columns]
    return pa.table(columns, names=keys.column_names)


def _selectable(column: pa.ChunkedArray) -> pa.ChunkedArray:
    return column.cast(_SELECTABLE.get(column.type, column.type))


def _is_increasing(places: pa.ChunkedArray) -> bool:
    # Without a pair to compare, `pc.all` would give null.
    if len(places) <= 1:
        return True
    return bool(pc.all(pc.less(places.slice(0, len(places) - 1), places.slice(1))).as_py())


# --- The options --------------------------------------------------------------------------------


def key_names(key: object) -> tuple[str, ...]:
    """Return the names of the key columns, none without a key.

    Raises:
        OptionError: If the key is not a name or a sequence of names, or has none or one twice.
    """
    if key is None:
        return ()
    names = (key,) if isinstance(key, str) else key
    remedy = 'Give the name of a column, or a list of names such as ["region", "id"].'
    if not isinstance(names, Sequence) or not all(isinstance(name, str) for name in names):
        # By its type alone, because a DataFrame would print its cells.
        msg = (
            f"The option key is a {type(key).__name__}, which is not a column name or a sequence "
            f"of them. {remedy}"
        )
        raise OptionError(msg)
    if not names:
        msg = f"The option key names no column. {remedy}"
        raise OptionError(msg)
    if len(set(names)) < len(names):
        msg = "The option key names a column more than once. Name each column once."
        raise OptionError(msg)
    return tuple(names)


def _refuse_recorded(given: Iterable[str]) -> None:
    for option in given:
        msg = (
            f"The option {option} is given with a soul, which has recorded it. Leave the option "
            "out to use the recorded value."
        )
        raise OptionError(msg)


def refuse_unusable(
    options: CaptureOptions,
    key: Sequence[str],
    tolerances: Mapping[str, Tolerance],
    sides: tuple[Soul, Soul],
    unfit: Collection[str],
) -> None:
    """Refuse an option that names a column which neither side has, or one that it cannot apply to.

    What does not fit its declared type, or has another type on one side, is a finding instead.
    """
    was, now = map(by_name, sides)
    named = {
        "schema": options.schema or {},
        "rounding": options.rounding,
        "key": key,
        "tolerances": tolerances,
    }
    for option, names in named.items():
        for name in names:
            if name not in was and name not in now:
                # As a literal, because a name that cannot be written as UTF-8 cannot be printed.
                msg = (
                    f"The option {option} names the column {name!r}, which neither side has. "
                    "Correct the name, or leave it out."
                )
                raise OptionError(msg)
    for name in [*options.rounding, *tolerances]:
        if name in unfit:
            continue
        columns = [side[name] for side in (was, now) if name in side]
        if name in options.rounding and all(one.type != LogicalType.FLOAT.value for one in columns):
            raise not_a_float(columns[0])
        if name in tolerances:
            require_tolerant(name, tolerances[name], columns)
