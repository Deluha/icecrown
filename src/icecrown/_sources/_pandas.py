"""The pandas adapter: a DataFrame as an Arrow table, with every value exact or refused.

The conversion of pyarrow accepts some mixtures of Python objects by changing values silently, so
the objects of a column are checked before it.
"""

from __future__ import annotations

import datetime as dt
import decimal
import re
from typing import TYPE_CHECKING

import numpy as np  # not a dependency of its own: pandas needs it
import pandas as pd
import pyarrow as pa

from icecrown._errors import OptionError, UnsupportedDataError

if TYPE_CHECKING:
    from collections.abc import Sequence

# What pandas and pyarrow were seen to raise for a column that cannot be converted. AttributeError
# comes from a time zone whose offset depends on the date, which pyarrow asks for without one, and
# InvalidOperation from a signalling NaN.
_CONVERSION_ERRORS = (
    pa.ArrowException,
    AttributeError,
    OverflowError,
    TypeError,
    UnicodeEncodeError,
    decimal.InvalidOperation,
)


def read_frame(frame: pd.DataFrame, *, index: bool | None) -> pa.Table:
    """Return a DataFrame as an Arrow table, the levels of an index that is data in front.

    Args:
        frame: The DataFrame. Duplicate column names are left for `prepare` to refuse.
        index: Whether the index is data; None accepts only the default index, and drops it.

    Raises:
        OptionError: If `index` is None and the index is not the default one.
        UnsupportedDataError: If a name of a column or of an index level is not a string, a level
            has the name of a column or of another level, or a column cannot be converted exactly.
    """
    names = list(frame.columns)
    for name in names:
        if not isinstance(name, str):
            msg = (
                f"The column name {name!r} is a {type(name).__name__}, and a fingerprint needs "
                "strings. Rename the column, or all of them with "
                "frame.columns = frame.columns.map(str)."
            )
            raise UnsupportedDataError(msg)
        _require_utf8(name)
    # By position, because a name that is given twice would select both columns.
    columns = _index_levels(frame.index, names, keep=index) + [
        (name, frame.iloc[:, position]) for position, name in enumerate(names)
    ]
    if not columns:
        # A table made of no arrays would lose the number of rows.
        return pa.table({"rows": pa.nulls(len(frame))}).select([])
    arrays = [_convert(name, values) for name, values in columns]
    return pa.Table.from_arrays(arrays, names=[name for name, _ in columns])


def _require_utf8(name: str) -> None:
    """Refuse a name with a lone surrogate, which could not even be printed in a message."""
    try:
        name.encode()
    except UnicodeEncodeError:
        msg = (
            f"The column or index level name {name!r} cannot be written as UTF-8, which a "
            "fingerprint needs. Rename it."
        )
        raise UnsupportedDataError(msg) from None


def _index_levels(
    index: pd.Index, names: Sequence[str], *, keep: bool | None
) -> list[tuple[str, pd.Series]]:
    """Return the name and values of each level of an index that is data, else nothing."""
    default = (
        index.name is None
        # False and 0.0 equal 0, and any index without rows equals an empty range.
        and pd.api.types.is_integer_dtype(index.dtype)
        and index.equals(pd.RangeIndex(len(index)))
    )
    if keep is None and not default:
        msg = (
            "The DataFrame has an index other than the default one, and nothing says whether it is "
            "data. Pass index=True if it is, or index=False if it is not."
        )
        raise OptionError(msg)
    if not keep:
        return []
    for level in index.names:
        if not isinstance(level, str):
            msg = (
                f"The index is data, and a level of it has the name {level!r}, which is not a "
                "string. Name every level with DataFrame.rename_axis, or pass index=False."
            )
            raise UnsupportedDataError(msg)
        _require_utf8(level)
        if [*index.names, *names].count(level) > 1:
            msg = (
                f'The index is data, and its level "{level}" has the name of a column or of '
                "another level. Rename one of them, or pass index=False."
            )
            raise UnsupportedDataError(msg)
    # Not DataFrame.reset_index, which turns a level of the objects 1 and 2.5 into floats.
    levels = [index.get_level_values(position) for position in range(index.nlevels)]
    return [(level.name, _series(level)) for level in levels]


def _series(index: pd.Index) -> pd.Series:
    # Without its type, pandas would guess one for objects.
    return pd.Series(index, dtype=index.dtype)


def _convert(name: str, values: pd.Series) -> pa.Array | pa.ChunkedArray:
    if isinstance(values.dtype, pd.CategoricalDtype):
        # Not left to pyarrow: version 18 drops the time zone of the categories.
        categories = _convert(name, _series(values.cat.categories))
        if isinstance(categories, pa.ChunkedArray):
            # from_arrays would rebuild chunks from their Python values, and lose the type of
            # categories that have none.
            categories = categories.combine_chunks()
        codes = values.cat.codes
        return pa.DictionaryArray.from_arrays(pa.array(codes, mask=codes < 0), categories)
    objects = values.dtype == object
    try:
        if objects:
            present = [
                value
                for value, missing in zip(values, values.isna(), strict=True)
                if _is_present(value, missing=missing)
            ]
            _check_objects(name, present)
            if present and isinstance(present[0], pd.Timedelta):
                # pyarrow 18 reads a Timedelta of the unit s or ms as zero, and to_pytimedelta of
                # pandas 2.2 rounds the microseconds of a long one.
                spans = [
                    dt.timedelta(value.days, value.seconds, value.microseconds)
                    if isinstance(value, pd.Timedelta)
                    else None
                    for value in values
                ]
                return pa.array(spans)
        # Among objects, NaN is how pandas writes a missing value. In a column of floats it stays
        # one, for the option nan_is_null to decide on.
        return pa.array(values, from_pandas=objects)
    except _CONVERSION_ERRORS:
        # Only the kind: a parameter, such as the fill value of a sparse type, can be cell content.
        kind = re.split(r"[\[<]", str(values.dtype))[0]
        msg = (
            f'Column "{name}" has the pandas type {kind} and cannot be converted to Arrow: a value '
            "or the type has no exact counterpart there. Convert the column to a supported type or "
            "leave it out."
        )
        # The original message may quote a cell value, which no message of ours may show.
        raise UnsupportedDataError(msg) from None


def _check_objects(name: str, present: Sequence[object]) -> None:
    """Refuse the objects that pyarrow would convert to something else without an error.

    Args:
        name: The name of the column, for the error message.
        present: The values of the column that `_is_present` lets through.
    """
    kinds = {type(value) for value in present}
    if len(kinds) > 1:
        found = ", ".join(sorted(kind.__qualname__ for kind in kinds))
        raise _inexact(
            name, f"holds more than one Python type ({found})", "Convert the values to one type."
        )
    datetimes = [value for value in present if isinstance(value, dt.datetime)]
    aware = [value for value in datetimes if value.tzinfo is not None]
    if 0 < len(aware) < len(datetimes):
        raise _inexact(
            name,
            "holds datetimes with a time zone and without one",
            "Give all of them a time zone, or none.",
        )
    if not all(_has_plain_offset(value) for value in aware):
        raise _inexact(
            name,
            "holds datetimes whose UTC offset is unknown or has a fraction of a second",
            "Convert them to UTC.",
        )
    if any(isinstance(value, dt.time) and value.tzinfo is not None for value in present):
        raise _inexact(
            name, "holds times with a time zone", "Remove the time zone, or use datetimes."
        )
    if not all(_is_datetime(value) for value in present if isinstance(value, pd.Timestamp)):
        raise _inexact(
            name,
            "holds pandas.Timestamp objects with nanoseconds or outside the years 1 to 9999",
            "Convert it with pandas.to_datetime.",
        )
    if not all(_is_timedelta(value) for value in present if isinstance(value, pd.Timedelta)):
        raise _inexact(
            name,
            "holds pandas.Timedelta objects with nanoseconds or of a billion days or more",
            "Convert it with pandas.to_timedelta.",
        )


def _is_present(value: object, *, missing: bool) -> bool:
    """Whether the type of an object counts, given whether pandas calls the object missing.

    The NaN and NaT of NumPy have a type that pyarrow goes by: a float32 NaN turns the integers
    beside it into floats, and a NaT beside a number can crash the interpreter. Only the float64
    NaN is the plain one of Python. A complex NaN is a value of a type that Arrow lacks.
    """
    return not missing or (
        isinstance(value, (np.generic, complex)) and not isinstance(value, float)
    )


def _has_plain_offset(value: dt.datetime) -> bool:
    """Whether pyarrow reads the UTC offset in full: it leaves out a fraction of a second."""
    offset = value.utcoffset()
    return offset is not None and offset.microseconds == 0


def _is_datetime(value: pd.Timestamp) -> bool:
    """Whether a `datetime.datetime`, which pyarrow reads a Timestamp as, holds the value."""
    return bool(value.nanosecond == 0 and dt.MINYEAR <= value.year <= dt.MAXYEAR)


def _is_timedelta(value: pd.Timedelta) -> bool:
    """Whether a `datetime.timedelta`, which a Timedelta is converted to, holds the value."""
    return bool(value.nanoseconds == 0 and abs(value.days) <= dt.timedelta.max.days)


def _inexact(name: str, problem: str, remedy: str) -> UnsupportedDataError:
    return UnsupportedDataError(
        f'Column "{name}" {problem}, which Arrow would not keep exactly. {remedy}'
    )
