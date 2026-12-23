"""Hypothesis strategies that more than one test module draws from."""

from __future__ import annotations

from decimal import Decimal
from itertools import pairwise
from typing import TYPE_CHECKING, NamedTuple

import pyarrow as pa  # type: ignore[import-untyped]  # pyarrow ships no type information
from hypothesis import strategies as st

import reference
from icecrown._types import logical_type

if TYPE_CHECKING:
    from collections.abc import Sequence

NAN = float("nan")

# Few values of each type, so that repeated cells and repeated rows are common. The counts stored
# for the temporal types are the numbers that the reference takes for their values.
VALUES: dict[pa.DataType, list[object]] = {
    pa.int64(): [0, 1, -1, 2**63 - 1],
    pa.uint64(): [0, 1, 2**64 - 1],
    pa.float64(): [0.0, -0.0, 2.675, 1e300, float("inf"), NAN],
    pa.bool_(): [True, False],
    pa.string(): ["", "a", "\u00e9", "a" * 300],
    pa.large_binary(): [b"", b"\x00", b"a"],
    pa.date32(): [0, -1, 20_000],
    pa.time64("ns"): [0, 1, 86_400 * 10**9 - 1],
    pa.timestamp("ns"): [0, -1, 1_700_000_000_123_456_789],
    pa.timestamp("ns", "UTC"): [0, -1, 1_700_000_000_123_456_789],
    pa.duration("ns"): [0, -1, 10**9],
    pa.decimal128(5, 2): [Decimal("0.00"), Decimal("1.10"), Decimal(-100)],
    pa.null(): [None],
}


class Sample(NamedTuple):
    table: pa.Table
    values: dict[str, list[object]]

    def columns(self, rounding: dict[str, int], *, nan_is_null: bool) -> list[reference.Column]:
        """Return the columns as the reference takes them, rounded and with the NaNs missing."""

        def settled(name: str, value: object) -> object:
            if not isinstance(value, float):
                return value
            if nan_is_null and value != value:  # noqa: PLR0124  # only a NaN is not itself
                return None
            return reference.rounded(value, rounding[name]) if name in rounding else value

        return [
            (name, logical_type(name, self.table[name].type), [settled(name, v) for v in values])
            for name, values in self.values.items()
        ]


def chunked(values: Sequence[object], arrow: pa.DataType, cuts: Sequence[int]) -> pa.ChunkedArray:
    """Build a column of chunks that end at the cuts, each one a slice with its own offset."""
    whole = pa.array(values, arrow)
    bounds = [0, *sorted(cuts), len(values)]
    return pa.chunked_array([whole[start:end] for start, end in pairwise(bounds)], arrow)


@st.composite
def samples(draw: st.DrawFn) -> Sample:
    rows = draw(st.integers(0, 8))
    names = draw(st.lists(st.text(max_size=3), unique=True, min_size=1, max_size=5))
    columns, values = {}, {}
    for name in names:
        arrow = draw(st.sampled_from(list(VALUES)))
        value = st.none() | st.sampled_from(VALUES[arrow])
        values[name] = draw(st.lists(value, min_size=rows, max_size=rows))
        cuts = draw(st.lists(st.integers(0, rows), max_size=3))
        columns[name] = chunked(values[name], arrow, cuts)
    return Sample(pa.table(columns), values)
