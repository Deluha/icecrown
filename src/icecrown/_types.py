"""The logical-type registry on Arrow: which types exist, and how a column is brought to one.

The rules are those of the published specification, `docs/reference/fingerprint-spec.md`. A
conversion that went wrong silently would be a wrong fingerprint, so each one is proved exact here
and never left to pyarrow's own checks alone.
"""

from __future__ import annotations

import re
from enum import Enum
from typing import TYPE_CHECKING

import pyarrow as pa
import pyarrow.compute as pc

from icecrown._errors import DeclaredSchemaError, UnsupportedDataError

if TYPE_CHECKING:
    from collections.abc import Callable

DAY_IN_MILLISECONDS = 86_400_000
_DECIMAL_STEP = 9
_EXTENSION_KEY = b"ARROW:extension:name"

# A time zone that is a file path. Not left to pathlib: whether it finds a root in `//x` depends on
# the version of Python.
_PATH_ZONE = re.compile(r"(?:[A-Za-z]:)?[/\\]")


class LogicalType(Enum):
    """A logical type: its value is the name in the specification, `tag` the number hashed."""

    tag: int

    INTEGER = "integer", 1
    FLOAT = "float", 2
    BOOLEAN = "boolean", 3
    STRING = "string", 4
    BINARY = "binary", 5
    DATE = "date", 6
    TIME = "time", 7
    TIMESTAMP = "timestamp", 8
    TIMESTAMP_AWARE = "timestamp_aware", 9
    DURATION = "duration", 10
    DECIMAL = "decimal", 11
    NULL = "null", 12

    # The default is never used: a type checker reads LogicalType("integer") as a call of this.
    def __new__(cls, name: str, tag: int = 0) -> LogicalType:
        """Make the name alone the value, so that `LogicalType("integer")` finds the member."""
        member = object.__new__(cls)
        member._value_ = name
        member.tag = tag
        return member


_ARROW_TYPES: tuple[tuple[Callable[[pa.DataType], bool], LogicalType], ...] = (
    (pa.types.is_integer, LogicalType.INTEGER),
    (pa.types.is_floating, LogicalType.FLOAT),
    (pa.types.is_boolean, LogicalType.BOOLEAN),
    (pa.types.is_string, LogicalType.STRING),
    (pa.types.is_large_string, LogicalType.STRING),
    (pa.types.is_string_view, LogicalType.STRING),
    (pa.types.is_binary, LogicalType.BINARY),
    (pa.types.is_large_binary, LogicalType.BINARY),
    (pa.types.is_binary_view, LogicalType.BINARY),
    (pa.types.is_fixed_size_binary, LogicalType.BINARY),
    (pa.types.is_date, LogicalType.DATE),
    (pa.types.is_time, LogicalType.TIME),
    (lambda arrow: pa.types.is_timestamp(arrow) and arrow.tz is None, LogicalType.TIMESTAMP),
    (
        lambda arrow: pa.types.is_timestamp(arrow) and not _PATH_ZONE.match(arrow.tz),
        LogicalType.TIMESTAMP_AWARE,
    ),
    (pa.types.is_duration, LogicalType.DURATION),
    (pa.types.is_decimal, LogicalType.DECIMAL),
    (pa.types.is_null, LogicalType.NULL),
)

# Decoding repeats values: a repeated string can pass the 2 GiB that 32-bit offsets reach, pyarrow
# cannot repeat a view, and pyarrow 18 cannot repeat a run of float16. These types of the same
# logical type have no such limit. A frozen copy stores them, so the store format publishes them.
_REPEATABLE = {
    pa.string(): pa.large_string(),
    pa.string_view(): pa.large_string(),
    pa.binary(): pa.large_binary(),
    pa.binary_view(): pa.large_binary(),
    pa.float16(): pa.float64(),
}

_NOT_SUPPORTED = (
    ", which cannot be fingerprinted: nested, interval and extension types are not supported"
)

# The names with parameters, which `pa.type_for_alias` cannot read.
_ZONED_NAME = re.compile(r"timestamp\[(\w+), tz=(.+)\]", re.DOTALL)
_FIXED_SIZE_NAME = re.compile(r"fixed_size_binary\[(\d+)\]")
_DECIMAL_NAME = re.compile(r"(decimal\d+)\((\d+), (-?\d+)\)")


def logical_type(name: str, arrow: pa.DataType) -> LogicalType:
    """Return the logical type of an Arrow type.

    Args:
        name: The column's name, for the error message.
        arrow: The Arrow type; a dictionary or run-end encoded one counts as the type of its values.

    Raises:
        UnsupportedDataError: If the type is nested, an interval, an extension type or unknown, or
            if its time zone is a file path.
    """
    plain = plain_type(arrow)
    for matches, logical in _ARROW_TYPES:
        if matches(plain):
            return logical
    raise _unsupported(name, _refusal(plain))


def declared_type(name: str, arrow: pa.DataType) -> pa.DataType:
    """Return the plain type of a type that a schema declares.

    Args:
        name: The column's name, for the error message.
        arrow: The declared type.

    Raises:
        DeclaredSchemaError: If the type is unsupported.
    """
    plain = plain_type(arrow)
    try:
        logical_type(name, plain)
    except UnsupportedDataError:
        msg = f'Column "{name}" is declared as {_refusal(plain)}. Declare a supported type.'
        raise DeclaredSchemaError(msg) from None
    return plain


def prepare(table: pa.Table) -> pa.Table:
    """Check a table and return it with every column decoded, ready for hashing.

    Raises:
        UnsupportedDataError: If a column name is duplicated, a column's type is unsupported, the
            metadata of its field names an extension type, or a `date64` value is not a whole number
            of days.
    """
    seen: set[str] = set()
    for index, name in enumerate(table.column_names):
        if name in seen:
            msg = (
                f'More than one column is named "{name}": a fingerprint tells columns apart by '
                "their names. Rename or drop the duplicates."
            )
            raise UnsupportedDataError(msg)
        seen.add(name)
        extension = (table.field(index).metadata or {}).get(_EXTENSION_KEY)
        if extension is not None:
            # A pyarrow that does not know the type leaves the key and gives the storage type. One
            # that knows it refuses the column, and both have to do the same.
            raise _unsupported(name, _extension(extension.decode(errors="replace")))
        column = table.column(index)
        logical_type(name, column.type)
        if plain_type(column.type) != column.type:
            plain = plain_type(column.type)
            column = pa.chunked_array(
                [_decode(chunk) for chunk in column.chunks], type=_REPEATABLE.get(plain, plain)
            )
            table = table.set_column(index, name, column)
        if pa.types.is_date64(column.type) and not _whole_days(column):
            msg = (
                f'Column "{name}" has the type {column.type} and a value that is not a whole '
                "number of days, which is not a date. Convert the column to a timestamp."
            )
            raise UnsupportedDataError(msg)
    return table


def convert(
    name: str, column: pa.ChunkedArray, declared: pa.DataType, *, nan_is_null: bool
) -> pa.ChunkedArray:
    """Convert a column to the Arrow type declared for it, keeping every value exactly.

    Args:
        name: The column's name, for the error message.
        column: A column of a table that `prepare` returned.
        declared: The declared type, a supported one; a dictionary or run-end encoded one means the
            type of its values.
        nan_is_null: Whether a NaN is a missing value.

    Raises:
        DeclaredSchemaError: If the specification has no conversion to the declared type, or if a
            value would change.
    """
    declared = plain_type(declared)
    source = logical_type(name, column.type)
    target = logical_type(name, declared)

    present = column
    if nan_is_null and source is LogicalType.FLOAT:
        present = nan_to_null(column)
    if present.null_count == len(present):
        return pa.chunked_array([pa.nulls(len(present), declared)])

    conversion = _CONVERSIONS.get((source, target))
    if conversion is None:
        remedy = "Correct the declared type, or convert the column first."
        reason = ""
        if source is LogicalType.STRING:
            # The adapter for CSV files leaves a column as text that does not parse.
            reason = ", and a CSV column stays text when a value in it does not parse as its type"
            remedy = "Correct the value or the declared type, or convert the column first."
        msg = (
            f'Column "{name}" has the type {column.type} and is declared as {declared}: there is '
            f"no conversion from {source.value} to {target.value}{reason}. {remedy}"
        )
        raise DeclaredSchemaError(msg)
    try:
        # A NaN is a value that only another float can hold, so it is kept there.
        return conversion(column if target is LogicalType.FLOAT else present, declared)
    except pa.ArrowInvalid:
        msg = (
            f'Column "{name}" has the type {column.type} and is declared as {declared}, which '
            "cannot hold every value exactly. Declare a type that can, or convert the column first."
        )
        # pyarrow's message quotes the cell value, which no message of ours may show.
        raise DeclaredSchemaError(msg) from None


def nan_to_null(column: pa.Array | pa.ChunkedArray) -> pa.Array | pa.ChunkedArray:
    """Return a float column as float64 with every NaN a null."""
    values = column.cast(pa.float64())  # pyarrow 18 cannot look for a NaN in a float16
    return pc.if_else(pc.is_nan(values), pa.scalar(None, pa.float64()), values)


def plain_type(arrow: pa.DataType) -> pa.DataType:
    """Return the type of the values of an encoded type, and any other type as it is."""
    while pa.types.is_dictionary(arrow) or pa.types.is_run_end_encoded(arrow):
        arrow = arrow.value_type
    return arrow


def storage_name(arrow: pa.DataType) -> str:
    """Return the name of a column's Arrow type, less what a baseline records in keys of its own.

    That is the scale of a decimal, with its precision, and the time zone of a timestamp.
    """
    if pa.types.is_dictionary(arrow):
        return f"dictionary<{storage_name(arrow.value_type)}>"
    if pa.types.is_run_end_encoded(arrow):
        return f"run_end_encoded<{storage_name(arrow.value_type)}>"
    if pa.types.is_timestamp(arrow):
        return str(pa.timestamp(arrow.unit))
    if pa.types.is_decimal(arrow):
        return str(arrow).split("(")[0]
    return str(arrow)


def type_named(name: str) -> pa.DataType:
    """Return the supported Arrow type that `str` gives exactly this name.

    Raises:
        ValueError: If there is none, or if the installed pyarrow does not have it.
    """
    try:
        if match := _ZONED_NAME.fullmatch(name):
            arrow = pa.timestamp(match[1], match[2])
        elif match := _FIXED_SIZE_NAME.fullmatch(name):
            arrow = pa.binary(int(match[1]))
        elif match := _DECIMAL_NAME.fullmatch(name):
            arrow = getattr(pa, match[1])(int(match[2]), int(match[3]))
        else:
            arrow = pa.type_for_alias(name)
        logical_type(name, arrow)
    except (AttributeError, OverflowError, UnsupportedDataError, ValueError):
        arrow = None
    # The aliases of pyarrow know other spellings, which would not be written back as they were.
    if arrow is None or str(arrow) != name:
        msg = f"No supported Arrow type is named {name!r}"
        raise ValueError(msg)
    return arrow


def without_parameters(name: str) -> str:
    """Return the name of a type that is refused up to its parameters, for the error message.

    Its parameters can be cell content: pandas turns the keys of dictionaries into the field names
    of a struct, and a sparse type names its fill value.
    """
    return re.split(r"[\[<(]", name, maxsplit=1)[0]


def _unsupported(name: str, refusal: str) -> UnsupportedDataError:
    return UnsupportedDataError(
        f'Column "{name}" has the type {refusal}. Convert the column to a supported type or leave '
        "it out."
    )


def _refusal(plain: pa.DataType) -> str:
    """Return the kind of a type that is refused, and why, as part of a sentence."""
    if pa.types.is_timestamp(plain):
        return (
            "timestamp with a file path as its time zone, which cannot be fingerprinted: a path "
            "can hold a user name, so the zone must be given by name, such as Europe/Paris"
        )
    if isinstance(plain, pa.BaseExtensionType):
        return _extension(plain.extension_name)
    return without_parameters(str(plain)) + _NOT_SUPPORTED


def _extension(name: str) -> str:
    return f"extension<{without_parameters(name)}>{_NOT_SUPPORTED}"


def _decode(array: pa.Array) -> pa.Array:
    if pa.types.is_dictionary(array.type):
        return _repeatable(array.dictionary).take(array.indices)
    if pa.types.is_run_end_encoded(array.type):
        # The run ends and the values are those of the whole array, also when it is a slice.
        # `from_buffers` does not check that the run ends are positive and increase, without which
        # decoding gives wrong values or crashes. `from_arrays` does, but not with the values: it
        # would refuse one that a plain column may hold, with an error that quotes it.
        pa.RunEndEncodedArray.from_arrays(array.run_ends, pa.nulls(len(array.values)))
        values = _repeatable(array.values)
        runs = pa.Array.from_buffers(
            pa.run_end_encoded(array.type.run_end_type, values.type),
            len(array),
            [None],
            offset=array.offset,
            children=[array.run_ends, values],
        )
        return pc.run_end_decode(runs)
    return array


def _repeatable(values: pa.Array) -> pa.Array:
    values = _decode(values)
    return values.cast(_REPEATABLE.get(values.type, values.type))


def _whole_days(dates: pa.ChunkedArray) -> bool:
    milliseconds = dates.cast(pa.int64())
    days = pc.divide(milliseconds, DAY_IN_MILLISECONDS)
    return bool(pc.multiply(days, DAY_IN_MILLISECONDS).equals(milliseconds))


def _require(*, exact: bool) -> None:
    """Refuse an inexact result as pyarrow's safe casts do, so that `convert` sees one error."""
    if not exact:
        msg = "The conversion is not exact"
        raise pa.ArrowInvalid(msg)


def _cast(column: pa.ChunkedArray, declared: pa.DataType) -> pa.ChunkedArray:
    converted = column.cast(declared)
    # The safe cast misses some overflows: time32 wraps from seconds to milliseconds.
    _require(exact=converted.cast(column.type).equals(column))
    return converted


def _float_to_float(column: pa.ChunkedArray, declared: pa.DataType) -> pa.ChunkedArray:
    values = column.cast(pa.float64())
    converted = values.cast(declared)
    same = pc.equal(converted.cast(pa.float64()), values)
    _require(exact=pc.all(pc.or_(same, pc.is_nan(values))).as_py())
    return converted


def _float_to_integer(column: pa.ChunkedArray, declared: pa.DataType) -> pa.ChunkedArray:
    values = column.cast(pa.float64())
    # What a float outside the integer's range becomes differs between processors. Both bounds are
    # powers of two, so they are exact as floats; the largest integer itself may not be.
    signed = pa.types.is_signed_integer(declared)
    low = -(2.0 ** (declared.bit_width - 1)) if signed else 0.0
    high = 2.0 ** (declared.bit_width - signed)
    in_range = pc.and_(pc.greater_equal(values, low), pc.less(values, high))
    _require(exact=pc.all(in_range).as_py())
    return values.cast(declared)


def _integer_to_float(column: pa.ChunkedArray, declared: pa.DataType) -> pa.ChunkedArray:
    # The safe cast refuses every integer beyond 2^53, also those that a float holds exactly.
    values = column.cast(pa.float64(), safe=False)
    _require(exact=_float_to_integer(values, column.type).equals(column))
    return _float_to_float(values, declared)


def _decimal_to_decimal(column: pa.ChunkedArray, declared: pa.DataType) -> pa.ChunkedArray:
    converted = _rescale(column, declared)
    # The safe cast misses overflows of the coefficient, which going back brings to light.
    _require(exact=_rescale(converted, column.type).equals(column))
    return converted


def _rescale(column: pa.ChunkedArray, declared: pa.DataType) -> pa.ChunkedArray:
    # In steps, because pyarrow divides rightly only by a number of 32 bits: by a larger power of
    # ten it refuses some exact multiples, and beyond its table of powers it reads stray memory.
    scale = column.type.scale
    wide = column.cast(pa.decimal256(76, scale))
    while scale != declared.scale:
        scale += max(-_DECIMAL_STEP, min(_DECIMAL_STEP, declared.scale - scale))
        wide = wide.cast(pa.decimal256(76, scale))
    return wide.cast(declared)


def _integer_to_decimal(column: pa.ChunkedArray, declared: pa.DataType) -> pa.ChunkedArray:
    # 20 digits hold every 64-bit integer; a direct cast asks for them on top of the scale.
    return _decimal_to_decimal(column.cast(pa.decimal128(20, 0)), declared)


def _date_to_timestamp(column: pa.ChunkedArray, declared: pa.DataType) -> pa.ChunkedArray:
    # Every date fits in seconds, so an overflow can only come from the declared unit.
    return _cast(column.cast(pa.timestamp("s")), declared)


def _timestamp_to_date(column: pa.ChunkedArray, declared: pa.DataType) -> pa.ChunkedArray:
    # pyarrow's own cast drops the time of day and wraps. A date64 is a count of milliseconds, so
    # the timestamp's count is one as it stands, and then has to be a whole number of days.
    dates = column.cast(pa.timestamp("ms")).cast(pa.int64()).cast(pa.date64())
    _require(exact=_whole_days(dates))
    return _cast(dates, declared)


_CONVERSIONS: dict[
    tuple[LogicalType, LogicalType], Callable[[pa.ChunkedArray, pa.DataType], pa.ChunkedArray]
] = {
    **{(logical, logical): _cast for logical in LogicalType},
    (LogicalType.FLOAT, LogicalType.FLOAT): _float_to_float,
    (LogicalType.DECIMAL, LogicalType.DECIMAL): _decimal_to_decimal,
    (LogicalType.INTEGER, LogicalType.FLOAT): _integer_to_float,
    (LogicalType.FLOAT, LogicalType.INTEGER): _float_to_integer,
    (LogicalType.INTEGER, LogicalType.DECIMAL): _integer_to_decimal,
    (LogicalType.DATE, LogicalType.TIMESTAMP): _date_to_timestamp,
    (LogicalType.TIMESTAMP, LogicalType.DATE): _timestamp_to_date,
}
