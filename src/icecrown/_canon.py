"""The canonical bytes of each cell: the values of one column, batch by batch, ready for hashing.

The layout is that of the published specification, `docs/reference/fingerprint-spec.md`. Everything
works on whole arrays; no function here loops over cells. The bytes of a number are those in Arrow's
memory, so they are in the specification's little-endian order on a little-endian machine.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pyarrow as pa  # type: ignore[import-untyped]  # pyarrow ships no type information
import pyarrow.compute as pc  # type: ignore[import-untyped]  # pyarrow ships no type information

from icecrown._errors import UnsupportedDataError
from icecrown._types import DAY_IN_MILLISECONDS, LogicalType, logical_type, nan_to_null

if TYPE_CHECKING:
    from collections.abc import Callable

_PER_SECOND = {"s": 1, "ms": 1_000, "us": 1_000_000, "ns": 1_000_000_000}
_NAN_PATTERN = 0x7FF8 << 48
_MAX_INT64 = 2**63 - 1
_MAX_LENGTH = 2**32 - 1


def settle(array: pa.Array, *, places: int | None, nan_is_null: bool) -> pa.Array:
    """Return a float array as float64, rounded and with its missing values null.

    An array of any other type comes back as it is.

    Args:
        array: A chunk of a column of a table that `prepare` returned.
        places: The number of decimal places to round to, from 0 to 15, or None.
        nan_is_null: Whether a NaN is a missing value.
    """
    if not pa.types.is_floating(array.type):
        return array
    values = array.cast(pa.float64())
    if places is not None:
        # Not pc.round with a number of places: at 2 it leaves 0.09999999999999999 as it is, where
        # the specification gives 0.1.
        power = 10.0**places
        product = pc.multiply(values, power)
        rounded = pc.divide(pc.round(product, 0, "half_to_even"), power)
        values = pc.if_else(pc.is_finite(product), rounded, values)
    return nan_to_null(values) if nan_is_null else values


def encode(name: str, array: pa.Array) -> pa.Array:
    """Return the bytes of every cell of an array, as a `large_binary` array without nulls.

    Args:
        name: The column's name, which is part of each cell.
        array: An array that `settle` returned. A NaN still in it is a value.

    Raises:
        UnsupportedDataError: If the type is unsupported, if a value takes 4 GiB or more, or if a
            time is too large to count in nanoseconds.
    """
    logical = logical_type(name, array.type)
    try:
        values = _VALUE_BYTES[logical](array)
    except pa.ArrowInvalid:
        msg = (
            f'Column "{name}" has the type {array.type} and a value far beyond a day, which is not '
            "a time. Correct the value, or convert the column to an integer."
        )
        # Only the checked product of a time fails, and pyarrow's message may quote a value.
        raise UnsupportedDataError(msg) from None

    lengths = pc.binary_length(values)
    if (pc.max(lengths).as_py() or 0) > _MAX_LENGTH:
        msg = (
            f'Column "{name}" has a value of 4 GiB or more, which cannot be fingerprinted. Split '
            "the value or leave the column out."
        )
        raise UnsupportedDataError(msg)

    head = encode_name(name)
    # A null in any part makes the whole cell null, and only a missing value is null here.
    cells = _join(head + bytes([logical.tag]), _raw(lengths.cast(pa.uint32())), values)
    return cells.fill_null(pa.scalar(head + bytes(5), pa.large_binary()))


def encode_name(name: str) -> bytes:
    """Return a column name's bytes, with their length in front."""
    encoded = name.encode()
    return len(encoded).to_bytes(4, "little") + encoded


def _raw(numbers: pa.Array) -> pa.Array:
    return numbers.view(pa.binary(numbers.type.bit_width // 8)).cast(pa.large_binary())


def _join(*parts: pa.Array | bytes) -> pa.Array:
    operands = [pa.scalar(p, pa.large_binary()) if isinstance(p, bytes) else p for p in parts]
    return pc.binary_join_element_wise(*operands, pa.scalar(b"", pa.large_binary()))


def _count(array: pa.Array) -> pa.Array:
    """Return the stored count of a temporal array as int64."""
    narrow = pa.types.is_date32(array.type) or pa.types.is_time32(array.type)
    return array.view(pa.int32() if narrow else pa.int64()).cast(pa.int64())


def _stored(array: pa.Array) -> pa.Array:
    return array.cast(pa.large_binary())


def _integer(array: pa.Array) -> pa.Array:
    if not pa.types.is_uint64(array.type):
        return _raw(array.cast(pa.int64()))
    values = _raw(array)
    # Made here, because pa.scalar imports pandas, which `import icecrown` must not.
    is_large = pc.greater(array, pa.scalar(_MAX_INT64, pa.uint64()))
    return pc.if_else(is_large, _join(values, b"\x00"), values)


def _float(array: pa.Array) -> pa.Array:
    values = pc.add(array.cast(pa.float64()), 0.0)  # adding 0.0 turns -0.0 into 0.0
    return _raw(pc.if_else(pc.is_nan(values), _NAN_PATTERN, values.view(pa.int64())))


def _boolean(array: pa.Array) -> pa.Array:
    return _raw(array.cast(pa.uint8()))


def _date(array: pa.Array) -> pa.Array:
    days = _count(array)
    if pa.types.is_date64(array.type):
        days = pc.divide(days, DAY_IN_MILLISECONDS)
    return _raw(days)


def _time(array: pa.Array) -> pa.Array:
    nanoseconds = _PER_SECOND["ns"] // _PER_SECOND[array.type.unit]
    return _raw(pc.multiply_checked(_count(array), nanoseconds))


def _seconds_and_nanoseconds(array: pa.Array) -> pa.Array:
    per_second = _PER_SECOND[array.type.unit]
    count = _count(array)
    seconds = pc.divide(count, per_second)
    rest = pc.subtract(count, pc.multiply(seconds, per_second))
    # pyarrow divides towards zero, the specification rounds the seconds down.
    below = pc.less(rest, 0)
    seconds = pc.subtract(seconds, below.cast(pa.int64()))
    rest = pc.if_else(below, pc.add(rest, per_second), rest)
    nanoseconds = pc.multiply(rest, _PER_SECOND["ns"] // per_second)
    return _join(_raw(seconds), _raw(nanoseconds.cast(pa.uint32())))


def _decimal(array: pa.Array) -> pa.Array:
    scale = array.type.scale
    # Seen with a scale of 0, the stored coefficient prints as plain digits. Removing its zeros by
    # a cast to another scale is not an option: pyarrow gets some of those divisions wrong.
    coefficients = array.cast(pa.decimal256(76, scale)).view(pa.decimal256(76, 0))
    digits = coefficients.cast(pa.large_string())
    kept = pc.ascii_rtrim(digits, "0")
    zeros = pc.subtract(pc.binary_length(digits), pc.binary_length(kept))
    exponent = pc.subtract(zeros, scale).cast(pa.large_string())
    number = _join(_stored(kept), b"E", _stored(exponent))
    return pc.if_else(pc.equal(digits, "0"), pa.scalar(b"0E0", pa.large_binary()), number)


_VALUE_BYTES: dict[LogicalType, Callable[[pa.Array], pa.Array]] = {
    LogicalType.INTEGER: _integer,
    LogicalType.FLOAT: _float,
    LogicalType.BOOLEAN: _boolean,
    LogicalType.STRING: _stored,
    LogicalType.BINARY: _stored,
    LogicalType.DATE: _date,
    LogicalType.TIME: _time,
    LogicalType.TIMESTAMP: _seconds_and_nanoseconds,
    LogicalType.TIMESTAMP_AWARE: _seconds_and_nanoseconds,
    LogicalType.DURATION: _seconds_and_nanoseconds,
    LogicalType.DECIMAL: _decimal,
    LogicalType.NULL: _stored,
}
