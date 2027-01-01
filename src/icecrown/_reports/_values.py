"""The text of cell values and keys, the one form in which a report shows them."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pyarrow as pa

from icecrown._messages import MOST_ITEMS, beyond, printable, shortened
from icecrown._types import LogicalType, logical_type

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from icecrown._reports._model import Report

# Of each column, in a console or Markdown report.
MOST_MOVES = 3


def value_text(value: pa.Scalar) -> str | None:
    """Return a value as text without its middle beyond 300 characters, or None for a null."""
    if not value.is_valid:
        return None
    return shortened(_TEXTS.get(_kind(value), _cast)(value))


def shown(value: pa.Scalar) -> str:
    """Return a value as a console or Markdown report writes it, on one line and bounded."""
    text = value_text(value)
    if text is None:
        return "null"
    if _kind(value) is LogicalType.STRING:
        # In quotes, so that the string "null" is no null and an empty one is seen.
        text = json.dumps(text, ensure_ascii=False)
    return readable(text)


def readable(text: str) -> str:
    """Return a text with its unprintable characters escaped and then without its middle."""
    return shortened(printable(text))


def key_text(names: Sequence[str], key: Sequence[pa.Scalar]) -> str:
    """Return the key of a row, such as `region="north", id=17`."""
    parts = [f"{name}={shown(value)}" for name, value in zip(names, key, strict=True)]
    return readable(", ".join(parts))


def first_keys(keys: pa.Table, most: int) -> list[tuple[pa.Scalar, ...]]:
    """Return the first rows of a table of keys."""
    return [
        tuple(column[row] for column in keys.columns) for row in range(min(most, keys.num_rows))
    ]


def shown_keys(report: Report) -> list[tuple[str, list[str], list[str]]]:
    """Return the keys of the added and removed rows that a console or Markdown report shows.

    Returns:
        For each of the two that has any, its label, at most ten keys, and a count of the rest.
    """
    return [
        (
            label,
            [key_text(report.key, key) for key in first_keys(keys, MOST_ITEMS)],
            beyond(keys.num_rows),
        )
        for label, keys in (("rows added", report.added), ("rows removed", report.removed))
        if keys is not None and keys.num_rows
    ]


def _kind(value: pa.Scalar) -> LogicalType:
    # Only a supported column is compared, so the name for the error message is never used.
    return logical_type("", value.type)


def _cast(value: pa.Scalar) -> str:
    return str(value.cast(pa.string()).as_py())


def _float(value: pa.Scalar) -> str:
    # As float64, in which floats are compared, so that two values that differ never look the same.
    # Cast first, because an old pyarrow needs NumPy for a float16 and crashes without it.
    return repr(value.cast(pa.float64()).as_py())


def _string(value: pa.Scalar) -> str:
    # pyarrow does not check that a string of a file is UTF-8, and `as_py` fails where it is not.
    return bytes(value.as_buffer()).decode(errors="backslashreplace")


def _binary(value: pa.Scalar) -> str:
    return f"0x{bytes(value.as_buffer()).hex()}"


def _aware(value: pa.Scalar) -> str:
    # The count is in UTC. Seen without the time zone, it needs no database of time zones, which
    # Windows lacks.
    naive = value.cast(pa.int64()).cast(pa.timestamp(value.type.unit))
    text = _cast(naive)
    # pyarrow's words for a count that is out of range are no time in UTC.
    return text if text.startswith("<") else f"{text}Z"


def _duration(value: pa.Scalar) -> str:
    return f"{_cast(value.cast(pa.int64()))} {value.type.unit}"


# The types that pyarrow's own text does not suit. That text is exact for every other one, also
# where Python has no value to hold it, such as a nanosecond or a year after 9999.
_TEXTS: dict[LogicalType, Callable[[pa.Scalar], str]] = {
    LogicalType.FLOAT: _float,
    LogicalType.STRING: _string,
    LogicalType.BINARY: _binary,
    LogicalType.TIMESTAMP_AWARE: _aware,
    LogicalType.DURATION: _duration,
}
