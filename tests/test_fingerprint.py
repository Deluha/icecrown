"""Row hashes, the content fingerprint and the column fingerprints."""

from __future__ import annotations

from decimal import Decimal
from itertools import pairwise
from typing import TYPE_CHECKING, NamedTuple

import pyarrow as pa  # type: ignore[import-untyped]  # pyarrow ships no type information
import pytest
from hypothesis import given
from hypothesis import strategies as st

import reference
from icecrown._canon import encode
from icecrown._fingerprint import fingerprint, row_hashes
from icecrown._types import logical_type

if TYPE_CHECKING:
    from collections.abc import Sequence

NAN = float("nan")
PUBLISHED = dict(reference.published("A table"))
SCHEMA = bytes.fromhex(PUBLISHED["Schema fingerprint"])
SCHEMA_IN_TABLE_ORDER = bytes.fromhex(PUBLISHED["Schema fingerprint, column_order"])
VECTOR_TABLE = pa.table({"name": ["ann", "bob", None], "id": [1, 2, 2]})


class Result(NamedTuple):
    content: bytes
    columns: dict[str, bytes]


def run(
    table: pa.Table,
    schema: bytes = SCHEMA,
    *,
    rounding: dict[str, int] | None = None,
    row_order: bool = False,
    nan_is_null: bool = True,
    column_fingerprints: bool = True,
) -> Result:
    """Fingerprint a table with the default options but for those given."""
    content, columns = fingerprint(
        table,
        schema,
        rounding=rounding or {},
        row_order=row_order,
        nan_is_null=nan_is_null,
        column_fingerprints=column_fingerprints,
    )
    return Result(content, columns)


# --- Published vectors --------------------------------------------------------------------------


def test_the_fingerprints_are_the_published_vectors() -> None:
    cells = {name: encode(name, VECTOR_TABLE[name].chunk(0)) for name in ("name", "id")}
    hashes = row_hashes(cells, 3)
    columns = run(VECTOR_TABLE).columns
    computed = {
        **{f"Row hash {row}": one for row, one in enumerate(hashes, start=1)},
        "Sum of the row hashes": reference.total(hashes),
        "Content fingerprint": run(VECTOR_TABLE).content,
        "Content fingerprint, row_order": run(VECTOR_TABLE, row_order=True).content,
        "Content fingerprint, column_order": run(VECTOR_TABLE, SCHEMA_IN_TABLE_ORDER).content,
        "Content fingerprint, row_order and column_order": run(
            VECTOR_TABLE, SCHEMA_IN_TABLE_ORDER, row_order=True
        ).content,
        "Column fingerprint of id": columns["id"],
        "Column fingerprint of name": columns["name"],
        "Content fingerprint of the same columns with no rows": run(VECTOR_TABLE[:0]).content,
    }
    # The cells are checked in test_canon.py, and the schema fingerprint is an input here.
    others = {item for item in PUBLISHED if item.startswith(("Cell ", "Schema "))}
    assert len(others) == 5
    assert {item: one.hex() for item, one in computed.items()} == {
        item: published for item, published in PUBLISHED.items() if item not in others
    }


# --- Against the reference ----------------------------------------------------------------------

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
    pa.timestamp("ns"): [0, -1, 1_700_000_000_123_456_789],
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


@given(samples(), st.booleans(), st.booleans(), st.integers(0, 15) | st.none(), st.binary())
def test_any_table_is_fingerprinted_as_the_reference_does(
    sample: Sample, row_order: bool, nan_is_null: bool, places: int | None, schema: bytes
) -> None:
    first = sample.table.column_names[0]
    rounding = {} if places is None else {first: places}
    result = run(
        sample.table, schema, rounding=rounding, row_order=row_order, nan_is_null=nan_is_null
    )
    columns = sample.columns(rounding, nan_is_null=nan_is_null)
    rows = sample.table.num_rows
    assert result.content == reference.content(columns, rows, schema, row_order=row_order)
    assert result.columns == {column[0]: reference.column(*column) for column in columns}


@pytest.mark.parametrize("row_order", [False, True])
def test_a_table_without_columns_still_has_its_rows(row_order: bool) -> None:
    for rows in (0, 2, 70_000):
        table = pa.table({"a": pa.nulls(rows)}).select([])
        expected = reference.content([], rows, SCHEMA, row_order=row_order)
        assert run(table, row_order=row_order) == (expected, {})


@pytest.mark.parametrize("row_order", [False, True])
def test_a_table_larger_than_a_batch(row_order: bool) -> None:
    rows = 140_000
    values: dict[str, list[object]] = {
        "id": [*range(rows)],
        "odd": [n % 2 == 1 for n in range(rows)],
    }
    columns = [
        (name, logical_type(name, pa.array(column).type), column) for name, column in values.items()
    ]
    expected = reference.content(columns, rows, SCHEMA, row_order=row_order)
    aligned = pa.table(values)
    uneven = pa.table(
        {
            "id": chunked(values["id"], pa.int64(), [*range(0, 3000, 7), 65_537, 139_999]),
            "odd": chunked(values["odd"], pa.bool_(), [1, 65_536, 100_000]),
        }
    )
    for table in (aligned, uneven):
        assert run(table, row_order=row_order).content == expected
    assert run(uneven).columns == {column[0]: reference.column(*column) for column in columns}


def test_only_the_named_column_is_rounded() -> None:
    table = pa.table({"a": [1.234, 5.678], "b": [1.234, 5.678]})
    result = run(table, rounding={"a": 2})
    assert result == run(table.set_column(0, "a", [[1.23, 5.68]]))
    assert result != run(table)


# --- What a change does -------------------------------------------------------------------------

TABLE = pa.table(
    {
        "id": [1, 2, 3, 3],
        "price": [1.5, None, 2.675, 2.675],
        "status": ["new", "paid", "new", "new"],
    }
)


@pytest.mark.parametrize("rows", [[3, 2, 1, 0], [1, 0, 2, 3]])
def test_the_order_of_the_rows_counts_only_when_asked(rows: list[int]) -> None:
    moved = TABLE.take(rows)
    assert run(moved) == run(TABLE)
    assert run(moved, row_order=True).content != run(TABLE, row_order=True).content
    assert run(moved, row_order=True).columns == run(TABLE, row_order=True).columns


def test_exchanging_equal_rows_changes_nothing() -> None:
    assert run(TABLE.take([0, 1, 3, 2]), row_order=True) == run(TABLE, row_order=True)


@pytest.mark.parametrize("row_order", [False, True])
def test_repeated_rows_count(row_order: bool) -> None:
    tables = [TABLE.take([0, 1, 2, 3, *extra]) for extra in ([], [0], [0, 0], [3], [3, 3])]
    assert len({run(table, row_order=row_order).content for table in tables}) == len(tables)


def test_the_order_of_the_columns_is_left_to_the_schema_fingerprint() -> None:
    assert run(TABLE.select(["status", "id", "price"])) == run(TABLE)


def test_exchanging_two_values_of_a_column_changes_only_the_content() -> None:
    swapped = TABLE.set_column(0, "id", [[2, 1, 3, 3]])
    assert run(swapped).columns == run(TABLE).columns
    assert run(swapped).content != run(TABLE).content


@pytest.mark.parametrize("change", [[1, 2, 3, 4], [1, 2, 3, None], ["1", "2", "3", "3"]])
def test_a_change_reaches_only_its_own_column(change: list[object]) -> None:
    before, after = run(TABLE), run(TABLE.set_column(0, "id", [change]))
    assert after.content != before.content
    assert after.columns.items() ^ before.columns.items() == {
        ("id", before.columns["id"]),
        ("id", after.columns["id"]),
    }


def test_a_new_name_changes_the_column_and_the_content() -> None:
    before, after = run(TABLE), run(TABLE.rename_columns(["key", "price", "status"]))
    assert after.content != before.content
    assert after.columns["key"] != before.columns["id"]
    assert after.columns["price"] == before.columns["price"]


@pytest.mark.parametrize("row_order", [False, True])
def test_leaving_out_the_column_fingerprints_keeps_the_content(row_order: bool) -> None:
    without = run(TABLE, row_order=row_order, column_fingerprints=False)
    assert without == (run(TABLE, row_order=row_order).content, {})


def test_the_storage_time_zone_and_scale_make_no_difference() -> None:
    stored = {
        "count": ([1, None], pa.int8(), pa.uint64()),
        "at": ([10**9, 0], pa.timestamp("ns", "UTC"), pa.timestamp("ns", "Asia/Tokyo")),
        "amount": ([Decimal("1.5"), None], pa.decimal128(5, 1), pa.decimal256(50, 9)),
        "text": (["a", ""], pa.string(), pa.string_view()),
    }
    one = pa.table({name: pa.array(values, arrow) for name, (values, arrow, _) in stored.items()})
    other = pa.table({name: pa.array(values, arrow) for name, (values, _, arrow) in stored.items()})
    assert run(one) == run(other)
