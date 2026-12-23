"""Row hashes, and the fingerprints of the schema, the content and each column."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from itertools import pairwise
from typing import TYPE_CHECKING, NamedTuple

import pyarrow as pa  # type: ignore[import-untyped]  # pyarrow ships no type information
import pytest
from hypothesis import given
from hypothesis import strategies as st

import reference
from icecrown._canon import encode
from icecrown._fingerprint import ColumnFingerprint, Fingerprints, fingerprint, row_hashes
from icecrown._types import LogicalType, logical_type

if TYPE_CHECKING:
    from collections.abc import Sequence

NAN = float("nan")
PUBLISHED = dict(reference.published("A table"))
VECTOR_TABLE = pa.table({"name": ["ann", "bob", None], "id": [1, 2, 2]})

in_every_order = pytest.mark.parametrize(
    ("row_order", "column_order"), [(False, False), (False, True), (True, False), (True, True)]
)


def run(
    table: pa.Table,
    *,
    rounding: dict[str, int] | None = None,
    row_order: bool = False,
    column_order: bool = False,
    nan_is_null: bool = True,
    column_fingerprints: bool = True,
    keep_row_hashes: bool = False,
) -> Fingerprints:
    """Fingerprint a table with the default options but for those given."""
    return fingerprint(
        table,
        rounding=rounding or {},
        row_order=row_order,
        column_order=column_order,
        nan_is_null=nan_is_null,
        column_fingerprints=column_fingerprints,
        keep_row_hashes=keep_row_hashes,
    )


def by_column(result: Fingerprints) -> dict[str, str | None]:
    return {column.name: column.fingerprint for column in result.columns}


# --- Published vectors --------------------------------------------------------------------------


def test_the_fingerprints_are_the_published_vectors() -> None:
    cells = {name: encode(name, VECTOR_TABLE[name].chunk(0)) for name in ("name", "id")}
    hashes = row_hashes(cells, 3)
    default, in_table_order = run(VECTOR_TABLE), run(VECTOR_TABLE, column_order=True)
    computed = {
        **{f"Row hash {row}": one.hex() for row, one in enumerate(hashes, start=1)},
        "Sum of the row hashes": reference.total(hashes).hex(),
        "Schema fingerprint": default.schema,
        "Schema fingerprint, column_order": in_table_order.schema,
        "Content fingerprint": default.content,
        "Content fingerprint, row_order": run(VECTOR_TABLE, row_order=True).content,
        "Content fingerprint, column_order": in_table_order.content,
        "Content fingerprint, row_order and column_order": run(
            VECTOR_TABLE, row_order=True, column_order=True
        ).content,
        "Column fingerprint of id": by_column(default)["id"],
        "Column fingerprint of name": by_column(default)["name"],
        "Content fingerprint of the same columns with no rows": run(VECTOR_TABLE[:0]).content,
    }
    # test_canon.py checks every row whose item starts with "Cell", so no row is left unchecked.
    others = {item for item in PUBLISHED if item.startswith("Cell")}
    assert computed == {item: one for item, one in PUBLISHED.items() if item not in others}


def test_the_columns_are_described_in_table_order() -> None:
    result = run(VECTOR_TABLE)
    assert result.row_count == 3
    assert [(one.name, one.logical_type, one.has_nulls) for one in result.columns] == [
        ("name", LogicalType.STRING, True),
        ("id", LogicalType.INTEGER, False),
    ]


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


def expected(
    columns: Sequence[reference.Column], rows: int, *, row_order: bool, column_order: bool
) -> Fingerprints:
    """Return what the reference computes, in the shape of the package's result."""
    return Fingerprints(
        reference.schema(columns, column_order=column_order).hex(),
        reference.content(columns, rows, row_order=row_order, column_order=column_order).hex(),
        rows,
        tuple(
            ColumnFingerprint(
                name, logical, None in values, reference.column(name, logical, values).hex()
            )
            for name, logical, values in columns
        ),
        None,
    )


@given(samples(), st.booleans(), st.booleans(), st.booleans(), st.integers(0, 15) | st.none())
def test_any_table_is_fingerprinted_as_the_reference_does(
    sample: Sample, row_order: bool, column_order: bool, nan_is_null: bool, places: int | None
) -> None:
    rounding = {} if places is None else {sample.table.column_names[0]: places}
    result = run(
        sample.table,
        rounding=rounding,
        row_order=row_order,
        column_order=column_order,
        nan_is_null=nan_is_null,
    )
    columns = sample.columns(rounding, nan_is_null=nan_is_null)
    assert result == expected(
        columns, sample.table.num_rows, row_order=row_order, column_order=column_order
    )


@in_every_order
def test_a_table_without_columns_still_has_its_rows(row_order: bool, column_order: bool) -> None:
    for rows in (0, 2, 70_000):
        table = pa.table({"a": pa.nulls(rows)}).select([])
        assert run(table, row_order=row_order, column_order=column_order) == expected(
            [], rows, row_order=row_order, column_order=column_order
        )


@pytest.mark.parametrize("row_order", [False, True])
def test_a_table_larger_than_a_batch(row_order: bool) -> None:
    rows = 140_000
    values: dict[str, list[object]] = {
        "id": [*range(rows)],
        # The only missing value is in the second of the three batches.
        "odd": [None if n == 100_000 else n % 2 == 1 for n in range(rows)],
    }
    columns = [
        ("id", LogicalType.INTEGER, values["id"]),
        ("odd", LogicalType.BOOLEAN, values["odd"]),
    ]
    aligned = pa.table(values)
    uneven = pa.table(
        {
            "id": chunked(values["id"], pa.int64(), [*range(0, 3000, 7), 65_537, 139_999]),
            "odd": chunked(values["odd"], pa.bool_(), [1, 65_536, 100_000]),
        }
    )
    result = run(aligned, row_order=row_order)
    assert result == expected(columns, rows, row_order=row_order, column_order=False)
    assert run(uneven, row_order=row_order) == result


@given(samples(), st.booleans(), st.booleans(), st.integers(0, 15) | st.none())
def test_the_row_hashes_are_those_of_the_reference(
    sample: Sample, row_order: bool, nan_is_null: bool, places: int | None
) -> None:
    rounding = {} if places is None else {sample.table.column_names[0]: places}
    result = run(
        sample.table,
        rounding=rounding,
        row_order=row_order,
        nan_is_null=nan_is_null,
        keep_row_hashes=True,
    )
    columns = sample.columns(rounding, nan_is_null=nan_is_null)
    rows = sample.table.num_rows
    assert result.row_hashes is not None
    assert result.row_hashes.type == pa.binary(32)
    assert result.row_hashes.to_pylist() == reference.row_hashes(columns, rows)
    without = expected(columns, rows, row_order=row_order, column_order=False)
    assert replace(result, row_hashes=None) == without


def test_the_row_hashes_of_more_than_one_batch_are_in_table_order() -> None:
    rows = 140_000
    result = run(pa.table({"id": pa.array(range(rows))}), keep_row_hashes=True)
    columns = [("id", LogicalType.INTEGER, range(rows))]
    assert result.row_hashes is not None
    assert result.row_hashes.to_pylist() == reference.row_hashes(columns, rows)


@pytest.mark.parametrize("rows", [0, 2, 70_000])
def test_a_table_without_columns_has_a_hash_for_each_row(rows: int) -> None:
    result = run(pa.table({"a": pa.nulls(rows)}).select([]), keep_row_hashes=True)
    assert result.row_hashes is not None
    assert result.row_hashes.type == pa.binary(32)
    assert result.row_hashes.to_pylist() == [reference.digest("row", b"")] * rows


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
    before, after = run(TABLE, row_order=True), run(moved, row_order=True)
    assert after.content != before.content
    assert (after.schema, after.columns) == (before.schema, before.columns)


def test_exchanging_equal_rows_changes_nothing() -> None:
    assert run(TABLE.take([0, 1, 3, 2]), row_order=True) == run(TABLE, row_order=True)


@pytest.mark.parametrize("row_order", [False, True])
def test_repeated_rows_count(row_order: bool) -> None:
    tables = [TABLE.take([0, 1, 2, 3, *extra]) for extra in ([], [0], [0, 0], [3], [3, 3])]
    assert len({run(table, row_order=row_order).content for table in tables}) == len(tables)


def test_the_order_of_the_columns_counts_only_when_asked() -> None:
    moved = TABLE.select(["status", "id", "price"])
    before, after = run(TABLE), run(moved)
    assert (after.schema, after.content) == (before.schema, before.content)
    assert by_column(after) == by_column(before)
    before, after = run(TABLE, column_order=True), run(moved, column_order=True)
    assert after.schema != before.schema
    assert after.content != before.content
    assert by_column(after) == by_column(before)


def test_exchanging_two_values_of_a_column_changes_only_the_content() -> None:
    before, after = run(TABLE), run(TABLE.set_column(0, "id", [[2, 1, 3, 3]]))
    assert after.content != before.content
    assert (after.schema, after.columns) == (before.schema, before.columns)


@pytest.mark.parametrize(
    ("name", "values", "same_schema"),
    [
        ("id", [1, 2, 3, 4], True),
        ("id", [1, 2, 3, None], True),
        ("id", ["1", "2", "3", "3"], False),
        ("key", [1, 2, 3, 3], False),
    ],
    ids=["value", "missing", "type", "name"],
)
def test_a_change_reaches_only_its_own_column(
    name: str, values: list[object], same_schema: bool
) -> None:
    before, after = run(TABLE), run(TABLE.set_column(0, name, [values]))
    assert (after.schema == before.schema) is same_schema
    assert after.content != before.content
    assert after.columns[0].fingerprint != before.columns[0].fingerprint
    assert after.columns[1:] == before.columns[1:]


def test_the_type_of_a_column_without_values_counts() -> None:
    whole, text = (run(pa.table({"a": pa.nulls(2, arrow)})) for arrow in (pa.int64(), pa.string()))
    assert whole.schema != text.schema
    assert whole.content != text.content
    assert by_column(whole) != by_column(text)


@in_every_order
def test_leaving_out_the_column_fingerprints_changes_nothing_else(
    row_order: bool, column_order: bool
) -> None:
    full = run(TABLE, row_order=row_order, column_order=column_order)
    without = run(TABLE, row_order=row_order, column_order=column_order, column_fingerprints=False)
    assert without == replace(
        full, columns=tuple(replace(column, fingerprint=None) for column in full.columns)
    )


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


@pytest.mark.parametrize("column_fingerprints", [False, True])
@pytest.mark.parametrize(
    ("values", "nan_is_null", "has_nulls"),
    [
        ([1.0, None], False, True),
        ([1.0, NAN], True, True),
        ([1.0, NAN], False, False),
        ([1.0, 2.0], True, False),
        ([None, None], True, True),
        ([], True, False),
    ],
)
def test_a_column_has_nulls_when_a_value_counts_as_missing(
    values: list[object], nan_is_null: bool, has_nulls: bool, column_fingerprints: bool
) -> None:
    table = pa.table({"a": pa.array(values, pa.float64())})
    result = run(table, nan_is_null=nan_is_null, column_fingerprints=column_fingerprints)
    assert result.columns[0].has_nulls is has_nulls
