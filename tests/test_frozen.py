"""The frozen copy: what is stored of a table, what is refused, and how a copy is checked."""

from __future__ import annotations

import base64
import re
import subprocess
import sys
from decimal import Decimal
from itertools import pairwise
from typing import TYPE_CHECKING, Any, NoReturn

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from hypothesis import given

import reference
from icecrown import accept, freeze, thaw, verify
from icecrown._errors import (
    BaselineFormatError,
    BaselineNotFoundError,
    FrozenCopyError,
    SnapshotNameError,
)
from icecrown._frozen import delete_copy, read_copy, write_copy
from icecrown._soul import Capture, CaptureOptions, capture
from icecrown._store import baseline_path, frozen_path
from icecrown._types import LogicalType, logical_type
from strategies import samples
from test_sources import write_int96
from test_store import tree
from test_types import TYPE_PAIRS, make, sample

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from strategies import Sample

NAN = float("nan")
DAY = 86_400_000
ROW_HASH = "icecrown.row_hash"
ORDERS = pa.table(
    {
        "id": [1, 2, 3, 3],
        "price": [1.234, NAN, None, 2.675],
        "status": ["new", "paid", None, "new"],
    }
)


@pytest.fixture
def store(tmp_path: Path) -> Path:
    """Return the path of a store folder that does not exist yet."""
    return tmp_path / ".icecrown"


def take(table: pa.Table, options: CaptureOptions | None = None) -> Capture:
    return capture(
        table,
        "orders",
        options or CaptureOptions(),
        column_fingerprints=False,
        keep_row_hashes=True,
    )


def stored(store: Path) -> pa.Table:
    """Return the whole content of the file, as pyarrow alone reads it."""
    with frozen_path(store, "orders").open("rb") as file:
        return pq.ParquetFile(file).read(use_threads=False)


def rewrite(store: Path, change: Callable[[pa.Table], pa.Table]) -> None:
    """Change the table in the file of the copy, without a look at the baseline."""
    changed = change(stored(store))
    with frozen_path(store, "orders").open("wb") as file:
        pq.write_table(changed, file)


def round_trip(store: Path, table: pa.Table, options: CaptureOptions | None = None) -> pa.Table:
    """Write a copy and return what is read back, once its content is known to be the same."""
    captured = take(table, options)
    write_copy(store, captured)
    values = read_copy(store, captured.soul).values
    again = take(values, options)
    assert values.column_names == table.column_names
    assert values.num_rows == table.num_rows
    assert again.soul.content_fingerprint == captured.soul.content_fingerprint
    assert again.row_hashes is not None
    assert again.row_hashes.equals(captured.row_hashes)
    return values


# --- What is stored -----------------------------------------------------------------------------

NARROW_DECIMALS = [
    getattr(pa, name)(9, 2) for name in ("decimal32", "decimal64") if hasattr(pa, name)
]
# The rows of the published table, less the one about encoded types.
STORED_AS = {
    pa.string_view(): pa.large_string(),
    pa.binary_view(): pa.large_binary(),
    pa.date64(): pa.date32(),
    pa.time32("s"): pa.time64("us"),
    pa.timestamp("s"): pa.timestamp("ms"),
    pa.timestamp("s", "UTC"): pa.timestamp("ms", "UTC"),
    pa.decimal128(5, -2): pa.decimal256(76, 0),
    pa.decimal256(50, -20): pa.decimal256(76, 0),
}


STORABLE = [
    *TYPE_PAIRS,
    *((LogicalType.DECIMAL, arrow) for arrow in NARROW_DECIMALS),
    (LogicalType.TIMESTAMP_AWARE, pa.timestamp("us", "+05:30")),
]


@pytest.mark.parametrize(("logical", "arrow"), STORABLE, ids=str)
def test_every_type_is_stored_as_published(
    store: Path, logical: LogicalType, arrow: pa.DataType
) -> None:
    values = round_trip(store, pa.table({"a": sample(logical, arrow)}))
    expected = STORED_AS.get(arrow, arrow)
    assert stored(store).schema.types == [expected, pa.binary(32)]
    assert values.schema.types == [expected]
    assert logical_type("a", expected) is logical


@pytest.mark.parametrize("arrow", [pa.decimal128(5, -2), pa.decimal256(50, -20)], ids=str)
def test_a_decimal_with_a_negative_scale_is_stored_as_a_whole_number(
    store: Path, arrow: pa.DataType
) -> None:
    number = Decimal(12).scaleb(-arrow.scale)
    table = pa.table({"a": pa.array([number, None, Decimal(0)], arrow)})
    values = round_trip(store, table)
    assert stored(store).schema.field("a").type == STORED_AS[arrow]
    assert values["a"].to_pylist() == [number, None, 0]


@pytest.mark.parametrize(
    ("values", "arrow", "expected"),
    [
        ([5, None, 5], pa.int64(), pa.int64()),
        (["a", None, "a"], pa.string(), pa.large_string()),
        ([b"a", None, b"a"], pa.binary(), pa.large_binary()),
        ([1.5, None, 1.5], pa.float16(), pa.float64()),
        ([1.5, None, 1.5], pa.float32(), pa.float32()),
        ([DAY, None, DAY], pa.date64(), pa.date32()),
        ([5, None, 5], pa.timestamp("s", "UTC"), pa.timestamp("ms", "UTC")),
        ([Decimal("1.5"), None, Decimal("1.5")], pa.decimal128(5, 1), pa.decimal128(5, 1)),
    ],
    ids=str,
)
@pytest.mark.parametrize("encoding", ["dictionary", "runs"])
def test_an_encoded_column_is_stored_as_its_values(
    store: Path, values: list[object], arrow: pa.DataType, expected: pa.DataType, encoding: str
) -> None:
    plain = make(values, arrow).chunk(0)
    # Not `dictionary_encode` and `run_end_encode`, which pyarrow 18 lacks for float16.
    if encoding == "dictionary":
        indices = pa.array([0, None, 0], pa.int8())
        encoded = pa.DictionaryArray.from_arrays(indices, plain.slice(0, 1))
    else:
        encoded = pa.RunEndEncodedArray.from_arrays(pa.array([1, 2, 3], pa.int32()), plain)
    assert encoded.type != arrow
    round_trip(store, pa.table({"a": encoded}))
    assert stored(store).schema.types == [expected, pa.binary(32)]
    assert stored(store).column("a").equals(make(values, arrow).cast(expected))


@pytest.mark.parametrize(
    ("count", "arrow", "kept"),
    [
        (2**31 - 1, pa.time32("s"), (2**31 - 1) * 10**6),
        (-(2**31), pa.time32("s"), -(2**31) * 10**6),
        ((2**31 - 1) * DAY, pa.date64(), 2**31 - 1),
        (-(2**31) * DAY, pa.date64(), -(2**31)),
        ((2**63 - 1) // 1000, pa.timestamp("s"), (2**63 - 1) // 1000 * 1000),
        (-(2**63 // 1000), pa.timestamp("s", "UTC"), -(2**63 // 1000) * 1000),
        (2**63 - 1, pa.timestamp("ns"), 2**63 - 1),
        (-(2**63), pa.duration("s"), -(2**63)),
    ],
    ids=str,
)
def test_the_last_value_that_fits_is_stored(
    store: Path, count: int, arrow: pa.DataType, kept: int
) -> None:
    round_trip(store, pa.table({"a": make([count, None], arrow)}))
    column = stored(store).column("a").chunk(0)
    counts = column.view(pa.int32() if column.type.bit_width == 32 else pa.int64())
    assert counts.to_pylist() == [kept, None]


def test_the_widest_whole_decimal_is_stored(store: Path) -> None:
    digits = pa.array([Decimal("9" * 38)], pa.decimal128(38, 0))
    values = round_trip(store, pa.table({"a": digits.view(pa.decimal128(38, -38))}))
    assert values["a"].to_pylist() == [Decimal("9" * 38 + "0" * 38)]


@pytest.mark.parametrize("nan_is_null", [True, False])
def test_the_values_are_stored_before_rounding_and_a_nan_as_one(
    store: Path, nan_is_null: bool
) -> None:
    options = CaptureOptions(rounding={"price": 1}, nan_is_null=nan_is_null)
    values = round_trip(store, ORDERS, options)
    for table in (stored(store), values):
        # As text, because a NaN is not equal to itself.
        assert str(table["price"].to_pylist()) == "[1.234, nan, None, 2.675]"


def test_the_stored_row_hashes_are_those_of_the_reference(store: Path) -> None:
    round_trip(store, ORDERS, CaptureOptions(rounding={"price": 1}))
    price = [reference.rounded(1.234, 1), None, None, reference.rounded(2.675, 1)]
    columns = [
        ("id", LogicalType.INTEGER, ORDERS["id"].to_pylist()),
        ("price", LogicalType.FLOAT, price),
        ("status", LogicalType.STRING, ORDERS["status"].to_pylist()),
    ]
    assert stored(store).column_names == ["id", "price", "status", ROW_HASH]
    assert stored(store)[ROW_HASH].to_pylist() == reference.row_hashes(columns, 4)


def test_declared_types_are_stored_and_come_back(store: Path) -> None:
    table = pa.table(
        {
            "whole": [1.0, NAN, None],
            "day": make([0, 20_000, None], pa.date32()),
            "at": make([0, 20_000, None], pa.date32()),
            "text": ["a", "", None],
            "amount": [100, 1200, None],
            "left": [1, 2, 3],
        }
    )
    schema = {
        "whole": pa.int8(),
        "day": pa.date64(),
        "at": pa.timestamp("s"),
        "text": pa.string_view(),
        "amount": pa.decimal128(5, -2),
    }
    values = round_trip(store, table, CaptureOptions(schema=schema))
    assert values.schema.types == [*schema.values(), pa.int64()]
    assert stored(store).schema.types == [
        *(pa.int8(), pa.date32(), pa.timestamp("ms"), pa.large_string(), pa.decimal256(76, 0)),
        *(pa.int64(), pa.binary(32)),
    ]
    assert values["whole"].to_pylist() == [1, None, None]
    assert values["amount"].to_pylist() == [100, 1200, None]


@pytest.mark.parametrize(
    "table",
    [
        ORDERS[:0],
        pa.table({"a": pa.chunked_array([], pa.date64())}),
        ORDERS.select([]),
        pa.table({}),
        pa.table({"": [1, None], "a.b": ["x", "y"], "a": [1.5, 2.5], "\u00e9\n": [True, None]}),
    ],
    ids=["no-rows", "no-chunks", "no-columns", "nothing", "odd-names"],
)
def test_an_unusual_table_is_stored(store: Path, table: pa.Table) -> None:
    round_trip(store, table)
    assert stored(store).column_names == [*table.column_names, ROW_HASH]


@pytest.mark.parametrize("row_order", [False, True])
@pytest.mark.parametrize("column_order", [False, True])
def test_the_order_of_rows_and_columns_is_kept(
    store: Path, row_order: bool, column_order: bool
) -> None:
    table = ORDERS.select(["status", "id"]).take([3, 1, 0, 2])
    options = CaptureOptions(row_order=row_order, column_order=column_order)
    assert round_trip(store, table, options).to_pydict() == table.to_pydict()


def test_a_table_larger_than_a_batch_is_stored(store: Path) -> None:
    rows = 140_000
    whole = pa.table({"id": range(rows), "day": make([DAY] * rows, pa.date64())})
    bounds = [0, 1, 65_537, 100_000, rows]
    table = pa.concat_tables([whole[start:end] for start, end in pairwise(bounds)])
    assert round_trip(store, table)["id"].to_pylist() == list(range(rows))


@given(one=samples())
def test_any_table_comes_back_with_its_fingerprint(
    tmp_path_factory: pytest.TempPathFactory, one: Sample
) -> None:
    # Not the fixture `store`, which all the examples would share.
    round_trip(tmp_path_factory.mktemp("store"), one.table)


def test_no_metadata_is_stored(store: Path) -> None:
    field = pa.field("key", pa.binary(16), metadata={"comment": "ann@example.org"})
    schema = pa.schema([field], metadata={"pandas": "{}"})
    captured = take(pa.table([pa.array([b"k" * 16, None], pa.binary(16))], schema=schema))
    assert captured.values.schema.metadata
    write_copy(store, captured)
    table = stored(store)
    assert table.schema.metadata is None
    assert [one.metadata for one in table.schema] == [None, None]
    assert table.schema.types == [pa.binary(16), pa.binary(32)]
    with frozen_path(store, "orders").open("rb") as file:
        assert list(pq.ParquetFile(file).metadata.metadata) == [b"ARROW:schema"]
    assert read_copy(store, captured.soul).values.schema.types == [pa.binary(16)]


# --- Refusing to write --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("column", "shown"),
    [
        (make([2**31 * DAY], pa.date64()), "date32[day]"),
        (make([-(2**31 + 1) * DAY], pa.date64()), "date32[day]"),
        (make([2**63 // 1000 + 1], pa.timestamp("s")), "timestamp[ms]"),
        (make([-(2**63)], pa.timestamp("s", "UTC")), "timestamp[ms, tz=UTC]"),
        (
            pa.array([Decimal(12345678901234567)], pa.decimal128(38, 0)).view(
                pa.decimal128(38, -60)
            ),
            "decimal256(76, 0)",
        ),
    ],
    ids=["date-high", "date-low", "timestamp-high", "timestamp-low", "decimal"],
)
def test_a_value_that_does_not_fit_is_refused_and_not_shown(
    store: Path, column: Any, shown: str
) -> None:
    captured = take(pa.table({"id": [1], "amount": column}))
    with pytest.raises(FrozenCopyError) as caught:
        write_copy(store, captured)
    message = str(caught.value)
    for part in (f'Column "amount" has the type {column.type}', shown, "without a copy"):
        assert part in message
    assert "declared" not in message
    assert not re.search(r"\d{5}", message)
    assert caught.value.__suppress_context__
    assert not store.exists()


@pytest.mark.parametrize(
    "arrow", [pa.binary(0), pa.decimal128(5, 10), pa.decimal256(5, 6)], ids=str
)
def test_a_type_that_parquet_cannot_hold_is_refused(store: Path, arrow: pa.DataType) -> None:
    captured = take(pa.table({"id": [1, 2], "amount": pa.nulls(2, arrow)}))
    with pytest.raises(FrozenCopyError) as caught:
        write_copy(store, captured)
    message = str(caught.value)
    for part in (f'Column "amount" has the type {arrow}', "Parquet", "without a copy"):
        assert part in message
    assert not store.exists()


def test_a_table_with_a_column_named_as_the_row_hashes_is_refused(store: Path) -> None:
    captured = take(pa.table({"id": [1], ROW_HASH: ["zebra"]}))
    with pytest.raises(FrozenCopyError) as caught:
        write_copy(store, captured)
    message = str(caught.value)
    for part in (f'"{ROW_HASH}"', "Rename the column", "without a copy"):
        assert part in message
    assert "zebra" not in message
    assert not store.exists()


# --- Reading ------------------------------------------------------------------------------------


def refused(store: Path, captured: Capture) -> str:
    """Return the message with which the copy is refused, once it is known to name the file."""
    with pytest.raises(FrozenCopyError) as caught:
        read_copy(store, captured.soul)
    message = str(caught.value)
    assert str(frozen_path(store, "orders")) in message
    assert "accept the snapshot again with a frozen copy" in message
    return message


def test_a_missing_copy_is_refused(store: Path) -> None:
    captured = take(ORDERS)
    assert 'No frozen copy for snapshot "orders"' in refused(store, captured)
    assert not store.exists()


def with_a_damaged_name(data: bytes) -> bytes:
    return data.replace(b"status", b"\xfftatus")


@pytest.mark.parametrize(
    "damage",
    [
        lambda _: b"",
        lambda _: b"id,price\n1,1.234\n",
        lambda data: data[:-10],
        lambda data: data[: len(data) // 2] + data[-8:],
        with_a_damaged_name,
    ],
    ids=["empty", "text", "cut-off", "half", "name"],
)
def test_a_file_that_is_not_parquet_is_refused(
    store: Path, damage: Callable[[bytes], bytes]
) -> None:
    captured = take(ORDERS)
    write_copy(store, captured)
    path = frozen_path(store, "orders")
    path.write_bytes(damage(path.read_bytes()))
    assert "cannot be read as a Parquet file" in refused(store, captured)


def test_a_damaged_time_zone_is_refused(store: Path) -> None:
    captured = take(pa.table({"at": make([1, None], pa.timestamp("us", "Europe/Paris"))}))
    write_copy(store, captured)

    def damaged(schema: re.Match[bytes]) -> bytes:
        plain = base64.b64decode(schema[0])
        assert plain.count(b"Europe/Paris") == 1
        return base64.b64encode(plain.replace(b"Europe/Paris", b"\xffurope/Paris"))

    # The Arrow schema is in the file in base64, and starts with four bytes of ff.
    path = frozen_path(store, "orders")
    data, count = re.subn(rb"/////[A-Za-z0-9+/]+=*", damaged, path.read_bytes())
    assert count == 1
    path.write_bytes(data)
    assert "cannot be captured" in refused(store, captured)


def replaced(name: str, values: object) -> Callable[[pa.Table], pa.Table]:
    return lambda table: table.set_column(table.column_names.index(name), name, values)


def rehashed(change: Callable[[pa.ChunkedArray], object]) -> Callable[[pa.Table], pa.Table]:
    def with_changed_hashes(table: pa.Table) -> pa.Table:
        return replaced(ROW_HASH, change(table[ROW_HASH]))(table)

    return with_changed_hashes


COLUMNS = "its columns are not those of the baseline"
CONTENT = "its values have another content fingerprint"
HASHES = "its row hashes are not those of its rows"
UNFIT = "its values cannot be captured with the options of the baseline"


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (replaced("id", [[1, 2, 3, 4]]), CONTENT),
        (replaced("id", [["1", "2", "3", "3"]]), UNFIT),
        (replaced("id", [[1, 2, 3, 98765]]), UNFIT),
        (replaced("status", [[["new"], [], [], []]]), UNFIT),
        (lambda table: table[:3], CONTENT),
        (rehashed(lambda hashes: hashes.take([1, 0, 2, 3])), HASHES),
        (rehashed(lambda _: pa.nulls(4, pa.binary(32))), HASHES),
        (rehashed(lambda hashes: hashes.cast(pa.binary())), HASHES),
        (rehashed(lambda _: [[1, 2, 3, 4]]), HASHES),
        (lambda table: table.drop_columns([ROW_HASH]), COLUMNS),
        (lambda table: table.select(["price", "id", "status", ROW_HASH]), COLUMNS),
        (lambda table: table.select([ROW_HASH, "id", "price", "status"]), COLUMNS),
        (lambda table: table.select(["id", "price", ROW_HASH]), COLUMNS),
        (lambda table: table.select([0, 0, 1, 2, 3]), COLUMNS),
        (lambda table: table.rename_columns(["id", "cost", "status", ROW_HASH]), COLUMNS),
    ],
    ids=[
        *("value", "type", "too-large", "nested", "fewer-rows"),
        *("hash-moved", "hash-null", "hash-type", "hash-numbers", "hash-absent"),
        *("reordered", "hash-first", "column-absent", "duplicate", "renamed"),
    ],
)
def test_a_copy_that_is_not_that_of_the_baseline_is_refused(
    store: Path, change: Callable[[pa.Table], pa.Table], problem: str
) -> None:
    captured = take(ORDERS, CaptureOptions(schema={"id": pa.int8()}))
    write_copy(store, captured)
    rewrite(store, change)
    message = refused(store, captured)
    assert problem in message
    assert "branch switch" in message
    assert "98765" not in message


# --- Thawing ------------------------------------------------------------------------------------


def contents(store: Path) -> dict[str, tuple[bytes, int]]:
    """Return the bytes and the time of change of each file of the store folder."""
    return {
        path.relative_to(store).as_posix(): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in store.rglob("*")
        if path.is_file()
    }


@pytest.mark.parametrize(("logical", "arrow"), STORABLE, ids=str)
def test_every_type_thaws(store: Path, logical: LogicalType, arrow: pa.DataType) -> None:
    table = pa.table({"a": sample(logical, arrow)})
    freeze(table, "orders", frozen_copy=True, directory=store)
    before = contents(store)
    thawed = thaw("orders", directory=store)
    # The stored type, and in it the values that pyarrow itself reads from the file.
    assert thawed.equals(stored(store).drop_columns([ROW_HASH]))
    assert logical_type("a", thawed.schema.types[0]) is logical
    assert verify(thawed, "orders", directory=store)
    assert contents(store) == before


@pytest.mark.parametrize(
    "table",
    [ORDERS, ORDERS[:0], ORDERS.select([]), pa.table({})],
    ids=["repeated-row", "no-rows", "no-columns", "nothing"],
)
def test_a_thawed_table_is_the_one_that_was_frozen(store: Path, table: pa.Table) -> None:
    soul = freeze(table, "orders", frozen_copy=True, directory=str(store))
    thawed = thaw("orders", directory=str(store))
    assert thawed.column_names == table.column_names
    assert thawed.num_rows == table.num_rows
    # As text, because a NaN is not equal to itself.
    assert str(thawed.to_pydict()) == str(table.to_pydict())
    assert verify(thawed, "orders", directory=store)
    again = accept(thawed, "orders", directory=store)
    assert again.content_fingerprint == soul.content_fingerprint


def test_thawing_uses_the_options_of_the_baseline(store: Path) -> None:
    schema = pa.schema({"id": pa.int8()})
    table = ORDERS.append_column("rate", pa.array([0.123, 1.0, 2.0, 3.0]))
    options: dict[str, Any] = {"row_order": True, "rounding": {"rate": 1}}
    freeze(table, "orders", schema=schema, **options, frozen_copy=True, directory=store)
    thawed = thaw("orders", directory=store)
    assert thawed.schema.field("id").type == pa.int8()
    # From before rounding.
    assert thawed["rate"].to_pylist() == [0.123, 1.0, 2.0, 3.0]
    assert verify(thawed, "orders", directory=store)


def test_the_store_folder_is_the_default(store: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(store.parent)
    freeze(ORDERS, "orders", frozen_copy=True)
    assert thaw("orders").column_names == ORDERS.column_names


def test_what_a_thawed_table_has_lost(store: Path) -> None:
    field = pa.field("id", pa.int64(), nullable=False, metadata={"comment": "a"})
    table = pa.table([pa.array([1])], schema=pa.schema([field], metadata={"comment": "b"}))
    freeze(table, "orders", frozen_copy=True, directory=store)
    schema = thaw("orders", directory=store).schema
    assert schema.metadata is None
    assert schema.field("id").metadata is None
    assert schema.field("id").nullable


def test_what_the_check_of_a_copy_cannot_notice(store: Path) -> None:
    freeze(ORDERS, "orders", rounding={"price": 1}, frozen_copy=True, directory=store)
    rewrite(store, replaced("price", [[1.2, None, NAN, 2.7]]))
    assert str(thaw("orders", directory=store)["price"].to_pylist()) == "[1.2, None, nan, 2.7]"
    rewrite(store, replaced("price", [[1.3, None, NAN, 2.7]]))
    with pytest.raises(FrozenCopyError, match=CONTENT):
        thaw("orders", directory=store)
    accept(ORDERS, "orders", nan_is_null=False, directory=store)
    rewrite(store, replaced("price", [[1.234, None, None, 2.675]]))
    with pytest.raises(FrozenCopyError, match=CONTENT):
        thaw("orders", directory=store)


def test_the_check_of_a_copy_cannot_notice_another_zero_or_scale(store: Path) -> None:
    table = pa.table({"x": [0.0], "price": pa.array([Decimal("1.5")], pa.decimal128(5, 1))})
    freeze(table, "orders", frozen_copy=True, directory=store)
    rewrite(store, replaced("x", [[-0.0]]))
    rewrite(store, replaced("price", pa.array([Decimal("1.50")], pa.decimal128(5, 2))))
    assert str(thaw("orders", directory=store).to_pylist()) == (
        "[{'x': -0.0, 'price': Decimal('1.50')}]"
    )


@pytest.mark.parametrize("row_order", [False, True])
def test_only_a_baseline_with_the_row_order_notices_another_one(
    store: Path, row_order: bool
) -> None:
    turned = ORDERS.take([3, 2, 1, 0])
    freeze(turned, "orders", row_order=row_order, frozen_copy=True, directory=store)
    other = frozen_path(store, "orders").read_bytes()
    accept(ORDERS, "orders", directory=store)
    frozen_path(store, "orders").write_bytes(other)
    if row_order:
        with pytest.raises(FrozenCopyError, match=CONTENT):
            thaw("orders", directory=store)
    else:
        assert thaw("orders", directory=store)["id"].to_pylist() == [3, 3, 2, 1]


@pytest.mark.parametrize("name", ["Orders", "", "con", 1])
def test_thawing_checks_the_name(store: Path, name: Any) -> None:
    with pytest.raises(SnapshotNameError):
        thaw(name, directory=store)
    assert not store.exists()


def test_thawing_needs_a_baseline(store: Path) -> None:
    with pytest.raises(BaselineNotFoundError, match="there is no file"):
        thaw("orders", directory=store)
    assert not store.exists()
    # Not even a copy that is there is returned without one.
    write_copy(store, take(ORDERS))
    with pytest.raises(BaselineNotFoundError, match="there is no file"):
        thaw("orders", directory=store)


@pytest.mark.parametrize(
    ("old", "new"),
    [("{", "["), ('"store_format": 1', '"store_format": 99'), ('"rounding": {}', '"rounding": 1')],
    ids=["not-json", "version", "option"],
)
def test_thawing_needs_a_baseline_that_can_be_read(store: Path, old: str, new: str) -> None:
    freeze(ORDERS, "orders", frozen_copy=True, directory=store)
    path = baseline_path(store, "orders")
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new, 1), encoding="utf-8")
    with pytest.raises(BaselineFormatError):
        thaw("orders", directory=store)


def test_thawing_needs_the_copy_of_the_baseline(store: Path) -> None:
    def refusal() -> str:
        before = contents(store)
        with pytest.raises(FrozenCopyError) as caught:
            thaw("orders", directory=store)
        assert contents(store) == before
        return str(caught.value)

    freeze(ORDERS, "orders", directory=store)
    assert 'No frozen copy for snapshot "orders": there is no file' in refusal()
    path = frozen_path(store, "orders")
    path.parent.mkdir()
    path.write_bytes(b"id,price\n1,1.234\n")
    assert "cannot be read as a Parquet file" in refusal()
    # The copy of another table, as a branch switch leaves it.
    write_copy(store, take(ORDERS[:3]))
    assert CONTENT in refusal()
    write_copy(store, take(ORDERS))
    rewrite(store, rehashed(lambda hashes: hashes.take([1, 0, 2, 3])))
    assert HASHES in refusal()


WITHOUT_PANDAS = """
import sys


class NoPandas:
    def find_spec(self, name, path=None, target=None):
        if name == "pandas":
            raise ModuleNotFoundError(name)


# pyarrow itself imports pandas where it is installed, so it has to look as if it were not.
sys.meta_path.insert(0, NoPandas())
import icecrown

assert icecrown.thaw("orders", directory=sys.argv[1]).num_rows == 4
assert "pandas" not in sys.modules
"""


def test_a_file_is_read_without_a_pre_buffer(
    store: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # It would hold the raw bytes of the file beside the table, which no result shows.
    freeze(ORDERS, "orders", frozen_copy=True, directory=store)
    legacy = tmp_path / "legacy.parquet"
    write_int96(legacy, [(0, 0)])
    opened: list[object] = []
    original = pq.ParquetFile

    def spy(*args: Any, **options: Any) -> pq.ParquetFile:
        opened.append(options.get("pre_buffer"))
        return original(*args, **options)

    monkeypatch.setattr(pq, "ParquetFile", spy)
    thaw("orders", directory=store)
    verify(frozen_path(store, "orders"), "orders", directory=store)
    assert opened == [False, False]
    freeze(legacy, "legacy", directory=store)  # INT96 is read a second time, in seconds
    assert opened == [False] * 4


def test_thawing_needs_no_pandas(store: Path) -> None:
    freeze(ORDERS, "orders", frozen_copy=True, directory=store)
    subprocess.run([sys.executable, "-c", WITHOUT_PANDAS, str(store)], check=True)


# --- Replacing and deleting ---------------------------------------------------------------------


def test_a_copy_is_replaced(store: Path) -> None:
    write_copy(store, take(ORDERS))
    other = take(ORDERS[:2])
    write_copy(store, other)
    assert read_copy(store, other.soul).values.num_rows == 2
    assert tree(store) == [".gitignore", "frozen", "frozen/orders.parquet"]


def test_a_failed_write_keeps_the_earlier_copy(
    store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(_: pa.Table, file: Any) -> NoReturn:
        file.write(b"half")
        msg = "disk full"
        raise OSError(msg)

    captured = take(ORDERS)
    write_copy(store, captured)
    with monkeypatch.context() as patch:
        patch.setattr(pq, "write_table", fail)
        with pytest.raises(OSError, match="disk full"):
            write_copy(store, take(ORDERS[:2]))
    assert read_copy(store, captured.soul).values.num_rows == 4
    assert tree(store) == [".gitignore", "frozen", "frozen/orders.parquet"]


def test_a_refused_write_keeps_the_earlier_copy(store: Path) -> None:
    captured = take(ORDERS)
    write_copy(store, captured)
    with pytest.raises(FrozenCopyError):
        write_copy(store, take(pa.table({ROW_HASH: [1]})))
    assert read_copy(store, captured.soul).values.num_rows == 4


def test_only_the_named_copy_is_deleted(store: Path) -> None:
    write_copy(store, take(ORDERS))
    delete_copy(store, "customers")
    assert tree(store) == [".gitignore", "frozen", "frozen/orders.parquet"]
    delete_copy(store, "orders")
    assert tree(store) == [".gitignore", "frozen"]
    delete_copy(store, "orders")


def test_deleting_creates_nothing(store: Path) -> None:
    delete_copy(store, "orders")
    assert not store.exists()


def test_every_function_checks_the_name(store: Path) -> None:
    captured = capture(
        ORDERS, "../orders", CaptureOptions(), column_fingerprints=False, keep_row_hashes=True
    )
    with pytest.raises(SnapshotNameError):
        write_copy(store, captured)
    with pytest.raises(SnapshotNameError):
        read_copy(store, captured.soul)
    with pytest.raises(SnapshotNameError):
        delete_copy(store, "../orders")
    assert not store.exists()
