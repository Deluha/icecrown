"""The adapter for a CSV file: every field read as text, then the declared columns parsed from it.

Nothing guesses a type or a missing value, so no value changes unnoticed. pyarrow's casts from text
accept more than they should, and some give a wrong value: what they may see is decided here first.
"""

from __future__ import annotations

import decimal
import re
from functools import reduce
from typing import TYPE_CHECKING, BinaryIO

import pyarrow as pa
import pyarrow.compute as pc
from pyarrow import csv

from icecrown._errors import SourceError
from icecrown._sources import missing_file
from icecrown._types import LogicalType, logical_type

if TYPE_CHECKING:
    from pathlib import Path

    from icecrown._sources import Request

_BYTE_ORDER_MARK = b"\xef\xbb\xbf"
_MIB = 1024 * 1024
_BLOCK = 16 * _MIB  # how much of a file is read at a time
_LONGEST_ROW = 16 * _MIB  # so that a quote that is never closed does not collect the whole file

# pyarrow accepts text after a closing quote, and a quote that is still open at the end, and changes
# the value. This matches up to the first such quote, and its group is the last line break outside
# quotes. A quote inside a value without quotes is only a character.
#
# Every repetition is possessive, so a match takes one pass and little memory. The line breaks have
# to be the last alternative: before 3.11.5, Python loses the end of a possessive group whose last
# attempt fails late, and this alternative fails at once.
_QUOTED = rb'"[^"]*+(?:""[^"]*+)*+"'
_WELL_QUOTED = re.compile(
    rb"(?:" + _QUOTED + rb'(?![^,\r\n])|[^",\r\n][^,\r\n]*+|,|(\n|\r\n?+))*+',
)
_TEXT_AFTER_QUOTE = re.compile(_QUOTED + rb"[^,\r\n]")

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
            "not UTF-8, or a header without a line break after it. Check the path, or write the "
            "file again."
        )
        raise SourceError(msg) from None
    for index, name in enumerate(table.column_names):
        if request.schema is not None and name in request.schema:
            parsed = _parse(table.column(index), request.schema[name])
            table = table.set_column(index, name, parsed)
    return table


def _read_text(target: Path, file: BinaryIO) -> pa.Table:
    """Return the table of a file with every column as text.

    pyarrow gets one piece of whole rows after another. When it divides a file itself, it drops the
    line feed of a CRLF that lies across two of its blocks, also inside a quoted value.
    """
    block = file.read(_BLOCK).removeprefix(_BYTE_ORDER_MARK)
    if not block:
        msg = f"{target}: The file is empty, without even a header row. Write the file again."
        raise SourceError(msg)
    following = file.read(_BLOCK)
    tables: list[pa.Table] = []
    count = 0  # of the rows before the block, with the header
    while block or following:
        # The line feed that belongs to a carriage return may come with the next block.
        size = len(block) - (1 if following and block.endswith(b"\r") else 0)
        end, sound = _find_rows(block, size)
        if not following and sound == size:
            end = size  # the last row needs no line break
        if end:
            table = _parse_rows(
                target, block[:end], tables[0].column_names if tables else None, count
            )
            count += len(table) if tables else len(table) + 1
            tables.append(table)
            block = block[end:]
        else:
            _refuse_unfinished(target, block, sound, count + 1, last=not following)
            block += following
            following = file.read(_BLOCK)
    return pa.concat_tables(tables)


def _find_rows(block: bytes, size: int) -> tuple[int, int]:
    """Return where the last line break outside quotes ends, or 0, and how far the quotes are sound.

    The block starts with a row, and only its first `size` bytes count.
    """
    found = _WELL_QUOTED.match(block, 0, size) if b'"' in block else None
    if found is None:
        return max(block.rfind(b"\n", 0, size), block.rfind(b"\r", 0, size)) + 1, size
    return max(found.end(1), 0), found.end()


def _refuse_unfinished(target: Path, block: bytes, sound: int, number: int, *, last: bool) -> None:
    """Refuse a block that starts with a row without an end, unless the next block can end it."""
    if _TEXT_AFTER_QUOTE.match(block, sound):
        msg = (
            f"{target}: Row {number}, counted with the header, has text after the closing quote of "
            "a value. The usual cause is a quote inside the value that is not doubled, or an "
            "earlier quote that is never closed. Correct the row, or write the file again."
        )
        raise SourceError(msg)
    if last:
        msg = (
            f"{target}: The file ends inside a quoted value, which starts in row {number}, counted "
            "with the header. The usual cause is a file that was cut short, or a quote at the "
            "start of a value that is not quoted. Close the quote, or write the file again."
        )
        raise SourceError(msg)
    if len(block) > _LONGEST_ROW:
        msg = (
            f"{target}: Row {number}, counted with the header, is longer than "
            f"{_LONGEST_ROW // _MIB} MiB. The usual cause is a quote that is never closed. Close "
            "the quote, or read the file with another tool and pass the table."
        )
        raise SourceError(msg)


def _parse_rows(target: Path, rows: bytes, names: list[str] | None, before: int) -> pa.Table:
    """Return the table of whole rows, which come after `before` rows of the file.

    Without names, the rows are the first of the file and start with the header.
    """
    ragged: list[csv.InvalidRow] = []

    def refuse(row: csv.InvalidRow) -> str:
        ragged.append(row)
        return "error"

    def parse(columns: list[str], *, ignore_empty_lines: bool = False) -> pa.Table:
        return csv.read_csv(
            pa.BufferReader(source),
            # Without threads, for the reason given in `icecrown._frozen`, and in one block.
            read_options=csv.ReadOptions(
                use_threads=False, block_size=len(source) + 1, column_names=names, encoding="utf8"
            ),
            parse_options=csv.ParseOptions(
                delimiter=",",
                quote_char='"',
                double_quote=True,
                escape_char=False,
                newlines_in_values=True,
                ignore_empty_lines=ignore_empty_lines,
                invalid_row_handler=refuse,
            ),
            convert_options=csv.ConvertOptions(
                check_utf8=True,
                column_types=dict.fromkeys(columns, pa.string()),
                strings_can_be_null=False,
            ),
        )

    # pyarrow cannot pass a row that is not UTF-8 to the handler, and prints a traceback instead.
    rows.decode()
    # A copy that belongs to pyarrow, never the file: a thread that still reads ahead moves the
    # position of the file, and the next reader then loses rows without an error. The thread can
    # also be the last to release the source, and if that is an object of Python, the interpreter
    # aborts or hangs at exit.
    copy = pa.BufferOutputStream()
    copy.write(_BYTE_ORDER_MARK)  # pyarrow skips one, and the first value may start with another
    copy.write(rows)
    source = copy.getvalue()
    try:
        # pyarrow has no option for the type of every column, so the names have to come first.
        columns = names or parse([]).column_names
        if not names:
            _refuse_duplicates(target, columns)
        table = parse(columns)
    except pa.ArrowInvalid:
        if not ragged:
            raise
        row = ragged[0]
        msg = (
            f"{target}: Row {before + row.number}, counted with the header, has another number of "
            f"fields ({row.actual_columns}) than the header ({row.expected_columns}). The usual "
            "cause is a comma or a quote in a value that is not quoted, a quote that is never "
            "closed, or another delimiter. Correct the row, or write the file again."
        )
        raise SourceError(msg) from None
    # pyarrow makes a blank line a row of empty fields, like a line of commas alone. Only the blank
    # one is gone when it skips empty lines.
    if (
        len(columns) > 1
        and _has_empty_row(table)
        and len(parse(columns, ignore_empty_lines=True)) < len(table)
    ):
        msg = (
            f"{target}: The file has a blank line, which is a row with one field, and the header "
            f"has {len(columns)}. Remove the line."
        )
        raise SourceError(msg)
    return table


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
