"""The gate: freeze the baseline of a table, verify another table against it, or accept that one."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

import pyarrow as pa

from icecrown._errors import OptionError
from icecrown._frozen import delete_copy, write_copy
from icecrown._messages import bounded, counted, printable
from icecrown._soul import CaptureOptions, Column, Soul, capture, require_bool
from icecrown._sources import Request, read_table
from icecrown._store import (
    baseline_path,
    frozen_path,
    read_baseline,
    refuse_existing,
    write_baseline,
)
from icecrown._types import LogicalType, logical_type

if TYPE_CHECKING:
    import os
    from collections.abc import Collection, Iterable, Mapping

    import pandas as pd

_TIMESTAMPS = {LogicalType.TIMESTAMP.value, LogicalType.TIMESTAMP_AWARE.value}


@dataclass(frozen=True, slots=True, kw_only=True)
class VerifyResult:
    """What `verify` found: whether a table matches its baseline, and what moved if it does not.

    It is true in a condition when the table matches, and its text is a short report. A column is
    in at most one of the tuples of names.

    Attributes:
        matches: Whether the fingerprints are equal and every column fits its declared type.
        baseline: The soul that was frozen.
        actual: The soul of the table that was verified.
        changed_columns: The columns whose values changed. A column fingerprint covers the number
            of rows, so this is every column that both have when rows were added or removed.
        added_columns: The columns that only the table has.
        removed_columns: The columns that only the baseline has.
        retyped_columns: The columns with another logical type than in the baseline.
        unfit_columns: The columns that do not fit the type the baseline declares for them.
        notes: What else there is to know, one sentence each, also when the table matches.
    """

    matches: bool
    baseline: Soul
    actual: Soul
    changed_columns: tuple[str, ...]
    added_columns: tuple[str, ...]
    removed_columns: tuple[str, ...]
    retyped_columns: tuple[str, ...]
    unfit_columns: tuple[str, ...]
    notes: tuple[str, ...]

    def __bool__(self) -> bool:
        """Return whether the table matches its baseline."""
        return self.matches

    def __str__(self) -> str:
        """Return the report: one line for the outcome, then one for each kind of difference.

        Each kind names at most ten columns, and at most ten notes follow, with a count of the
        rest. A name or a note of more than 300 characters loses its middle. The attributes hold
        everything. An unprintable character, such as a line break in a column name, is escaped.
        """
        count, frozen = self.actual.row_count, self.baseline.row_count
        rows = counted(count, "row")
        if self.matches:
            lines = [f"{self.baseline.name}: match. {rows}."]
        else:
            compared = "as in the baseline" if count == frozen else f"{frozen} in the baseline"
            lines = [f"{self.baseline.name}: drift. {rows}, {compared}."]
        was, now = _by_name(self.baseline), _by_name(self.actual)
        found = {
            "changed": self.changed_columns,
            "added": self.added_columns,
            "removed": self.removed_columns,
            "retyped": [
                f"{name} (was {was[name].type}, now {now[name].type})"
                for name in self.retyped_columns
            ],
            "unfit": self.unfit_columns,
        }
        lines += [
            f"  {kind}: {', '.join(bounded(names))}" for kind, names in found.items() if names
        ]
        lines += [f"  note: {note}" for note in bounded(self.notes)]
        # Else a column name could forge a line of the report.
        return "\n".join(printable(line) for line in lines)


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
        schema=None if schema is None else _declared_types(schema),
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
    baseline = read_baseline(folder, name)
    given = _given_options(
        schema,
        rounding=rounding,
        row_order=row_order,
        column_order=column_order,
        nan_is_null=nan_is_null,
        index=index,
    )
    if column_fingerprints is None:
        column_fingerprints = has_column_fingerprints(baseline)
    if frozen_copy is None:
        frozen_copy = frozen_path(folder, name).exists()
    return _record(
        table,
        name,
        replace(baseline.options, **given),  # type: ignore[arg-type]  # checked when it runs
        column_fingerprints=column_fingerprints,
        frozen_copy=frozen_copy,
        url_env=url_env,
        folder=folder,
        given=given.keys(),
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
) -> Soul:
    """Capture a table and write its baseline, and its copy if asked, in place of any there.

    `given` names the options that come from the caller and not from the replaced baseline.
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
    for column in captured.soul.columns:
        if column.name in options.rounding and column.type != LogicalType.FLOAT.value:
            msg = (
                f'The option rounding names the column "{column.name}", which is hashed as '
                f"{column.type}, and only a float can be rounded. Give the option "
                "without that column, or declare the column as a float in the schema."
            )
            raise OptionError(msg)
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

    Args:
        table: The table to verify, or a reference to it, as for `freeze`.
        name: The name of the snapshot.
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
        OptionError: If an option is invalid or differs from the recorded one, or if nothing says
            whether the index of a DataFrame is data.
        ConfigError: If the reference is malformed or names no known source, or if a database needs
            an extra or an environment variable that is missing.
        SourceError: If the source that the reference names cannot be read.
        DeclaredSchemaError: If a declared type is unsupported.
        UnsupportedDataError: If the table holds something that cannot be fingerprinted.
    """
    baseline = read_baseline(Path(directory), name)
    options = _agreed_options(
        baseline.options,
        _given_options(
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
        keep_unfit=True,
    )
    return _compare(baseline, captured.soul, captured.unfit, arrived.schema)


def _given_options(schema: pa.Schema | None, **others: object) -> dict[str, object]:
    """Return the capture options that a caller gave, without those left at None."""
    types = None if schema is None else _declared_types(schema)
    arguments = {"schema": types, **others}
    return {option: value for option, value in arguments.items() if value is not None}


def has_column_fingerprints(baseline: Soul) -> bool:
    """Return whether a baseline has the fingerprint of each column."""
    # Without columns the file does not say, and the default of `freeze` applies.
    return not baseline.columns or any(column.fingerprint for column in baseline.columns)


def _declared_types(schema: pa.Schema) -> dict[str, pa.DataType]:
    if not isinstance(schema, pa.Schema):
        msg = (
            f"The option schema is a {type(schema).__name__}, which is not an Arrow schema. Give a "
            'pyarrow.Schema, such as pyarrow.schema({"id": pyarrow.int64()}).'
        )
        raise OptionError(msg)
    declared = dict(zip(schema.names, schema.types, strict=True))
    if len(declared) < len(schema.names):
        twice = next(name for name in schema.names if schema.names.count(name) > 1)
        msg = (
            f'The option schema names the column "{twice}" more than once, and a column has one '
            "type. Declare it once."
        )
        raise OptionError(msg)
    return declared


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


def _compare(
    baseline: Soul, actual: Soul, unfit: Mapping[str, str], arrived: pa.Schema
) -> VerifyResult:
    was, now = _by_name(baseline), _by_name(actual)
    shared = [name for name in was if name in now]
    retyped = [name for name in shared if name not in unfit and was[name].type != now[name].type]
    comparable = [name for name in shared if name not in unfit and name not in retyped]
    unknown = [name for name in comparable if was[name].fingerprint is None]
    changed = [
        name
        for name in comparable
        if name not in unknown and was[name].fingerprint != now[name].fingerprint
    ]
    same_schema = baseline.schema_fingerprint == actual.schema_fingerprint
    same_content = baseline.content_fingerprint == actual.content_fingerprint
    notes = _column_notes(was, now, unfit, arrived)
    if actual.options.column_order and was.keys() == now.keys() and list(was) != list(now):
        notes.append("the columns are in another order")
    if not same_content and unknown:
        notes.append(
            "the baseline has no column fingerprints, so whether and which columns changed is "
            "unknown"
        )
    # An unfit column is left out: its values may have moved, and that is no matter of pairing.
    elif (
        not same_content
        and same_schema
        and baseline.row_count == actual.row_count
        and not changed
        and not unfit
    ):
        notes.append(
            "the same values, with the rows in another order or paired differently across rows"
            if actual.options.row_order
            else "the same values, paired differently across rows"
        )
    return VerifyResult(
        matches=same_schema and same_content and not unfit,
        baseline=baseline,
        actual=actual,
        changed_columns=tuple(changed),
        added_columns=tuple(name for name in now if name not in was),
        removed_columns=tuple(name for name in was if name not in now),
        retyped_columns=tuple(retyped),
        unfit_columns=tuple(name for name in shared if name in unfit),
        notes=tuple(notes),
    )


def _column_notes(
    was: Mapping[str, Column],
    now: Mapping[str, Column],
    unfit: Mapping[str, str],
    arrived: pa.Schema,
) -> list[str]:
    """Return what there is to say about single columns, in table order."""
    notes = []
    for column, arrow in zip(now.values(), arrived.types, strict=True):
        name = column.name
        if name in unfit:
            # Without its last sentence, the advice to whoever declares the type.
            notes.append(unfit[name].rpartition(". ")[0])
        incoming = logical_type(name, arrow).value
        if incoming != column.type:
            notes.append(f"{name} arrived as {incoming}, and the schema makes it {column.type}")
        before = was.get(name)
        if before is None:
            continue
        if before.time_zone != column.time_zone and {before.type, column.type} <= _TIMESTAMPS:
            old, new = before.time_zone or "none", column.time_zone or "none"
            notes.append(f"{name} time zone was {old}, now {new}")
        if before.scale != column.scale and before.type == column.type:
            old, new = (
                "none" if scale is None else str(scale) for scale in (before.scale, column.scale)
            )
            notes.append(f"{name} decimal scale was {old}, now {new}")
    return notes


def _by_name(soul: Soul) -> dict[str, Column]:
    return {column.name: column for column in soul.columns}
