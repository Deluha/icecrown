"""The gate: freeze the baseline of a table, verify another table against it, or accept that one."""

from __future__ import annotations

from dataclasses import dataclass, fields, replace
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING

from icecrown._errors import FrozenCopyError, OptionError
from icecrown._findings import Finding, FindingKind, Severity, first_line, render, sentence
from icecrown._frozen import delete_copy, read_copy, write_copy
from icecrown._messages import counted
from icecrown._options import declared_types, given_options
from icecrown._row_diff import (
    UnmatchableKeyError,
    compare_rows,
    key_names,
    other_findings,
    refuse_unusable,
    row_counts,
    row_details,
)
from icecrown._schema_diff import by_name, comparable_columns, compare_schemas
from icecrown._soul import CaptureOptions, Soul, capture, require_bool
from icecrown._sources import Request, read_table
from icecrown._store import (
    baseline_path,
    frozen_path,
    read_baseline,
    refuse_existing,
    write_baseline,
)
from icecrown._types import logical_type
from icecrown._value_diff import declared_tolerances

if TYPE_CHECKING:
    import os
    from collections.abc import Collection, Iterable, Mapping, Sequence

    import pandas as pd
    import pyarrow as pa

    from icecrown._row_diff import TableDiff
    from icecrown._soul import Capture
    from icecrown._value_diff import Tolerance

# What a schema diff reports and no fingerprint covers.
_UNCOVERED = {FindingKind.STORAGE, FindingKind.NULLS}
# What `describe_change` says of a content that differs where no column tells.
_UNATTRIBUTED = (
    "without column fingerprints in both baselines, whether and which columns changed is unknown"
)


@dataclass(frozen=True, slots=True, kw_only=True)
class VerifyResult:
    """What `verify` found: whether a table matches its baseline, and what moved if it does not.

    It is true in a condition when the table matches, and its text is a short report. The tuples of
    column names and the notes are derived from the findings. A column is in at most one of the
    tuples of names.

    Attributes:
        matches: Whether every column fits its declared type and the fingerprints are equal, or only
            that of the content differs and no row does beyond the tolerances.
        baseline: The soul that was frozen.
        actual: The soul of the table that was verified.
        findings: Each difference, and what else there is to know, also when the table matches.
        diff: The comparison with the rows of the frozen copy. None when `verify` was given no
            tolerances, when the fingerprints are equal, or when there was no copy or key to
            compare the rows with.
    """

    matches: bool
    baseline: Soul
    actual: Soul
    findings: tuple[Finding, ...]
    diff: TableDiff | None = None

    @property
    def changed_columns(self) -> tuple[str, ...]:
        """The columns whose values changed.

        When the rows were compared, these are the columns with a value that moved beyond its
        tolerance. Otherwise the column fingerprints tell. They cover the number of rows, so this is
        then every column that both have when rows were added or removed.
        """
        return self._columns(FindingKind.CHANGED)

    @property
    def added_columns(self) -> tuple[str, ...]:
        """The columns that only the table has."""
        return self._columns(FindingKind.ADDED)

    @property
    def removed_columns(self) -> tuple[str, ...]:
        """The columns that only the baseline has."""
        return self._columns(FindingKind.REMOVED)

    @property
    def retyped_columns(self) -> tuple[str, ...]:
        """The columns with another logical type than in the baseline."""
        return self._columns(FindingKind.RETYPED)

    @property
    def unfit_columns(self) -> tuple[str, ...]:
        """The columns that do not fit the type the baseline declares for them."""
        return self._columns(FindingKind.UNFIT)

    @property
    def notes(self) -> tuple[str, ...]:
        """What else there is to know, one sentence each, also when the table matches."""
        texts = (sentence(finding) for finding in self.findings)
        return tuple(text for text in texts if text is not None)

    def _columns(self, kind: FindingKind) -> tuple[str, ...]:
        return tuple(
            finding.column
            for finding in self.findings
            if finding.kind is kind and finding.column is not None
        )

    def __bool__(self) -> bool:
        """Return whether the table matches its baseline."""
        return self.matches

    def __str__(self) -> str:
        """Return the report: one line for the outcome, then one for each kind of difference.

        When the rows were compared, the lines about rows and values are those of a `TableDiff`.

        Each kind names at most ten columns, and at most ten notes follow, with a count of the
        rest. A name or a note of more than 300 characters loses its middle. The attributes hold
        everything. An unprintable character, such as a line break in a column name, is escaped.
        """
        first = first_line(self.baseline.name, verify_outcome(self))
        if self.diff is None:
            return render(first, self.findings)
        changes = self.diff.columns
        details = row_details(changes, self.diff.rows_within_tolerance)
        return render(first, other_findings(self.findings, changes), details)


def verify_outcome(result: VerifyResult) -> tuple[str, ...]:
    """Return the word for the outcome, then what a report counts, in words."""
    if result.diff is not None:
        differ, sizes = row_counts(result.diff)
        if differ:
            return "drift", differ, sizes
    count, frozen = result.actual.row_count, result.baseline.row_count
    rows = counted(count, "row")
    if result.matches:
        return "match", rows
    compared = "as in the baseline" if count == frozen else f"{frozen} in the baseline"
    return "drift", f"{rows}, {compared}"


def freeze(  # noqa: PLR0913  # the capture options, by keyword
    table: pa.Table | pd.DataFrame | str | os.PathLike[str],
    name: str,
    *,
    schema: pa.Schema | None = None,
    rounding: Mapping[str, int] | None = None,
    row_order: bool = False,
    column_order: bool = False,
    nan_is_null: bool = True,
    index: bool | None = None,
    column_fingerprints: bool = True,
    frozen_copy: bool = False,
    url_env: str | None = None,
    directory: str | os.PathLike[str] = ".icecrown",
) -> Soul:
    """Freeze a table: record its fingerprints as the baseline of a snapshot.

    Nothing is written when anything is refused. `accept` replaces a baseline that exists.

    Args:
        table: The table to freeze, or a reference to it: the path of a Parquet, CSV or
            SQL query file, relative to the working directory, with `parquet:` or `csv:` in front
            when the suffix is another one; or `sql:` and the name of a database table.
        name: The name of the snapshot, which names its files.
        schema: The Arrow type to convert each named column to before hashing.
        rounding: The number of decimal places, from 0 to 15, of each float column to round.
        row_order: Whether the order of the rows counts.
        column_order: Whether the order of the columns counts.
        nan_is_null: Whether a NaN is a missing value.
        index: Whether the index of a DataFrame is data. None drops the default index and refuses
            any other. It has no effect on an Arrow table or a reference.
        column_fingerprints: Whether to record a fingerprint of each column, without which `verify`
            cannot name the columns that changed.
        frozen_copy: Whether to keep the values as well, in a Parquet file beside the baseline.
        url_env: The name of the environment variable that holds the URL of a database, never the
            URL itself. Only for a reference; None means `ICECROWN_DB_URL`.
        directory: The store folder, which is created if needed.

    Returns:
        The soul that was recorded.

    Raises:
        SnapshotNameError: If the name is not one that the store format allows.
        BaselineExistsError: If the snapshot already has a baseline.
        OptionError: If an option is invalid or does not fit the table.
        ConfigError: If the reference is malformed or names no known source, or if a database needs
            an extra or an environment variable that is missing.
        SourceError: If the source that the reference names cannot be read.
        UnsupportedDataError: If the table holds something that cannot be fingerprinted.
        DeclaredSchemaError: If a declared type is unsupported, or a column does not fit the type
            declared for it.
        FrozenCopyError: If a frozen copy is asked for and cannot hold a column.
    """
    folder = Path(directory)
    refuse_existing(folder, name)
    options = CaptureOptions(
        schema=None if schema is None else declared_types(schema),
        rounding={} if rounding is None else rounding,
        row_order=row_order,
        column_order=column_order,
        nan_is_null=nan_is_null,
        index=index,
    )
    return _record(
        table,
        name,
        options,
        column_fingerprints=column_fingerprints,
        frozen_copy=frozen_copy,
        url_env=url_env,
        folder=folder,
    )


def accept(  # noqa: PLR0913  # the capture options, by keyword
    table: pa.Table | pd.DataFrame | str | os.PathLike[str],
    name: str,
    *,
    schema: pa.Schema | None = None,
    rounding: Mapping[str, int] | None = None,
    row_order: bool | None = None,
    column_order: bool | None = None,
    nan_is_null: bool | None = None,
    index: bool | None = None,
    column_fingerprints: bool | None = None,
    frozen_copy: bool | None = None,
    url_env: str | None = None,
    directory: str | os.PathLike[str] = ".icecrown",
) -> Soul:
    """Accept a table: replace the baseline of a snapshot with one of this table.

    An option that is left out keeps the value of the baseline that is replaced, and one that is
    given replaces it. Nothing is written when anything is refused.

    Args:
        table: The table to accept, or a reference to it, as for `freeze`.
        name: The name of the snapshot.
        schema: As for `freeze`; None for the recorded one, as for each option below. A schema
            without columns clears the recorded one.
        rounding: As for `freeze`. An empty mapping clears the recorded one.
        row_order: As for `freeze`.
        column_order: As for `freeze`.
        nan_is_null: As for `freeze`.
        index: As for `freeze`.
        column_fingerprints: As for `freeze`; None records them if the baseline has them.
        frozen_copy: As for `freeze`; None keeps a copy if the store folder has one.
        url_env: As for `freeze`. A baseline does not record it, so None means `ICECROWN_DB_URL`.
        directory: The store folder.

    Returns:
        The soul that was recorded.

    Raises:
        SnapshotNameError: If the name is not one that the store format allows.
        BaselineNotFoundError: If the snapshot has no baseline.
        BaselineFormatError: If the baseline file cannot be read.
        OptionError: If an option, given or recorded, is invalid or does not fit the table.
        ConfigError: If the reference is malformed or names no known source, or if a database needs
            an extra or an environment variable that is missing.
        SourceError: If the source that the reference names cannot be read.
        UnsupportedDataError: If the table holds something that cannot be fingerprinted.
        DeclaredSchemaError: If a declared type is unsupported, or a column does not fit the type
            declared for it.
        FrozenCopyError: If a frozen copy is kept or asked for and cannot hold a column.
    """
    folder = Path(directory)
    baseline = read_baseline(folder, name)  # first, as a missing one matters more than an option
    return record(
        table,
        name,
        given_options(
            schema,
            rounding=rounding,
            row_order=row_order,
            column_order=column_order,
            nan_is_null=nan_is_null,
            index=index,
        ),
        earlier=baseline,
        column_fingerprints=column_fingerprints,
        frozen_copy=frozen_copy,
        url_env=url_env,
        folder=folder,
    )


def record(  # noqa: PLR0913  # what `accept` and the pytest plugin share, by keyword
    table: pa.Table | pd.DataFrame | str | os.PathLike[str],
    name: str,
    given: Mapping[str, object],
    *,
    earlier: Soul | None,
    key: str | Sequence[str] | None = None,
    tolerances: Mapping[str, Tolerance] | None = None,
    column_fingerprints: bool | None,
    frozen_copy: bool | None,
    url_env: str | None,
    folder: Path,
) -> Soul:
    """Record a table in place of an earlier baseline, as `accept`, or as the first, as `freeze`.

    Args:
        table: The table, or a reference to it.
        name: The name of the snapshot.
        given: The capture options that the caller gave, as `given_options` returns them.
        earlier: The baseline to replace, whose options are kept, or None if there is none.
        key: The key that `verify` will be given. It is checked as there, and not recorded.
        tolerances: The tolerances that `verify` will be given, likewise.
        column_fingerprints: As for `accept`.
        frozen_copy: As for `accept`.
        url_env: As for `accept`.
        folder: The store folder.

    Raises:
        IcecrownError: As `accept` does, and an `OptionError` for a key or tolerances that `verify`
            would refuse.
    """
    names, limits = _key_and_tolerances(key, tolerances)
    options = CaptureOptions() if earlier is None else earlier.options
    if column_fingerprints is None:
        column_fingerprints = earlier is None or has_column_fingerprints(earlier)
    if frozen_copy is None:
        frozen_copy = earlier is not None and frozen_path(folder, name).exists()
    return _record(
        table,
        name,
        replace(options, **given),  # type: ignore[arg-type]  # checked when it runs
        column_fingerprints=column_fingerprints,
        frozen_copy=frozen_copy,
        url_env=url_env,
        folder=folder,
        given=given.keys(),
        key=names,
        tolerances=limits,
    )


def _record(  # noqa: PLR0913  # what `freeze` and `accept` share, by keyword
    table: pa.Table | pd.DataFrame | str | os.PathLike[str],
    name: str,
    options: CaptureOptions,
    *,
    column_fingerprints: bool,
    frozen_copy: bool,
    url_env: str | None,
    folder: Path,
    given: Collection[str] = ("schema", "rounding"),
    key: tuple[str, ...] = (),
    tolerances: Mapping[str, Tolerance] = MappingProxyType({}),
) -> Soul:
    """Capture a table and write its baseline, and its copy if asked, in place of any there.

    `given` names the options that come from the caller and not from the replaced baseline. The key
    and the tolerances are only checked.
    """
    require_bool("column_fingerprints", column_fingerprints)
    require_bool("frozen_copy", frozen_copy)
    request = Request(schema=options.schema, row_order=options.row_order, url_env=url_env)
    arrived = read_table(table, index=options.index, request=request)
    _refuse_absent("schema", options.schema or {}, arrived, recorded="schema" not in given)
    _refuse_absent("rounding", options.rounding, arrived, recorded="rounding" not in given)
    captured = capture(
        arrived,
        name,
        options,
        column_fingerprints=column_fingerprints,
        keep_row_hashes=frozen_copy,
    )
    refuse_unusable(options, key, tolerances, (captured.soul, captured.soul), ())
    # Without an earlier baseline, a copy that was left goes first, so that a `freeze` that cannot
    # delete it writes no baseline and can be run again. The price is that the copy is gone when the
    # baseline then cannot be written.
    replaces = baseline_path(folder, name).exists()
    if not frozen_copy and not replaces:
        delete_copy(folder, name)
    # Otherwise it goes last, because the earlier baseline needs it until the new one is there.
    # So an interruption leaves at most the copy of another baseline. `read_copy` refuses it unless
    # the fingerprints are equal, but a later `accept` that is not told whether to keep a copy finds
    # it and writes a new one in its place.
    if frozen_copy:
        write_copy(folder, captured)
    write_baseline(folder, captured.soul)
    if not frozen_copy and replaces:
        delete_copy(folder, name)
    return captured.soul


def verify(  # noqa: PLR0913  # the capture options, by keyword
    table: pa.Table | pd.DataFrame | str | os.PathLike[str],
    name: str,
    *,
    key: str | Sequence[str] | None = None,
    tolerances: Mapping[str, Tolerance] | None = None,
    schema: pa.Schema | None = None,
    rounding: Mapping[str, int] | None = None,
    row_order: bool | None = None,
    column_order: bool | None = None,
    nan_is_null: bool | None = None,
    index: bool | None = None,
    url_env: str | None = None,
    directory: str | os.PathLike[str] = ".icecrown",
) -> VerifyResult:
    """Compare a table with the baseline of a snapshot.

    The table is captured with the options that were recorded by `freeze`. An option given here has
    to be the recorded one, so that a call which spells its options out cannot disagree unnoticed.

    With tolerances, a table with another content is compared with the rows of the frozen copy, and
    still matches when its values moved only within them. Where that is not possible, such as
    without a copy, it is drift, and a finding gives the reason.

    Args:
        table: The table to verify, or a reference to it, as for `freeze`.
        name: The name of the snapshot.
        key: The name of the column, or the names of the columns, whose values together identify a
            row, as for `diff`. Only with tolerances.
        tolerances: How far the values of a column may move, by the name of the column, as for
            `diff`. Only with a key. A baseline records neither.
        schema: As for `freeze`; None for the recorded one, as for each option below.
        rounding: As for `freeze`.
        row_order: As for `freeze`.
        column_order: As for `freeze`.
        nan_is_null: As for `freeze`.
        index: As for `freeze`. It may also be given when `freeze` was not told.
        url_env: As for `freeze`. A baseline does not record it.
        directory: The store folder.

    Returns:
        Whether the table matches, and what moved. Drift is a result, not an exception.

    Raises:
        SnapshotNameError: If the name is not one that the store format allows.
        BaselineNotFoundError: If the snapshot has no baseline.
        BaselineFormatError: If the baseline file cannot be read.
        OptionError: If an option is invalid or differs from the recorded one; if one of key and
            tolerances is given without the other; if one of them names a column that neither the
            table nor the baseline has; if a tolerance is for a key column or for a type that cannot
            have it; or if nothing says whether the index of a DataFrame is data.
        ConfigError: If the reference is malformed or names no known source, or if a database needs
            an extra or an environment variable that is missing.
        SourceError: If the source that the reference names cannot be read.
        DeclaredSchemaError: If a declared type is unsupported.
        UnsupportedDataError: If the table holds something that cannot be fingerprinted.
    """
    names, limits = _key_and_tolerances(key, tolerances)
    folder = Path(directory)
    baseline = read_baseline(folder, name)
    options = _agreed_options(
        baseline.options,
        given_options(
            schema,
            rounding=rounding,
            row_order=row_order,
            column_order=column_order,
            nan_is_null=nan_is_null,
            index=index,
        ),
    )
    request = Request(schema=options.schema, row_order=options.row_order, url_env=url_env)
    arrived = read_table(table, index=options.index, request=request)
    captured = capture(
        arrived,
        name,
        options,
        column_fingerprints=has_column_fingerprints(baseline),
        keep_row_hashes=bool(limits),
        keep_unfit=True,
    )
    found, unapplied = None, None
    if limits:
        # Also on a day without drift, so that a mistake does not wait for the day with it.
        refuse_unusable(options, names, limits, (baseline, captured.soul), captured.unfit)
        if baseline.content_fingerprint != captured.soul.content_fingerprint:
            found, unapplied = _compare_with_copy(folder, baseline, captured, names, limits)
    return _compare(baseline, captured, arrived.schema, found, unapplied)


def has_column_fingerprints(baseline: Soul) -> bool:
    """Return whether a baseline has the fingerprint of each column."""
    # Without columns the file does not say, and the default of `freeze` applies.
    return not baseline.columns or any(column.fingerprint for column in baseline.columns)


def differing_options(one: CaptureOptions, other: CaptureOptions) -> list[str]:
    """Return the names of the capture options that are not the same."""
    names = (option.name for option in fields(CaptureOptions))
    return [name for name in names if getattr(one, name) != getattr(other, name)]


def describe_change(before: Soul, after: Soul, headline: str) -> str:
    """Return a report of what moved from one baseline of a snapshot to the next.

    It holds no cell value and no hash, and is bounded as the text of a `VerifyResult` is.

    Args:
        before: The baseline that was replaced.
        after: The one in its place.
        headline: The start of the first line.
    """
    if before == after:
        return render(f"{headline} The baseline is the same as before.", ())
    options = differing_options(before.options, after.options)
    findings = _schema_changes(before, after, {})
    uncompared = ""
    if options:
        # The same data has other fingerprints under other options.
        uncompared = "; the values were not compared"
    else:
        findings += [
            # Its own sentence speaks of one baseline, and here there are two.
            replace(one, detail=_UNATTRIBUTED) if one.kind is FindingKind.UNATTRIBUTED else one
            for one in _content_findings(before, after, {})
        ]
    if "nan_is_null" in options:
        # A NaN that only now counts as a null, or no longer does, is no change of the data.
        findings = [one for one in findings if one.kind is not FindingKind.NULLS]
    # Without columns, a baseline does not say.
    recorded = {has_column_fingerprints(soul) for soul in (before, after) if soul.columns}
    if len(recorded) > 1:
        options.append("column_fingerprints")
    if options:
        detail = f"changed options: {', '.join(options)}{uncompared}"
        # Breaking, so that no number of notes about columns pushes it out of the report.
        breaking = Severity.BREAKING
        findings.append(Finding(kind=FindingKind.UNCOMPARED, severity=breaking, detail=detail))
    earlier = f"The earlier baseline had {counted(before.row_count, 'row')}."
    return render(f"{headline} {earlier}", findings)


def _key_and_tolerances(
    key: object, tolerances: object
) -> tuple[tuple[str, ...], dict[str, Tolerance]]:
    """Return the names of the key columns and the tolerances, after a check that both are given."""
    names = key_names(key)
    limits = declared_tolerances(tolerances, names)
    if names and not limits:
        msg = (
            "The option key is given without tolerances, and verify compares rows only to apply "
            "them. Give the option tolerances as well, or leave the key out and compare the rows "
            "with diff."
        )
        raise OptionError(msg)
    return names, limits


def _refuse_absent(option: str, names: Iterable[str], table: pa.Table, *, recorded: bool) -> None:
    origin, remedy = "", "Correct the name, or leave it out."
    if recorded:
        origin = " that the baseline recorded"
        remedy = f"Give the option {option} without that column."
    for name in names:
        if name not in table.column_names:
            # As a literal, because a name that cannot be written as UTF-8 cannot be printed.
            msg = (
                f"The option {option}{origin} names the column {name!r}, which the table does "
                f"not have. {remedy}"
            )
            raise OptionError(msg)


def _agreed_options(recorded: CaptureOptions, given: Mapping[str, object]) -> CaptureOptions:
    """Return the recorded options, after a check that the ones given to `verify` say the same."""
    # Making the options checks the arguments and brings them to the form of the recorded ones.
    options = replace(recorded, **given)  # type: ignore[arg-type]  # checked when it runs
    for option in given:
        now, was = getattr(options, option), getattr(recorded, option)
        if now != was and not (option == "index" and was is None):
            msg = (
                f"The option {option} is {now!r}, and the baseline was frozen with {was!r}. Leave "
                "the argument out to use the recorded value, or replace the baseline with accept."
            )
            raise OptionError(msg)
    return options


def _compare_with_copy(
    folder: Path,
    baseline: Soul,
    captured: Capture,
    key: tuple[str, ...],
    tolerances: Mapping[str, Tolerance],
) -> tuple[TableDiff | None, str | None]:
    """Return what the rows of the frozen copy say, and why the tolerances were not applied if so.

    The data differs from the baseline already, so a copy or a key that cannot be used is part of
    the result and not an exception.
    """
    unapplied = "the tolerances were not applied"
    try:
        # With the soul of the baseline, because the copy can store a column as another type.
        before = replace(read_copy(folder, baseline), soul=baseline)
        found = compare_rows(before, captured, key, tolerances)
    except (FrozenCopyError, UnmatchableKeyError) as err:
        return None, f"{unapplied}. {err}"
    for finding in found.findings:
        if finding.kind is FindingKind.UNCOMPARED:
            return found, (
                f"{unapplied}: {sentence(finding)}. Restore these columns, or choose another key."
            )
    return found, None


def _compare(
    baseline: Soul,
    captured: Capture,
    arrived: pa.Schema,
    found: TableDiff | None,
    unapplied: str | None,
) -> VerifyResult:
    """Return the result: the fingerprints decide, or the rows where the tolerances were applied."""
    actual, unfit = captured.soul, captured.unfit
    same_schema = baseline.schema_fingerprint == actual.schema_fingerprint
    same_content = baseline.content_fingerprint == actual.content_fingerprint
    silent = _UNCOVERED if actual.options.column_order else {*_UNCOVERED, FindingKind.REORDERED}
    schema = [one for one in _schema_changes(baseline, actual, unfit) if one.kind not in silent]
    if found is not None and unapplied is None:
        content = _row_findings(found)
    else:
        content = _content_findings(baseline, actual, unfit)
    missed = []
    if unapplied is not None:
        kind = FindingKind.TOLERANCES_UNAPPLIED
        missed.append(Finding(kind=kind, severity=Severity.BREAKING, detail=unapplied))
    return VerifyResult(
        # A diff only warns of some changes of the schema, so its word on the rows is not enough.
        matches=same_schema and not unfit and (same_content or bool(found)),
        baseline=baseline,
        actual=actual,
        # The tolerances first, so that no number of other notes pushes them out of the report.
        findings=(*missed, *_converted(actual, arrived), *schema, *content),
        diff=found,
    )


def _schema_changes(before: Soul, after: Soul, unfit: Mapping[str, str]) -> list[Finding]:
    """Return what a schema diff finds, with each of its warnings as breaking."""
    return [
        # The gate asks for equality, so what a schema diff only warns of is breaking here.
        replace(finding, severity=Severity.BREAKING)
        if finding.severity is Severity.WARNING
        else finding
        for finding in compare_schemas(before, after, unfit)
    ]


def _row_findings(found: TableDiff) -> list[Finding]:
    """Return what a comparison of rows says of the content, without what it says of the schema."""
    breaking = Severity.BREAKING
    changed = [
        Finding(kind=FindingKind.CHANGED, severity=breaking, column=change.column)
        for change in found.columns
    ]
    return [*changed, *(one for one in found.findings if one.kind is FindingKind.ROWS_REORDERED)]


def _converted(actual: Soul, arrived: pa.Schema) -> list[Finding]:
    """Return the columns that the declared schema made another logical type, in table order."""
    findings = []
    for column, arrow in zip(actual.columns, arrived.types, strict=True):
        incoming = logical_type(column.name, arrow).value
        if incoming != column.type:
            findings.append(
                Finding(
                    kind=FindingKind.CONVERTED,
                    severity=Severity.INFO,
                    column=column.name,
                    before=incoming,
                    after=column.type,
                )
            )
    return findings


def _content_findings(baseline: Soul, actual: Soul, unfit: Mapping[str, str]) -> list[Finding]:
    """Return the columns whose values changed, or what else explains another content."""
    breaking = Severity.BREAKING
    now = by_name(actual)
    fingerprints = {
        column.name: {column.fingerprint, now[column.name].fingerprint}
        for column in comparable_columns(baseline, actual, unfit)
    }
    findings = [
        Finding(kind=FindingKind.CHANGED, severity=breaking, column=name)
        for name, both in fingerprints.items()
        if len(both) > 1 and None not in both
    ]
    if baseline.content_fingerprint == actual.content_fingerprint:
        return findings
    if any(None in both for both in fingerprints.values()):
        findings.append(Finding(kind=FindingKind.UNATTRIBUTED, severity=breaking))
    # An unfit column is left out: its values may have moved, and that is no matter of pairing.
    elif (
        baseline.schema_fingerprint == actual.schema_fingerprint
        and baseline.row_count == actual.row_count
        and not findings
        and not unfit
    ):
        # Only when the order of the rows counts can it be the cause.
        ordered = (
            "the same values, with the rows in another order or paired differently across rows"
        )
        detail = ordered if actual.options.row_order else None
        findings.append(Finding(kind=FindingKind.PAIRED, severity=breaking, detail=detail))
    return findings
