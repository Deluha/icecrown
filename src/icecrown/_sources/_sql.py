"""The adapter for a database: a table, or the result of a query file, read through SQLAlchemy.

The text of an error of a driver can hold the URL or a cell value. So such an error is dropped
before ours is raised, which then has no cause and no context, and names only its class and code.
"""

from __future__ import annotations

import datetime as dt
import os
import re
import uuid
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pyarrow as pa

from icecrown._errors import (
    ConfigError,
    IcecrownError,
    OptionError,
    SourceError,
    UnsupportedDataError,
)
from icecrown._sources import missing_file
from icecrown._types import convert

try:
    import sqlalchemy as sa
except ModuleNotFoundError as missing:
    _MSG = (
        "SQLAlchemy is not installed, and a database is read through it. Install the extra: "
        'pip install "icecrown[sql]".'
    )
    raise ConfigError(_MSG) from missing

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence

    from icecrown._sources import Request

_DEFAULT_URL_ENV = "ICECROWN_DB_URL"
_BATCH = 10_000  # rows

# What cannot hold a clause of the query: comments and quoted text, also that of PostgreSQL.
_NO_CLAUSE = re.compile(
    r"""
    --[^\n]* | /\*.*?\*/
    | \be'(?:[^'\\]|\\.|'')*' | '(?:[^']|'')*'
    | "(?:[^"]|"")*" | `[^`]*`
    | \$(?P<tag>\w*)\$.*?\$(?P=tag)\$
    """,
    re.DOTALL | re.IGNORECASE | re.VERBOSE,
)
# Square brackets hold a subscript, or a quoted name in some databases, and never a clause.
_CLAUSE = re.compile(r"(?P<open>[(\[])|(?P<close>[)\]])|\border\s+by\b", re.IGNORECASE)

# A Python type, and whether its values have a time zone.
_Kind = tuple[type, bool]


def _to_utc(value: dt.datetime) -> dt.datetime:
    return value.astimezone(dt.UTC)


# The Arrow type of each kind, and what a value goes through first. A Decimal is not here, because
# its Arrow type depends on the values.
_ARROW: dict[_Kind, tuple[pa.DataType, Callable[[Any], object] | None]] = {
    (bool, False): (pa.bool_(), None),
    (int, False): (pa.int64(), None),
    (float, False): (pa.float64(), None),
    (str, False): (pa.string(), None),
    (bytes, False): (pa.binary(), None),
    (bytearray, False): (pa.binary(), bytes),
    (memoryview, False): (pa.binary(), bytes),
    (dt.date, False): (pa.date32(), None),
    (dt.time, False): (pa.time64("us"), None),
    (dt.datetime, False): (pa.timestamp("us"), None),
    (dt.datetime, True): (pa.timestamp("us", "UTC"), _to_utc),
    (dt.timedelta, False): (pa.duration("us"), None),
    (uuid.UUID, False): (pa.string(), str),
}
_DECIMAL: _Kind = (Decimal, False)


def read(target: Path | str, request: Request) -> pa.Table:
    """Return a table of a database, or the result of a query.

    Everything runs in one transaction, which is rolled back.

    Args:
        target: The path of a query file, or the name of a table or view as a string, which may
            have its schema and a dot in front.
        request: It says which environment variable holds the URL, and whether the row order
            counts.

    Raises:
        OptionError: If the row order counts and nothing states one.
        ConfigError: If the environment variable is not set, or its URL cannot be used.
        SourceError: If the query file cannot be read, the table does not exist, the query has no
            result, or the database reports an error.
        UnsupportedDataError: If a column has values of more than one type, or of one that Arrow
            does not have.
    """
    query = _read_query(target) if isinstance(target, Path) else None
    if request.row_order and (query is None or not _states_order(query)):
        found = "a table has no order" if query is None else "the query does not state one"
        msg = (
            f"{target}: The option row_order is set, and {found}. Give a query file with an ORDER "
            "BY outside any parenthesis, or leave the option out."
        )
        raise OptionError(msg)
    variable = request.url_env or _DEFAULT_URL_ENV
    engine = _engine(variable)
    try:
        # Closing the connection rolls back, and without a pool it also disconnects.
        with engine.connect() as connection:
            if connection.dialect.name == "sqlite":
                # Its driver would begin a transaction only before a change of rows.
                connection.exec_driver_sql("BEGIN")
            result = (
                _select_all(connection, str(target))
                if query is None
                else _run(connection, query, target)
            )
            return _to_table(list(result.keys()), result.partitions(_BATCH))
    except IcecrownError:
        raise
    except Exception as err:  # noqa: BLE001  # whatever a driver raises can quote the URL
        reported = _class_and_code(err)
    msg = (
        f"{target}: The database or its driver reported an error ({reported}). Its text is left "
        "out here, because it can hold the URL or a value. Check the URL in the environment "
        f"variable {variable}, and run the query in another client to see the text."
    )
    raise SourceError(msg)


def _read_query(path: Path) -> str:
    try:
        # Not read_text, which would change the line breaks.
        return path.read_bytes().decode("utf-8-sig")
    except FileNotFoundError as err:
        raise missing_file(path) from err
    except (OSError, ValueError) as err:
        msg = (
            f"{path}: The query file cannot be read. The usual cause is a folder, a missing "
            "permission, or text that is not UTF-8. Check the path, or save the file as UTF-8."
        )
        raise SourceError(msg) from err


def _states_order(query: str) -> bool:
    """Whether a query has an ORDER BY that orders its result, and not only a part of it."""
    depth = 0
    for found in _CLAUSE.finditer(_NO_CLAUSE.sub(" ", query)):
        if found["open"]:
            depth += 1
        elif found["close"]:
            depth -= 1
        elif depth == 0:
            return True
    return False


def _engine(variable: str) -> sa.Engine:
    if not os.environ.get(variable):
        msg = (
            f"The environment variable {variable} is not set, and it has to hold the URL of the "
            "database. Set it, or name another variable with url_env."
        )
        raise ConfigError(msg)
    try:
        # The URL is in no variable of ours, which a tool that shows them would print.
        return sa.create_engine(os.environ[variable], poolclass=sa.NullPool)
    except Exception as err:  # noqa: BLE001  # as in `read`
        reported = _class_and_code(err)
    msg = (
        f"The environment variable {variable} holds a URL that SQLAlchemy cannot use ({reported}). "
        "The usual cause is a mistake in the URL, or a database driver that is not installed. "
        "Correct the URL, or install the driver."
    )
    raise ConfigError(msg)


def _class_and_code(err: Exception) -> str:
    """Return the class of an error, and its code if it has one, but nothing of its text."""
    original = getattr(err, "orig", None) or err
    codes = (getattr(original, name, None) for name in ("sqlstate", "pgcode", "sqlite_errorname"))
    return ", ".join([type(original).__name__, *[code for code in codes if code][:1]])


def _select_all(connection: sa.Connection, reference: str) -> sa.CursorResult[Any]:
    schema, _, name = reference.rpartition(".")
    if not sa.inspect(connection).has_table(name, schema=schema or None):
        msg = (
            f'The database has no table or view "{reference}". Correct the name, with its schema '
            'in front if that is not the default one, as in "sql:sales.orders". The name of a '
            "query file ends in .sql."
        )
        raise SourceError(msg)
    everything = sa.select(sa.text("*")).select_from(sa.table(name, schema=schema or None))
    return connection.execute(everything)


def _run(connection: sa.Connection, query: str, path: Path | str) -> sa.CursorResult[Any]:
    # Without parameters a driver leaves % and : alone. SQLAlchemy would cut a column name of
    # SQLite at its last dot.
    result = connection.exec_driver_sql(
        query, execution_options={"no_parameters": True, "sqlite_raw_colnames": True}
    )
    if not result.returns_rows:
        msg = f"{path}: The query has no result to read. Give a file with one SELECT statement."
        raise SourceError(msg)
    return result


def _to_table(names: Sequence[str], batches: Iterable[Sequence[Sequence[object]]]) -> pa.Table:
    """Return the rows of a result as a table whose types follow the values."""
    columns = [_Column(name) for name in names]
    for rows in batches:
        for column, values in zip(columns, zip(*rows, strict=True), strict=True):
            column.append(values)
    return pa.Table.from_arrays([column.finish() for column in columns], names=list(names))


class _Column:
    """A column that grows by one Arrow array for each batch of rows."""

    def __init__(self, name: str) -> None:
        self._name = name
        self._kind: _Kind | None = None
        self._chunks: list[pa.Array] = []
        # The most digits of a decimal before the point, and after it.
        self._whole = self._scale = 0

    def append(self, values: Sequence[object]) -> None:
        """Convert the values of a batch.

        Raises:
            UnsupportedDataError: If Arrow cannot hold them, or not together with those before.
        """
        kinds = _kinds(values)
        if self._kind is not None:
            kinds.add(self._kind)
        if not kinds:
            self._chunks.append(pa.nulls(len(values)))
            return
        if len(kinds) > 1:
            found = ", ".join(sorted(_describe(kind) for kind in kinds))
            raise _refusal(self._name, f"has values of more than one Python type ({found})")
        (self._kind,) = kinds
        if self._kind == _DECIMAL:
            arrow, prepare = self._decimal_type(values), None
        elif self._kind in _ARROW:
            arrow, prepare = _ARROW[self._kind]
        else:
            raise _refusal(
                self._name,
                f"has values of the Python type {_describe(self._kind)}, which is not supported",
            )
        try:
            if prepare is not None:
                values = [None if value is None else prepare(value) for value in values]
            chunk = pa.array(values, arrow)
        except (pa.ArrowInvalid, OverflowError):
            chunk = None  # refused below, because the text of this error can quote the value
        if chunk is None:
            raise _refusal(
                self._name,
                f"has a value of the Python type {_describe(self._kind)} that is beyond the range "
                f"of the Arrow type {arrow}",
            )
        self._chunks.append(chunk)

    def finish(self) -> pa.ChunkedArray:
        """Return the whole column, of the null type if it has no value."""
        if self._kind is None:
            arrow = pa.null()
        elif self._kind == _DECIMAL:
            # A later batch may have needed more digits than an earlier one.
            arrow = self._widest_decimal()
        else:
            arrow, _ = _ARROW[self._kind]
        chunks = [
            chunk
            if chunk.type == arrow
            else convert(self._name, pa.chunked_array([chunk]), arrow, nan_is_null=False).chunk(0)
            for chunk in self._chunks
        ]
        return pa.chunked_array(chunks, type=arrow)

    def _decimal_type(self, values: Sequence[Any]) -> pa.DataType:
        """Return a type for all decimals up to and with these."""
        for value in values:
            if value is None:
                continue
            if not value.is_finite():
                raise _refusal(
                    self._name, "has a decimal that is NaN or infinite, which Arrow lacks"
                )
            self._whole = max(self._whole, value.adjusted() + 1)
            self._scale = max(self._scale, -value.as_tuple().exponent)
        return self._widest_decimal()

    def _widest_decimal(self) -> pa.DataType:
        digits = self._whole + self._scale
        if digits <= pa.decimal128(38).precision:
            return pa.decimal128(38, self._scale)
        if digits <= pa.decimal256(76).precision:
            return pa.decimal256(76, self._scale)
        raise _refusal(self._name, "has decimals that need more than the 76 digits of Arrow")


def _kinds(values: Sequence[object]) -> set[_Kind]:
    """Return the kinds of the values that are not missing."""
    kinds = {(kind, False) for kind in set(map(type, values)) - {type(None)}}
    for kind in (dt.datetime, dt.time):
        if (kind, False) in kinds:
            kinds.remove((kind, False))
            kinds |= {(kind, value.tzinfo is not None) for value in values if type(value) is kind}
    return kinds


def _describe(kind: _Kind) -> str:
    python, zoned = kind
    return f"{python.__qualname__} with a time zone" if zoned else python.__qualname__


def _refusal(name: str, problem: str) -> UnsupportedDataError:
    return UnsupportedDataError(
        f'Column "{name}" {problem}. Cast the column in a query file, for example to text, or '
        "leave it out."
    )
