"""The schema diff: how the columns of two tables differ, apart from their values."""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from functools import partial
from typing import TYPE_CHECKING

from icecrown._findings import Finding, FindingKind, Severity, first_line, render
from icecrown._messages import counted
from icecrown._soul import Capture, CaptureOptions, Column, Soul, capture
from icecrown._sources import (
    Request,
    read_table,
    require_variable_name,
    url_env_without_reference,
)
from icecrown._types import LogicalType

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

    import pandas as pd
    import pyarrow as pa

_TIMESTAMPS = {LogicalType.TIMESTAMP.value, LogicalType.TIMESTAMP_AWARE.value}
# What the headline calls the findings of each severity, in its order.
_NOUNS = {
    Severity.BREAKING: "breaking change",
    Severity.WARNING: "warning",
    Severity.INFO: "note",
}


@dataclass(frozen=True, slots=True, kw_only=True)
class SchemaDiff:
    """What `diff_schema` found: how the columns of two tables differ, apart from their values.

    It is true in a condition when no finding is breaking, and its text is a short report.

    Attributes:
        findings: Each difference.
    """

    findings: tuple[Finding, ...]

    def __bool__(self) -> bool:
        """Return whether the second schema is compatible with the first."""
        return all(finding.severity is not Severity.BREAKING for finding in self.findings)

    def __str__(self) -> str:
        """Return the report: the outcome with a count of each severity, then the differences.

        Each kind names at most ten columns, and at most ten warnings and ten notes follow, with a
        count of the rest. A name or a sentence of more than 300 characters loses its middle. An
        unprintable character, such as a line break in a column name, is escaped.
        """
        return render(first_line("schema", schema_outcome(self)), self.findings)


def schema_outcome(found: SchemaDiff) -> tuple[str, ...]:
    """Return the word for the outcome, then what a report counts, in words."""
    if not found.findings:
        return ("equal",)
    severities = [finding.severity for finding in found.findings]
    counts = ", ".join(
        counted(severities.count(severity), noun)
        for severity, noun in _NOUNS.items()
        if severity in severities
    )
    return "compatible" if found else "breaking", counts


def diff_schema(
    before: Soul | pa.Table | pd.DataFrame | str | os.PathLike[str],
    after: Soul | pa.Table | pd.DataFrame | str | os.PathLike[str],
    *,
    index: bool | None = None,
    url_env: str | None = None,
) -> SchemaDiff:
    """Compare the schemas of two tables.

    Each side is a table, a reference to one as for `freeze`, or a soul, such as the one that
    `freeze` returned. A table beside a soul is captured with the options of that soul, so that both
    have the same declared types. Two tables are captured with the default options.

    Args:
        before: The side to compare with.
        after: The side that may have changed.
        index: Whether the index of a DataFrame is data. None takes what the soul on the other side
            recorded; without that, it drops the default index and refuses any other.
        url_env: The name of the environment variable that holds the URL of a database, never the
            URL itself. Only when a side is a reference; None means `ICECROWN_DB_URL`.

    Returns:
        How the columns differ. A breaking change is a result, not an exception.

    Raises:
        OptionError: If an option is invalid, if `url_env` is given and no side is a reference, or
            if nothing says whether the index of a DataFrame is data.
        ConfigError: If a reference is malformed or names no known source, or if a database needs
            an extra or an environment variable that is missing.
        SourceError: If the source that a reference names cannot be read.
        UnsupportedDataError: If a side is none of these, or holds something that cannot be
            fingerprinted.
    """
    # First, so that an option is checked also where neither side has a use for it.
    default = CaptureOptions(index=index)
    require_reference(url_env, before, after)
    was, old_misfits = _soul_of(before, after, default, url_env)
    now, new_misfits = _soul_of(after, before, default, url_env)
    unfit = {**old_misfits, **new_misfits}
    return SchemaDiff(findings=tuple(schema_findings(was, now, unfit)))


def _soul_of(
    side: Soul | pa.Table | pd.DataFrame | str | os.PathLike[str],
    other: object,
    default: CaptureOptions,
    url_env: str | None,
) -> tuple[Soul, Mapping[str, str]]:
    """Return the soul of a side, and why each column that does not fit its type does not."""
    if isinstance(side, Soul):
        return side, {}
    options = options_beside(other, index=default.index) if isinstance(other, Soul) else default
    captured = capture_side(side, options, url_env, rows=False)
    return captured.soul, captured.unfit


def require_reference(url_env: str | None, *sides: object) -> None:
    """Refuse a `url_env` that is not the name of a variable, or that no side has a use for.

    Raises:
        OptionError: If it is given and invalid, or if no side is a reference.
    """
    if url_env is not None:
        require_variable_name(url_env)
        if not any(isinstance(side, (str, os.PathLike)) for side in sides):
            raise url_env_without_reference()


def options_beside(soul: Soul, *, index: bool | None) -> CaptureOptions:
    """Return the options to capture a table with that is compared with a soul.

    Args:
        soul: The soul, whose options these are.
        index: Whether the index of a DataFrame is data, or None for what the soul recorded.
    """
    return replace(soul.options, index=soul.options.index if index is None else index)


def capture_side(
    side: pa.Table | pd.DataFrame | str | os.PathLike[str],
    options: CaptureOptions,
    url_env: str | None,
    *,
    rows: bool,
) -> Capture:
    """Read and capture one side of a comparison, also where a column does not fit its type.

    Args:
        side: The table, or a reference to it.
        options: The capture options.
        url_env: As for `diff_schema`. A side that is not a reference has no use for it.
        rows: Whether the rows are compared too, so that their hashes are kept.
    """
    request = Request(
        schema=options.schema,
        # The order of the rows is no matter of the schema, and a database table has none.
        row_order=rows and options.row_order,
        url_env=url_env if isinstance(side, (str, os.PathLike)) else None,
    )
    arrived = read_table(side, index=options.index, request=request)
    return capture(
        arrived,
        "diff",
        options,
        column_fingerprints=False,
        keep_row_hashes=rows,
        keep_unfit=True,
    )


def schema_findings(before: Soul, after: Soul, unfit: Mapping[str, str]) -> list[Finding]:
    """Return all that a schema diff finds, the unfit columns that only one side has included.

    Args:
        before: The soul to compare with.
        after: The soul that may have changed.
        unfit: Why each column that does not fit its declared type does not, by its name.
    """
    return [*compare_schemas(before, after, unfit), *_unfit_on_one_side(before, after, unfit)]


def _unfit_on_one_side(before: Soul, after: Soul, unfit: Mapping[str, str]) -> list[Finding]:
    """Return the unfit columns that only one side has, which no comparison of two reaches.

    A soul can declare a type for a column that it lacks: that of a table which lost the column.
    """
    was, now = by_name(before), by_name(after)
    return [
        Finding(
            kind=FindingKind.UNFIT,
            severity=Severity.BREAKING,
            column=name,
            before=was[name].type if name in was else None,
            after=now[name].type if name in now else None,
            detail=_reason(misfit),
        )
        for name, misfit in unfit.items()
        if name not in was or name not in now
    ]


def compare_schemas(before: Soul, after: Soul, unfit: Mapping[str, str]) -> list[Finding]:
    """Return how the columns of two souls differ, with the severities of a schema diff.

    Args:
        before: The soul to compare with.
        after: The soul that may have changed.
        unfit: Why each column that does not fit its declared type does not, by its name.
    """
    was, now = by_name(before), by_name(after)
    findings = []
    for name, column in was.items():
        if name in now:
            findings += _compare_columns(column, now[name], unfit.get(name))
        else:
            findings.append(
                Finding(
                    kind=FindingKind.REMOVED,
                    severity=Severity.BREAKING,
                    column=name,
                    before=column.type,
                )
            )
    findings += [
        Finding(kind=FindingKind.ADDED, severity=Severity.WARNING, column=name, after=column.type)
        for name, column in now.items()
        if name not in was
    ]
    if [name for name in was if name in now] != [name for name in now if name in was]:
        findings.append(Finding(kind=FindingKind.REORDERED, severity=Severity.WARNING))
    return findings


def _compare_columns(was: Column, now: Column, misfit: str | None) -> list[Finding]:
    """Return how a column that two souls have differs, apart from its values."""
    findings = []
    typed = partial(Finding, column=was.name, before=was.type, after=now.type)
    noted = partial(Finding, column=was.name, severity=Severity.INFO)
    if misfit is not None:
        findings.append(
            typed(kind=FindingKind.UNFIT, severity=Severity.BREAKING, detail=_reason(misfit))
        )
    elif was.type != now.type:
        findings.append(typed(kind=FindingKind.RETYPED, severity=Severity.BREAKING))
    elif was.storage != now.storage:
        findings.append(noted(kind=FindingKind.STORAGE, before=was.storage, after=now.storage))
    if was.time_zone != now.time_zone and {was.type, now.type} <= _TIMESTAMPS:
        old, new = was.time_zone or "none", now.time_zone or "none"
        findings.append(noted(kind=FindingKind.TIME_ZONE, before=old, after=new))
    if was.scale != now.scale and was.type == now.type:
        old, new = ("none" if scale is None else str(scale) for scale in (was.scale, now.scale))
        findings.append(noted(kind=FindingKind.SCALE, before=old, after=new))
    if was.has_nulls != now.has_nulls:
        old, new = ("some" if nulls else "none" for nulls in (was.has_nulls, now.has_nulls))
        findings.append(noted(kind=FindingKind.NULLS, before=old, after=new))
    return findings


def _reason(misfit: str) -> str:
    # Without its last sentence, the advice to whoever declares the type.
    return misfit.rpartition(". ")[0]


def comparable_columns(before: Soul, after: Soul, unfit: Collection[str]) -> list[Column]:
    """Return the columns of the first soul whose values can be compared with the second.

    An unfit or retyped column is reported as that, whatever its values did.
    """
    now = by_name(after)
    return [
        column
        for column in before.columns
        if column.name in now and column.name not in unfit and column.type == now[column.name].type
    ]


def by_name(soul: Soul) -> dict[str, Column]:
    """Return the columns of a soul by their names, in table order."""
    return {column.name: column for column in soul.columns}
