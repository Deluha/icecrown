"""The adapter for a CSV file: every field read as text, then the declared columns parsed from it.

Nothing guesses a type or a missing value, so no value changes unnoticed. pyarrow's casts from text
accept more than they should, and some give a wrong value: what they may see is decided here first.
"""

from __future__ import annotations

import decimal
import io
from functools import reduce
from typing import TYPE_CHECKING, BinaryIO

import pyarrow as pa
import pyarrow.compute as pc
from pyarrow import csv

from icecrown._errors import SourceError
from icecrown._sources import missing_file
from icecrown._types import LogicalType, logical_type

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from icecrown._sources import Request

_BYTE_ORDER_MARK = b"\xef\xbb\xbf"
_LONGEST_ROW = 16  # MiB: pyarrow reads blocks of this size, and a row has to fit in one
# Without threads, for the reason given in `icecrown._frozen`.
_READ_OPTIONS = csv.ReadOptions(
    use_threads=False, block_size=_LONGEST_ROW * 1024 * 1024, encoding="utf8"
)

_NUMBER = r"[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"
_DAY = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
_CLOCK = r"[0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]+)?)?"
# The texts that denote one value of a type. A type that is not here has no text form.
_FORMS = {
    LogicalType.INTEGER: r"[+-]?[0-9]+",
    LogicalType.FLOAT: rf"{_NUMBER}|[+-]?(?i:inf|infinity)|(?i:nan)",
    LogicalType.BOOLEAN: r"(?i:true|false)",
    LogicalType.DATE: _DAY,
    LogicalType.TIME: _CLOCK,
    LogicalType.TIMESTAMP: rf"{_DAY}(?:[ T]{_CLOCK})?",
    LogicalType.TIMESTAMP_AWARE: rf"{_DAY}[ T]{_CLOCK}(?:Z|[+-][0-9]{{2}}(?::?[0-9]{{2}})?)",
    LogicalType.DECIMAL: _NUMBER,
}


def read(target: Path, request: Request) -> pa.Table:
    """Return the table that a CSV file holds.

    A column that the request declares has its type, with an empty field as a missing value, unless
    a field does not denote exactly one value of the type. Such a column stays text, as every
    column without a declaration does.

    Args:
        target: The path of the file.
        request: Its schema declares the types.

    Raises:
        SourceError: If the file is missing or cannot be read as a CSV file.
    """
    try:
        with target.open("rb") as file:
            table = _read_text(target, file)
    except FileNotFoundError as err:
        raise missing_file(target) from err
    except OSError as err:
        msg = (
            f"{target}: The source cannot be read. The usual cause is a folder or a missing "
            "permission. Check the path."
        )
        raise SourceError(msg) from err
    except (pa.ArrowException, ValueError):
        # Without the cause, because the message of pyarrow can quote a row.
        msg = (
            f"{target}: The source cannot be read as a CSV file. The usual cause is text that is "
            "not UTF-8, a quote that is never closed, a header without a line break after it, or "
            f"a row longer than {_LONGEST_ROW} MiB. Check the path, or write the file again."
        )
        raise SourceError(msg) from None
    for index, name in enumerate(table.column_names):
        if request.schema is not None and name in request.schema:
            parsed = _parse(table.column(index), request.schema[name])
            table = table.set_column(index, name, parsed)
    return table


def _read_text(target: Path, file: BinaryIO) -> pa.Table:
    """Return the table of a file with every column as text."""
    if not file.read(len(_BYTE_ORDER_MARK) + 1).removeprefix(_BYTE_ORDER_MARK):
        msg = f"{target}: The file is empty, without even a header row. Write the file again."
        raise SourceError(msg)
    ragged: list[csv.InvalidRow] = []

    def refuse(row: csv.InvalidRow) -> str:
        ragged.append(row)
        return "error"

    parsing = csv.ParseOptions(
        delimiter=",",
        quote_char='"',
        double_quote=True,
        escape_char=False,
        newlines_in_values=True,
        ignore_empty_lines=False,
        invalid_row_handler=refuse,
    )
    try:
        file.seek(0)
        # pyarrow has no option for the type of every column, so the names have to come first.
        with csv.open_csv(file, read_options=_READ_OPTIONS, parse_options=parsing) as reader:
            names = reader.schema.names
        _refuse_duplicates(target, names)
        converting = csv.ConvertOptions(
            check_utf8=True,
            column_types=dict.fromkeys(names, pa.string()),
            strings_can_be_null=False,
        )

        def parse(source: BinaryIO) -> pa.Table:
            source.seek(0)
            return csv.read_csv(
                source,
                read_options=_READ_OPTIONS,
                parse_options=parsing,
                convert_options=converting,
            )

        table = parse(file)
        if _ends_in_quotes(file, table, parse):
            msg = (
                f"{target}: The file ends inside a quoted value, so the rows after the opening "
                "quote would become a part of that value. The usual cause is a file that was cut "
                "short, or a quote at the start of a value that is not quoted. Close the quote, or "
                "write the file again."
            )
            raise SourceError(msg)
        if len(names) > 1 and _has_empty_row(table):
            # pyarrow makes a blank line a row of empty fields, like a line of commas alone. Only
            # the blank one is gone when it skips empty lines.
            parsing.ignore_empty_lines = True
            if len(parse(file)) < len(table):
                msg = (
                    f"{target}: The file has a blank line, which is a row with one field, and the "
                    f"header has {len(names)}. Remove the line."
                )
                raise SourceError(msg)
    except pa.ArrowInvalid:
        if not ragged:
            raise
        row = ragged[0]
        msg = (
            f"{target}: Row {row.number}, counted with the header, has another number of fields "
            f"({row.actual_columns}) than the header ({row.expected_columns}). The usual cause is "
            "a comma or a quote in a value that is not quoted, a quote that is never closed, or "
            "another delimiter. Correct the row, or write the file again."
        )
        raise SourceError(msg) from None
    return table


def _ends_in_quotes(file: BinaryIO, table: pa.Table, parse: Callable[[BinaryIO], pa.Table]) -> bool:
    """Return whether the last quote of a file is still open, which pyarrow accepts."""
    if not len(table):
        return False  # pyarrow refuses a header with an open quote
    last = table.column(table.num_columns - 1)[-1].as_py()
    # An open value is all that follows its quote. Few other files end like that, so few are read
    # a second time.
    tail = ('"' + last.replace('"', '""')).encode()
    start = file.seek(0, io.SEEK_END) - len(tail)
    if start < 0:
        return False
    file.seek(start)
    if file.read() != tail:
        return False
    # One more quote closes an open value and changes nothing. Anywhere else it is a character more,
    # or starts a value.
    file.seek(0)
    try:
        return bool(parse(io.BytesIO(file.read() + b'"')).equals(table))
    except pa.ArrowInvalid:
        return False


def _refuse_duplicates(target: Path, names: list[str]) -> None:
    for position, name in enumerate(names):
        if name in names[:position]:
            msg = (
                f'{target}: More than one column is named "{name}" in the first row, which has to '
                "hold the names of the columns. Rename the duplicates, or add a header."
            )
            raise SourceError(msg)


def _has_empty_row(table: pa.Table) -> bool:
    empty = reduce(pc.and_, (pc.equal(column, "") for column in table.columns))
    return bool(pc.any(empty).as_py())


def _parse(text: pa.ChunkedArray, declared: pa.DataType) -> pa.ChunkedArray:
    """Return a column of text as its declared type, or as it is if a value does not fit."""
    logical = logical_type("", declared)
    if logical is LogicalType.STRING:
        return text
    present = pc.if_else(pc.equal(text, ""), pa.scalar(None, pa.string()), text)
    if present.null_count == len(present):
        return pa.chunked_array([pa.nulls(len(present), declared)])
    form = _FORMS.get(logical)
    # pyarrow 18 cannot parse a float16, and later versions round twice.
    if form is None or pa.types.is_float16(declared):
        return text
    try:
        _require(pc.match_substring_regex(present, f"^(?:{form})$"))
        return _convert(present, logical, declared)
    except (pa.ArrowInvalid, decimal.DecimalException):
        return text


def _require(fits: pa.ChunkedArray) -> None:
    """Refuse a value that does not fit as pyarrow's casts do, so that `_parse` sees one error."""
    if not pc.all(fits).as_py():
        msg = "A value does not fit"
        raise pa.ArrowInvalid(msg)


def _convert(
    present: pa.ChunkedArray, logical: LogicalType, declared: pa.DataType
) -> pa.ChunkedArray:
    if logical is LogicalType.DECIMAL:
        return _to_decimal(present, declared)
    if logical is LogicalType.TIME:
        moments = pc.binary_join_element_wise("1970-01-01 ", present, "")
        return _to_timestamp(moments, pa.timestamp(declared.unit)).cast(declared)
    if logical in {LogicalType.TIMESTAMP, LogicalType.TIMESTAMP_AWARE}:
        return _to_timestamp(present, declared)
    # pyarrow takes a plus sign for some types of number only.
    parsed = pc.replace_substring_regex(present, r"^\+", "").cast(declared)
    if logical is LogicalType.FLOAT:
        # A number beyond the range of the type becomes an infinity, which its digits do not say.
        written = pc.invert(pc.match_substring_regex(present, "[0-9]"))
        _require(pc.or_(pc.invert(pc.is_inf(parsed)), written))
    return parsed


def _to_decimal(present: pa.ChunkedArray, declared: pa.DataType) -> pa.ChunkedArray:
    """Parse decimals in Python, because pyarrow reads some with many digits as zero."""
    exact = decimal.Context(
        prec=declared.precision, traps=[decimal.InvalidOperation, decimal.Inexact]
    )
    step = decimal.Decimal((0, (1,), -declared.scale))
    values = [
        None if value is None else exact.quantize(exact.create_decimal(value), step)
        for value in present.to_pylist()
    ]
    return pa.chunked_array([pa.array(values, declared)])


def _to_timestamp(present: pa.ChunkedArray, declared: pa.DataType) -> pa.ChunkedArray:
    # pyarrow refuses more digits than the unit has, also when they are zeros.
    shortest = pc.replace_substring_regex(
        present, r"(\.[0-9]*[1-9])0+($|[Z+-])|\.0+($|[Z+-])", r"\1\2\3"
    )
    parsed = shortest.cast(declared)
    # pyarrow 18 wraps a time beyond the range of nanoseconds, where the cast from seconds fails.
    seconds = pc.replace_substring_regex(present, r"\.[0-9]+", "")
    whole = seconds.cast(pa.timestamp("s", declared.tz)).cast(declared)
    _require(pc.greater_equal(parsed, whole))
    return parsed
