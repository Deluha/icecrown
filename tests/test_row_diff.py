"""The row diff: how rows are matched, what counts as a difference, and what is refused."""

from __future__ import annotations

from collections import Counter
from dataclasses import FrozenInstanceError
from decimal import Decimal
from typing import TYPE_CHECKING, Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from hypothesis import given
from hypothesis import strategies as st

import strategies
from icecrown import (
    ConfigError,
    FindingKind,
    FrozenCopyError,
    OptionError,
    Severity,
    SourceError,
    TableDiff,
    UnsupportedDataError,
    _row_diff,
    diff,
    freeze,
    verify,
)
from icecrown._soul import CaptureOptions

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence
    from pathlib import Path

NAN = float("nan")
BREAKING, WARNING, INFO = Severity.BREAKING, Severity.WARNING, Severity.INFO
KEYLESS_NOTE = "  note: without a key, rows are only counted; a key tells which rows changed"
ORDERS = pa.table(
    {
        "id": [1, 2, 3, 4],
        "amount": [1.5, 2.5, 3.5, 4.5],
        "status": ["new", "paid", "new", "sent"],
    }
)
# The first row is gone, the second and the fourth changed, and two rows are new.
CHANGED = pa.table(
    {
        "id": [6, 4, 3, 2, 5],
        "amount": [6.5, 4.75, 3.5, 2.5, 5.5],
        "status": ["new", "sent", "new", "gone", "new"],
    }
)


@pytest.fixture(autouse=True)
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ICECROWN_DB_URL", raising=False)
    return tmp_path


def counts(found: TableDiff) -> tuple[int | None, int | None, int | None]:
    return found.rows_added, found.rows_removed, found.rows_changed


def keys(found: TableDiff) -> list[list[dict[str, object]]]:
    """Return the keys of the rows added, removed and changed."""
    tables = (found.added, found.removed, found.changed)
    return [table.to_pylist() for table in tables if table is not None]


def kinds(found: TableDiff) -> list[tuple[FindingKind, Severity]]:
    return [(one.kind, one.severity) for one in found.findings]


# --- With a key ---------------------------------------------------------------------------------


def test_the_rows_that_a_key_tells_apart() -> None:
    found = diff(ORDERS, CHANGED, key="id")
    assert not found
    assert found.key == ("id",)
    assert (found.rows_before, found.rows_after) == (4, 5)
    assert counts(found) == (2, 1, 2)
    # Added rows in the order of the second table, the others in that of the first.
    assert keys(found) == [[{"id": 6}, {"id": 5}], [{"id": 1}], [{"id": 2}, {"id": 4}]]
    assert found.findings == ()
    assert str(found) == (
        "diff: different. 2 rows added, 1 row removed, 2 rows changed. "
        "4 rows before, 5 rows after.\n"
        "  changed amount: 1 row, largest move 0.25\n"
        "  changed status: 1 row"
    )


def test_equal_tables() -> None:
    found = diff(ORDERS, ORDERS.take([2, 0, 3, 1]), key="id")
    assert found
    assert counts(found) == (0, 0, 0)
    assert keys(found) == [[], [], []]
    assert str(found) == "diff: equal. 4 rows."


def test_the_headline_leaves_out_what_there_is_none_of() -> None:
    assert str(diff(ORDERS[:1], ORDERS[:2], key="id")) == (
        "diff: different. 1 row added. 1 row before, 2 rows after."
    )


def test_a_composite_key_is_matched_as_a_whole() -> None:
    before = pa.table({"a": ["x", "x", "xy"], "b": ["y", "z", ""], "v": [1, 2, 3]})
    after = pa.table({"b": ["y", "yz", ""], "a": ["x", "", "xy"], "v": [1, 2, 4]})
    found = diff(before, after, key=["b", "a"])
    assert found.key == ("b", "a")
    assert keys(found) == [[{"b": "yz", "a": ""}], [{"b": "z", "a": "x"}], [{"b": "", "a": "xy"}]]


def test_a_key_that_is_the_whole_table() -> None:
    found = diff(ORDERS.select(["id"]), CHANGED.select(["id"]), key=("id",))
    assert counts(found) == (2, 1, 0)


def test_a_key_is_matched_by_its_value_and_not_by_its_storage() -> None:
    before = pa.table({"id": pa.array([1, 2], pa.int8()), "v": pa.array(["a", "b"])})
    after = pa.table(
        {"id": pa.array([2, 1], pa.uint64()), "v": pa.array(["b", "a"]).dictionary_encode()}
    )
    found = diff(before, after, key="id")
    assert found
    assert set(kinds(found)) == {(FindingKind.STORAGE, INFO)}


@pytest.mark.parametrize(
    "arrow", [pa.string(), pa.string_view(), pa.binary(), pa.binary_view()], ids=str
)
def test_a_key_of_a_type_with_small_offsets_is_given_as_a_large_one(arrow: pa.DataType) -> None:
    column = pa.array(["a", "b"]).cast(pa.large_string())
    column = column.cast(pa.binary() if "binary" in str(arrow) else pa.string()).cast(arrow)
    found = diff(pa.table({"id": column}), pa.table({"id": column[1:]}), key="id")
    assert found.removed is not None
    assert found.removed.num_rows == 1
    assert found.removed.schema.types[0] in {pa.large_string(), pa.large_binary()}


@pytest.mark.parametrize("arrow", [one for one in strategies.VALUES if one != pa.null()], ids=str)
def test_a_key_of_each_type(arrow: pa.DataType) -> None:
    column = pa.array([strategies.VALUES[arrow][0], strategies.VALUES[arrow][-1]], arrow)
    table = pa.table({"id": column})
    found = diff(table, table[:1], key="id", nan_is_null=False)
    assert counts(found) == (0, 1, 0)
    # As text, because a NaN does not equal itself.
    assert str(keys(found)[1]) == str(table[1:].to_pylist())


def test_tables_without_rows() -> None:
    empty = ORDERS[:0]
    assert str(diff(empty, empty, key="id")) == "diff: equal. 0 rows."
    assert str(diff(empty, empty)) == "diff: equal. 0 rows."
    assert counts(diff(empty, ORDERS, key="id")) == (4, 0, 0)
    assert counts(diff(ORDERS, empty, key="id")) == (0, 4, 0)
    assert counts(diff(empty, ORDERS)) == (4, 0, None)
    assert counts(diff(ORDERS, empty)) == (0, 4, None)


# --- Without a key ------------------------------------------------------------------------------


def test_without_a_key_the_rows_are_counted() -> None:
    found = diff(ORDERS, CHANGED)
    assert not found
    assert found.key == ()
    assert counts(found) == (4, 3, None)
    assert (found.added, found.removed, found.changed) == (None, None, None)
    assert kinds(found) == [(FindingKind.UNKEYED, INFO)]
    assert str(found) == (
        "diff: different. 4 rows appeared, 3 rows disappeared. 4 rows before, 5 rows after.\n"
        + KEYLESS_NOTE
    )


def test_without_a_key_equal_rows_need_no_note() -> None:
    found = diff(ORDERS, ORDERS.take([3, 1, 0, 2]))
    assert found
    assert found.findings == ()
    assert str(found) == "diff: equal. 4 rows."


def test_a_repeated_row_counts_as_often_as_it_occurs() -> None:
    before = pa.table({"x": ["a", "a", "a", "b", "c"]})
    after = pa.table({"x": ["b", "a", "b", "d", "b"]})
    assert counts(diff(before, after)) == (3, 3, None)
    assert counts(diff(before, before.take([4, 2, 1, 0, 3]))) == (0, 0, None)


# --- The order of the rows ----------------------------------------------------------------------


@pytest.mark.parametrize("key", [None, "id"])
def test_the_order_of_the_rows_counts_when_the_soul_says_so(key: str | None) -> None:
    for name, row_order in (("on", True), ("off", False)):
        soul = freeze(ORDERS, name, row_order=row_order, frozen_copy=True)
        assert diff(soul, ORDERS, key=key)
        found = diff(soul, ORDERS.take([1, 0, 2, 3]), key=key)
        assert counts(found)[:2] == (0, 0)
        assert bool(found) is not row_order
        assert kinds(found) == ([(FindingKind.ROWS_REORDERED, BREAKING)] if row_order else [])
        if row_order:
            assert str(found) == (
                "diff: different. 4 rows before, 4 rows after.\n"
                "  note: the rows are in another order"
            )


def test_rows_that_only_one_side_has_are_no_matter_of_the_order() -> None:
    soul = freeze(ORDERS, "orders", row_order=True, frozen_copy=True)
    after = pa.concat_tables([CHANGED[:1], ORDERS[1:2], CHANGED[4:], ORDERS[3:]])
    found = diff(soul, after, key="id")
    assert counts(found) == (2, 2, 0)
    assert found.findings == ()
    # Without a key, nothing says which rows belong together.
    assert kinds(diff(soul, after)) == [(FindingKind.UNKEYED, INFO)]


# --- The columns --------------------------------------------------------------------------------


@pytest.mark.parametrize("key", [None, "id"])
def test_only_columns_that_can_be_compared_take_part(key: str | None) -> None:
    after = pa.table(
        {
            "channel": ["web"] * 4,
            "status": ORDERS["status"],
            "id": ORDERS["id"],
            "amount": ["1.5"] * 4,
        }
    )
    found = diff(ORDERS, after, key=key)
    assert not found
    assert counts(found)[:2] == (0, 0)
    assert str(found) == (
        "diff: different. 4 rows before, 4 rows after.\n"
        "  added (warning): channel\n"
        "  retyped: amount (was float, now string)\n"
        "  warning: the columns are in another order"
    )
    after = after.set_column(1, "status", pa.array(["new", "paid", "new", "lost"]))
    assert counts(diff(ORDERS, after, key=key)) == ((0, 0, 1) if key else (1, 1, None))


def test_an_added_column_alone_is_only_a_warning() -> None:
    found = diff(ORDERS, ORDERS.append_column("channel", pa.array(["web"] * 4)), key="id")
    assert found
    assert str(found) == "diff: equal. 4 rows.\n  added (warning): channel"


@pytest.mark.parametrize(
    ("after", "kind"),
    [
        (ORDERS.drop_columns(["id"]), FindingKind.REMOVED),
        (ORDERS.set_column(0, "id", pa.array(["1", "2", "3", "4"])), FindingKind.RETYPED),
    ],
    ids=["missing", "retyped"],
)
def test_a_key_column_that_differs_leaves_the_rows_uncompared(
    after: pa.Table, kind: FindingKind
) -> None:
    found = diff(ORDERS, after, key=["status", "id"])
    assert not found
    assert counts(found) == (None, None, None)
    assert (found.added, found.removed, found.changed) == (None, None, None)
    assert kinds(found) == [(FindingKind.UNCOMPARED, BREAKING), (kind, BREAKING)]
    lines = str(found).split("\n")
    assert lines[0] == "diff: different. 4 rows before, 4 rows after."
    assert lines[-1] == (
        "  note: the rows were not compared, because these key columns are not on both sides with "
        "the same type: id"
    )


def test_a_key_column_that_only_the_second_table_has() -> None:
    found = diff(ORDERS.drop_columns(["id"]), ORDERS, key="id")
    assert not found
    assert kinds(found) == [(FindingKind.UNCOMPARED, BREAKING), (FindingKind.ADDED, WARNING)]


def test_a_key_column_that_does_not_fit_leaves_the_rows_uncompared() -> None:
    schema = pa.schema([("id", pa.int64())])
    after = ORDERS.set_column(0, "id", pa.array(["1", "2", "3", "4"]))
    found = diff(ORDERS, after, key="id", schema=schema)
    assert kinds(found) == [(FindingKind.UNCOMPARED, BREAKING), (FindingKind.UNFIT, BREAKING)]
    assert counts(found) == (None, None, None)


def test_tables_without_a_common_column_are_not_compared() -> None:
    found = diff(pa.table({"x": [1, 2]}), pa.table({"y": [1, 2]}))
    assert not found
    assert counts(found) == (None, None, None)
    assert str(found) == (
        "diff: different. 2 rows before, 2 rows after.\n"
        "  added (warning): y\n"
        "  removed: x\n"
        "  note: the rows were not compared, because no column is on both sides with the same type"
    )


def test_tables_without_columns() -> None:
    three, two = ORDERS[:3].select([]), ORDERS[:2].select([])
    assert str(diff(pa.table({}), pa.table({}))) == "diff: equal. 0 rows."
    assert diff(three, three)
    assert counts(diff(three, two)) == (0, 1, None)


# --- The options --------------------------------------------------------------------------------


def test_the_options_apply_to_both_sides() -> None:
    before = pa.table({"id": ["1", "2"], "x": [1.234, NAN]})
    after = pa.table({"id": ["1", "2"], "x": [1.2341, None]})
    assert counts(diff(before, after, key="id")) == (0, 0, 1)
    assert diff(before, after, key="id", rounding={"x": 2})
    found = diff(before, after, key="id", rounding={"x": 2}, nan_is_null=False)
    assert keys(found)[2] == [{"id": "2"}]
    whole = pa.table({"id": ["1", "2"], "x": pa.array([1, 2], pa.int64())})
    real = pa.table({"id": ["1", "2"], "x": [1.0, 2.0]})
    assert not diff(whole, real, key="id")
    assert diff(whole, real, key="id", schema=pa.schema([("x", pa.float64())]))


@pytest.mark.parametrize("key", [None, "id"])
@pytest.mark.parametrize(
    ("after", "kind"),
    [
        (ORDERS.drop_columns(["amount"]), FindingKind.REMOVED),
        (ORDERS.set_column(1, "amount", pa.array([1, 2, 3, 4])), FindingKind.RETYPED),
        (ORDERS.set_column(1, "amount", pa.array(["a"] * 4)), FindingKind.UNFIT),
    ],
    ids=["missing", "retyped", "unfit"],
)
def test_a_rounded_column_that_differs_is_a_finding(
    after: pa.Table, kind: FindingKind, key: str | None
) -> None:
    schema = pa.schema([("amount", pa.float64())]) if kind is FindingKind.UNFIT else None
    soul = freeze(ORDERS, "orders", rounding={"amount": 1}, schema=schema, frozen_copy=True)
    for found in (
        diff(soul, after, key=key),
        diff(ORDERS, after, key=key, rounding={"amount": 1}, schema=schema),
    ):
        assert kinds(found) == [(kind, BREAKING)]
        assert counts(found)[:2] == (0, 0)
    if kind is FindingKind.UNFIT:
        # On both sides, and on the first alone.
        for second in (after, ORDERS):
            found = diff(after, second, key=key, rounding={"amount": 1}, schema=schema)
            assert kinds(found) == [(kind, BREAKING)]


@pytest.mark.parametrize("option", ["schema", "rounding", "key"])
def test_a_column_that_neither_side_has_is_refused(option: str) -> None:
    given: Any = {
        "schema": pa.schema([("gone", pa.int64())]),
        "rounding": {"gone": 2},
        "key": ["id", "gone"],
    }[option]
    with pytest.raises(
        OptionError, match=f"The option {option} names the column 'gone', which nei"
    ):
        diff(ORDERS, CHANGED, **{option: given})


def test_only_a_float_can_be_rounded() -> None:
    with pytest.raises(OptionError, match="hashed as integer, and only a float"):
        diff(ORDERS, CHANGED, rounding={"id": 2})


@pytest.mark.parametrize(
    ("key", "said"),
    [
        ([], "names no column"),
        (["id", "id"], "names a column more than once"),
        (5, "is a int,"),
        ({"id"}, "is a set,"),
        (["id", 5], "is a list,"),
        (b"id", "is a bytes,"),
    ],
    ids=str,
)
def test_an_invalid_key_is_refused_before_a_source_is_read(key: Any, said: str) -> None:
    with pytest.raises(OptionError, match=f"The option key {said}"):
        diff("gone.parquet", "gone.parquet", key=key)


def test_every_option_is_checked_before_a_source_is_read() -> None:
    wrong: Any = "yes"
    for options in (
        {"index": wrong},
        {"nan_is_null": wrong},
        {"rounding": wrong},
        {"rounding": {"x": 99}},
        {"schema": wrong},
        {"url_env": "sqlite:///hidden.db"},
    ):
        with pytest.raises(OptionError) as caught:
            diff("gone.parquet", "gone.parquet", **options)
        assert "hidden" not in str(caught.value)
    with pytest.raises(OptionError, match="url_env is given with a table"):
        diff(ORDERS, ORDERS, url_env="SHOP_URL")


# --- Keys that identify no row ------------------------------------------------------------------


@pytest.mark.parametrize("side", ["before", "after"])
def test_a_null_key_is_refused(side: str) -> None:
    good = pa.table({"region": ["a", "b", "c"], "id": [1.0, 2.0, 98765.0]})
    bad = pa.table({"region": ["a", None, "c"], "id": [None, NAN, 98765.0]})
    sides = (bad, good) if side == "before" else (good, bad)
    message = f'The key "region", "id" is null in 2 rows of the side {side}'
    with pytest.raises(OptionError, match=message) as caught:
        diff(*sides, key=["region", "id"])
    assert "98765" not in str(caught.value)
    with pytest.raises(OptionError, match='"id" is null in 1 row of'):
        diff(*sides, key="id", nan_is_null=False)


@pytest.mark.parametrize("side", ["before", "after"])
def test_a_repeated_key_is_refused(side: str) -> None:
    good = pa.table({"id": ["secret", "other"]})
    bad = pa.table({"id": ["secret", "other", "secret", "secret"]})
    sides = (bad, good) if side == "before" else (good, bad)
    message = f'The key "id" is not unique in the side {side}: .* is 2\\.'
    with pytest.raises(OptionError, match=message) as caught:
        diff(*sides, key="id")
    assert "secret" not in str(caught.value)


def test_a_key_that_rounding_makes_equal_is_refused() -> None:
    table = pa.table({"x": [1.01, 1.02]})
    assert diff(table, table, key="x")
    with pytest.raises(OptionError, match="not unique"):
        diff(table, table, key="x", rounding={"x": 1})


def test_a_column_of_nulls_is_no_key() -> None:
    table = pa.table({"x": pa.nulls(3)})
    with pytest.raises(OptionError, match="null in 3 rows"):
        diff(table, table, key="x")


# --- A frozen copy ------------------------------------------------------------------------------


def test_a_soul_stands_for_its_frozen_copy() -> None:
    freeze(ORDERS, "orders", frozen_copy=True)
    result = verify(CHANGED, "orders")
    found = diff(result.baseline, CHANGED, key="id")
    assert found == diff(ORDERS, CHANGED, key="id")
    assert str(found) == str(diff(ORDERS, CHANGED, key="id"))


def test_a_frozen_copy_is_compared_with_the_recorded_options() -> None:
    before = pa.table({"id": [1, 2, 3], "x": [1.234, NAN, 5.0]})
    after = pa.table({"id": [1, 2, 3], "x": [1.2341, None, 5.1]})
    soul = freeze(before, "rounded", rounding={"x": 2}, frozen_copy=True)
    assert keys(diff(soul, after, key="id"))[2] == [{"id": 3}]
    assert diff(soul, after[:2], key="id").rows_changed == 0
    # Also when the rows have to be hashed again, without the new column.
    wider = after.append_column("new", pa.array([1, 2, 3]))
    assert keys(diff(soul, wider, key="id"))[2] == [{"id": 3}]
    soul = freeze(before, "exact", nan_is_null=False, frozen_copy=True)
    assert counts(diff(soul, after, key="id")) == (0, 0, 3)


def test_a_table_gets_the_types_that_the_soul_declares() -> None:
    schema = pa.schema([("id", pa.decimal128(9, 2))])
    soul = freeze(ORDERS, "orders", schema=schema, frozen_copy=True)
    found = diff(soul, CHANGED, key="id")
    assert found.findings == ()
    assert keys(found)[1] == [{"id": Decimal("1.00")}]


def test_the_types_that_a_copy_stores_are_no_difference() -> None:
    table = pa.table(
        {"id": pa.array([0, 86_400_000], pa.date64()), "at": pa.array([1, 2], pa.time32("s"))}
    )
    soul = freeze(table, "orders", frozen_copy=True)
    assert str(diff(soul, table, key="id")) == "diff: equal. 2 rows."


def test_a_copy_in_another_directory(folder: Path) -> None:
    store = folder / "history" / "2026-11"
    soul = freeze(ORDERS, "orders", frozen_copy=True, directory=store)
    assert counts(diff(soul, CHANGED, key="id", directory=store)) == (2, 1, 2)
    assert counts(diff(soul, CHANGED, key="id", directory=str(store))) == (2, 1, 2)
    with pytest.raises(FrozenCopyError, match="No frozen copy"):
        diff(soul, CHANGED, key="id")


@pytest.mark.parametrize("option", ["schema", "rounding", "nan_is_null"])
def test_what_a_soul_recorded_is_refused_beside_it(option: str) -> None:
    given: Any = {"schema": ORDERS.schema, "rounding": {}, "nan_is_null": True}[option]
    # Without a copy, because the options are checked first.
    soul = freeze(ORDERS, "orders")
    with pytest.raises(OptionError, match=f"The option {option} is given with a soul"):
        diff(soul, ORDERS, **{option: given})


def test_a_soul_cannot_be_the_second_side() -> None:
    soul: Any = freeze(ORDERS, "orders", frozen_copy=True)
    for before in (soul, ORDERS):
        with pytest.raises(UnsupportedDataError, match="The side after is a soul"):
            diff(before, soul)


# --- The sources --------------------------------------------------------------------------------


def test_references_start_at_the_working_directory(folder: Path) -> None:
    pq.write_table(ORDERS, folder / "before.parquet")
    pq.write_table(CHANGED, folder / "after.parquet")
    expected = diff(ORDERS, CHANGED, key="id")
    assert diff("before.parquet", folder / "after.parquet", key="id") == expected
    assert diff(ORDERS, "after.parquet", key="id") == expected
    with pytest.raises(SourceError):
        diff("before.parquet", "gone.parquet")
    with pytest.raises(ConfigError):
        diff("before.parquet", "nothing-known")


def test_csv_files_with_declared_types(folder: Path) -> None:
    (folder / "a.csv").write_text("id,x\n1,1.50\n2,2.5\n", encoding="utf-8")
    (folder / "b.csv").write_text("id,x\n2,2.50\n1,1.5\n", encoding="utf-8")
    assert counts(diff("a.csv", "b.csv", key="id")) == (0, 0, 2)
    schema = pa.schema([("x", pa.float64())])
    assert diff("a.csv", "b.csv", key="id", schema=schema)


def test_the_index_of_a_dataframe() -> None:
    pd = pytest.importorskip("pandas")
    frame = pd.DataFrame({"x": [1, 2]}, index=pd.Index([7, 8], name="id"))
    with pytest.raises(OptionError):
        diff(frame, frame)
    assert diff(frame, frame, index=True, key="id")
    soul = freeze(frame, "orders", index=True, frozen_copy=True)
    assert counts(diff(soul, frame[1:], key="id")) == (0, 1, 0)
    assert kinds(diff(soul, frame, index=False)) == [(FindingKind.REMOVED, BREAKING)]


# --- The result ---------------------------------------------------------------------------------


def test_neither_the_text_nor_the_repr_holds_a_value() -> None:
    before = pa.table({"id": ["secret-1", "secret-2"], "x": [98765, 1]})
    after = pa.table({"id": ["secret-1", "secret-3"], "x": [98764, 1]})
    found = diff(before, after, key="id")
    assert counts(found) == (1, 1, 1)
    for text in (repr(found), str(found)):
        assert "secret" not in text
        assert "9876" not in text


def test_a_hostile_column_name_stays_on_its_line() -> None:
    name = "a\ndiff: equal.\x1b[31m{0.kind}"
    text = str(diff(pa.table({name: [1]}), pa.table({name: ["1"]}), key=name))
    assert len(text.split("\n")) == 3
    assert "\x1b" not in text


def test_one_shared_row_is_in_order() -> None:
    soul = freeze(ORDERS, "orders", row_order=True, frozen_copy=True)
    assert diff(soul, ORDERS[2:3], key="id").findings == ()


def test_a_diff_cannot_be_changed() -> None:
    found: Any = diff(ORDERS, ORDERS)
    with pytest.raises(FrozenInstanceError):
        found.rows_added = 1


# --- Memory -------------------------------------------------------------------------------------

# Never empty again: a pool that is freed before a buffer that came from it crashes the interpreter.
POOLS: list[pa.MemoryPool] = []


@pytest.fixture
def pool() -> Iterator[pa.MemoryPool]:
    """Count what pyarrow allocates during a test, whatever else the process holds."""
    usual = pa.default_memory_pool()
    counting = pa.proxy_memory_pool(usual)
    POOLS.append(counting)
    yield counting
    pa.set_memory_pool(usual)


def wide(changed: range) -> pa.Table:
    """Return 50,000 rows by 50 columns in five chunks, with other values in some of the rows."""
    rows, chunk = 50_000, 10_000
    chunks = []
    for start in range(0, rows, chunk):
        ids = range(start, start + chunk)
        numbers = [row + 0.5 if row in changed else float(row) for row in ids]
        floats = pa.array(numbers, pa.float64())
        strings = pa.array([f"value {number}" for number in numbers], pa.string())
        columns = {f"c{place}": (floats, strings)[place % 2] for place in range(1, 50)}
        chunks.append(pa.table({"id": pa.array(ids), **columns}))
    return pa.concat_tables(chunks)


@pytest.mark.parametrize("changed", [range(0, 50_000, 100), range(50_000)], ids=["few", "all"])
def test_neither_table_is_held_twice(
    pool: pa.MemoryPool, monkeypatch: pytest.MonkeyPatch, changed: range
) -> None:
    # As many batches as 5 million rows have, so that one batch is as small a part of the table.
    for module in ("_fingerprint", "_value_diff"):
        monkeypatch.setattr(f"icecrown.{module}._BATCH_ROWS", 655)
    before, after = wide(range(0)), wide(changed)
    pa.set_memory_pool(pool)
    found = diff(before, after, key="id")
    assert found.rows_changed == len(changed)
    assert len(found.columns) == 49
    # Hashes, keys and one column of both sides are held; all columns of one side would be 1.
    assert pool.max_memory() < 0.6 * before.nbytes


# --- Properties ---------------------------------------------------------------------------------

Row = tuple[Any, ...]


def as_table(rows: Sequence[Row], cuts: Sequence[int]) -> pa.Table:
    """Return rows of (region, id, x) as a table of chunks."""
    names = {"region": pa.string(), "id": pa.int64(), "x": pa.float64()}
    cuts = [min(cut, len(rows)) for cut in cuts]
    return pa.table(
        {
            name: strategies.chunked([row[place] for row in rows], arrow, cuts)
            for place, (name, arrow) in enumerate(names.items())
        }
    )


def by_key(rows: Sequence[Row]) -> Mapping[Row, object]:
    return {row[:2]: row[2] for row in rows}


ROWS = st.lists(
    st.tuples(st.sampled_from(["", "a", "b"]), st.integers(0, 3), st.none() | st.integers(0, 2)),
    max_size=12,
)
UNIQUE_ROWS = st.lists(
    st.tuples(st.sampled_from(["", "a", "b"]), st.integers(0, 3), st.none() | st.integers(0, 2)),
    unique_by=lambda row: row[:2],
    max_size=12,
)
CUTS = st.lists(st.integers(0, 12), max_size=3)


@given(before=UNIQUE_ROWS, after=UNIQUE_ROWS, cuts=st.tuples(CUTS, CUTS), batch=st.integers(1, 5))
def test_the_keyed_diff_agrees_with_dictionaries(
    before: list[Row], after: list[Row], cuts: tuple[list[int], list[int]], batch: int
) -> None:
    old, new = by_key(before), by_key(after)
    with pytest.MonkeyPatch.context() as patch:
        # So that the hashes come in chunks of other sizes than the columns.
        patch.setattr("icecrown._fingerprint._BATCH_ROWS", batch)
        found = diff(as_table(before, cuts[0]), as_table(after, cuts[1]), key=["region", "id"])
    expected = [
        [key for key in new if key not in old],
        [key for key in old if key not in new],
        [key for key, x in old.items() if key in new and new[key] != x],
    ]
    assert [[tuple(row.values()) for row in rows] for rows in keys(found)] == expected
    assert counts(found) == tuple(map(len, expected))
    assert bool(found) is (old == new)


@given(before=ROWS, after=ROWS, cuts=st.tuples(CUTS, CUTS))
def test_the_keyless_diff_agrees_with_counters(
    before: list[Row], after: list[Row], cuts: tuple[list[int], list[int]]
) -> None:
    old, new = Counter(before), Counter(after)
    found = diff(as_table(before, cuts[0]), as_table(after, cuts[1]))
    assert counts(found) == ((new - old).total(), (old - new).total(), None)
    assert bool(found) is (old == new)


@given(rows=UNIQUE_ROWS, data=st.data())
def test_the_order_agrees_with_that_of_the_shared_keys(
    rows: list[Row], data: st.DataObject
) -> None:
    after = data.draw(st.permutations(rows))[: data.draw(st.integers(0, len(rows)))]
    options = CaptureOptions(row_order=True)
    keyed = [as_table(side, []).select(["region", "id"]) for side in (rows, after)]
    hashes = [_row_diff._hashes(side, options) for side in keyed]
    empty = TableDiff(findings=(), key=("region", "id"), rows_before=0, rows_after=0)
    before_side, after_side = zip(keyed, hashes, strict=True)
    found = _row_diff._match_rows(empty, before_side, after_side, options, {})
    in_order = [row for row in rows if row in after] == after
    assert kinds(found) == ([] if in_order else [(FindingKind.ROWS_REORDERED, BREAKING)])


@given(sample=strategies.samples())
def test_a_table_does_not_differ_from_itself(sample: strategies.Sample) -> None:
    assert str(diff(sample.table, sample.table)) == f"diff: equal. {_rows(sample.table)}."


def _rows(table: pa.Table) -> str:
    return f"{table.num_rows} row" + ("" if table.num_rows == 1 else "s")
