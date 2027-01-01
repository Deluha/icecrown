"""Freezing a baseline, accepting another, and verifying a table against it."""

from __future__ import annotations

import re
import subprocess
import sys
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from icecrown import (
    BaselineExistsError,
    BaselineFormatError,
    BaselineNotFoundError,
    DeclaredSchemaError,
    Finding,
    FindingKind,
    FrozenCopyError,
    IcecrownError,
    OptionError,
    Severity,
    SnapshotNameError,
    Soul,
    TableDiff,
    Tolerance,
    UnsupportedDataError,
    VerifyResult,
    accept,
    freeze,
    verify,
)
from icecrown._frozen import read_copy
from icecrown._gate import describe_change
from icecrown._sources import read_table
from icecrown._store import read_baseline
from test_store import tree

if TYPE_CHECKING:
    from collections.abc import Callable

ORDERS = pa.table(
    {
        "id": pa.array([1, 2, 3], pa.int64()),
        "amount": pa.array([1.5, 2.25, 4.0], pa.float64()),
        "city": pa.array(["Oslo", "Rome", None], pa.string()),
    }
)


@pytest.fixture
def store(tmp_path: Path) -> Path:
    return tmp_path / ".icecrown"


def compare(store: Path, before: pa.Table, after: pa.Table, **options: Any) -> VerifyResult:
    """Freeze one table with the options, and verify the other."""
    freeze(before, "orders", directory=store, **options)
    return verify(after, "orders", directory=store)


def one(values: list[Any], arrow: pa.DataType) -> pa.Table:
    return pa.table({"x": pa.array(values, arrow)})


def with_column(table: pa.Table, name: str, values: pa.Array) -> pa.Table:
    return table.set_column(table.column_names.index(name), name, values)


# --- Freezing -----------------------------------------------------------------------------------


def test_freeze_writes_the_baseline_and_returns_it(store: Path) -> None:
    soul = freeze(ORDERS, "orders", directory=store)
    assert read_baseline(store, "orders") == soul
    assert (soul.name, soul.row_count) == ("orders", 3)
    assert all(column.fingerprint for column in soul.columns)
    assert not (store / "frozen").exists()


def test_the_default_folder_is_in_the_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    freeze(ORDERS, "orders")
    assert (tmp_path / ".icecrown" / "snapshots" / "orders.json").is_file()
    assert verify(ORDERS, "orders")


def test_the_folder_may_be_text(store: Path) -> None:
    freeze(ORDERS, "orders", directory=str(store))
    assert verify(ORDERS, "orders", directory=str(store))


def test_every_option_is_recorded(store: Path) -> None:
    soul = freeze(
        ORDERS,
        "orders",
        schema=pa.schema({"id": pa.int32()}),
        rounding={"amount": 1},
        row_order=True,
        column_order=True,
        nan_is_null=False,
        index=False,
        column_fingerprints=False,
        directory=store,
    )
    options = soul.options
    assert options.schema == {"id": pa.int32()}
    assert options.rounding == {"amount": 1}
    assert options.row_order
    assert options.column_order
    assert not options.nan_is_null
    assert options.index is False
    assert not any(column.fingerprint for column in soul.columns)


def test_a_frozen_copy_holds_the_values(store: Path) -> None:
    soul = freeze(ORDERS, "orders", frozen_copy=True, directory=store)
    assert read_copy(store, soul).values.equals(ORDERS)


def test_freezing_without_a_copy_deletes_one_that_was_left(store: Path) -> None:
    freeze(ORDERS, "orders", frozen_copy=True, directory=store)
    (store / "snapshots" / "orders.json").unlink()
    freeze(ORDERS, "orders", directory=store)
    assert not (store / "frozen" / "orders.parquet").exists()


def test_a_freeze_that_cannot_delete_a_copy_writes_nothing(
    store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    freeze(ORDERS, "orders", frozen_copy=True, directory=store)
    (store / "snapshots" / "orders.json").unlink()
    with monkeypatch.context() as patch:
        patch.setattr("icecrown._gate.delete_copy", interrupt)
        with pytest.raises(KeyboardInterrupt):
            freeze(ORDERS, "orders", directory=store)
    assert not (store / "snapshots" / "orders.json").exists()
    freeze(ORDERS, "orders", directory=store)


def interrupt(*_: object) -> NoReturn:
    raise KeyboardInterrupt


def test_a_copy_is_written_before_its_baseline(
    store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("icecrown._gate.write_baseline", interrupt)
    with pytest.raises(KeyboardInterrupt):
        freeze(ORDERS, "orders", frozen_copy=True, directory=store)
    assert not (store / "snapshots" / "orders.json").exists()
    assert (store / "frozen" / "orders.parquet").exists()


def test_an_existing_baseline_is_refused_before_the_table_is_read(store: Path) -> None:
    freeze(ORDERS, "orders", directory=store)
    before = (store / "snapshots" / "orders.json").read_bytes()
    unreadable: Any = object()
    with pytest.raises(BaselineExistsError):
        freeze(unreadable, "orders", directory=store)
    assert (store / "snapshots" / "orders.json").read_bytes() == before


@pytest.mark.parametrize(
    ("options", "error", "words"),
    [
        ({"schema": {"id": pa.int64()}}, OptionError, ["schema", "dict", "pyarrow.Schema"]),
        (
            {"schema": pa.schema([("id", pa.int64()), ("id", pa.int32())])},
            OptionError,
            ["schema", '"id"', "more than once"],
        ),
        ({"schema": pa.schema({"nope": pa.int64()})}, OptionError, ["schema", "'nope'"]),
        ({"rounding": {"nope": 2}}, OptionError, ["rounding", "'nope'"]),
        ({"rounding": {"\ud800": 1}}, OptionError, ["rounding", r"'\ud800'"]),
        ({"rounding": 2}, OptionError, ["rounding", "a int"]),
        ({"rounding": {"amount": 16}}, OptionError, ["amount", "16"]),
        ({"rounding": {"id": 2}}, OptionError, ["rounding", '"id"', "integer", "float"]),
        ({"row_order": 1}, OptionError, ["row_order"]),
        (
            {"column_fingerprints": "no"},
            OptionError,
            ["The option column_fingerprints is a str, which is not a bool. Give True or False."],
        ),
        ({"schema": pa.schema({"city": pa.int64()})}, DeclaredSchemaError, ['"city"']),
    ],
)
@pytest.mark.parametrize("frozen_copy", [False, True])
def test_a_refused_option_writes_nothing(
    store: Path,
    options: dict[str, Any],
    error: type[IcecrownError],
    words: list[str],
    frozen_copy: bool,
) -> None:
    with pytest.raises(error) as caught:
        freeze(ORDERS, "orders", frozen_copy=frozen_copy, directory=store, **options)
    message = str(caught.value)
    assert all(word in message for word in words)
    message.encode()
    assert not store.exists()


@pytest.mark.parametrize("given", [None, 1, "yes"])
def test_a_frozen_copy_that_is_not_a_bool_is_refused(store: Path, given: Any) -> None:
    with pytest.raises(OptionError) as caught:
        freeze(ORDERS, "orders", frozen_copy=given, directory=store)
    kind = type(given).__name__
    said = f"The option frozen_copy is a {kind}, which is not a bool. Give True or False."
    assert str(caught.value) == said
    assert not store.exists()


def test_a_refused_option_keeps_the_copy_that_was_left(store: Path) -> None:
    freeze(ORDERS, "orders", frozen_copy=True, directory=store)
    (store / "snapshots" / "orders.json").unlink()
    before = tree(store)
    with pytest.raises(OptionError):
        freeze(ORDERS, "orders", rounding={"id": 2}, directory=store)
    assert tree(store) == before


def test_a_column_that_becomes_a_float_can_be_rounded(store: Path) -> None:
    schema = pa.schema({"id": pa.float64()})
    freeze(ORDERS, "orders", schema=schema, rounding={"id": 1}, directory=store)
    assert verify(ORDERS, "orders", directory=store)


def test_a_table_that_cannot_be_captured_or_copied_writes_nothing(store: Path) -> None:
    unsupported: Any = [1, 2]
    with pytest.raises(UnsupportedDataError):
        freeze(unsupported, "orders", directory=store)
    with pytest.raises(FrozenCopyError):
        freeze(one([b""], pa.binary(0)), "orders", frozen_copy=True, directory=store)
    assert not store.exists()


def test_a_dictionary_in_a_cell_is_refused_and_its_keys_are_not_shown(store: Path) -> None:
    frame = pd.DataFrame({"payload": [{"ann@example.org": 5}]})
    with pytest.raises(UnsupportedDataError, match="struct") as caught:
        freeze(frame, "payloads", directory=store)
    assert "ann@example.org" not in str(caught.value)


@pytest.mark.parametrize("nested", [False, True])
def test_a_declared_struct_is_refused_and_its_field_names_are_not_shown(
    store: Path, nested: bool
) -> None:
    struct = pa.struct({"ann@example.org": pa.int64()})
    schema = pa.schema({"payload": pa.list_(struct) if nested else struct})
    table = pa.table({"payload": [5]})
    with pytest.raises(DeclaredSchemaError, match='"payload"') as frozen:
        freeze(table, "payloads", schema=schema, directory=store)
    assert not store.exists()
    freeze(table, "payloads", directory=store)
    with pytest.raises(DeclaredSchemaError, match='"payload"') as verified:
        verify(table, "payloads", schema=schema, directory=store)
    for caught in (frozen, verified):
        assert "ann@example.org" not in str(caught.value)


def test_a_stripped_extension_type_is_refused_whatever_is_declared(store: Path) -> None:
    plain = one([b"k" * 16], pa.binary(16))
    field = pa.field("x", pa.binary(16), metadata={"ARROW:extension:name": "arrow.uuid"})
    stripped = plain.cast(pa.schema([field]))
    schema = pa.schema({"x": pa.binary(16)})
    with pytest.raises(UnsupportedDataError, match=r"extension<arrow\.uuid>"):
        freeze(stripped, "keys", schema=schema, directory=store)
    assert not store.exists()
    freeze(plain, "keys", schema=schema, directory=store)
    with pytest.raises(UnsupportedDataError, match=r"extension<arrow\.uuid>"):
        verify(stripped, "keys", directory=store)
    # The remedy of the user guide, which has to work for a pyarrow that knows the type as well.
    known = pa.ExtensionArray.from_storage(pa.uuid(), pa.array([b"k" * 16], pa.binary(16)))
    for table in (stripped, pa.table({"x": known})):
        assert verify(
            with_column(table, "x", table["x"].cast(pa.binary(16))), "keys", directory=store
        )


def test_a_time_zone_that_is_a_file_path_is_refused_until_it_has_a_name(store: Path) -> None:
    table = one([0, None], pa.timestamp("us", "/home/ann/tz"))
    with pytest.raises(UnsupportedDataError, match="file path"):
        freeze(table, "payments", directory=store)
    assert not store.exists()
    named = pa.timestamp("us", "Europe/Paris")
    freeze(with_column(table, "x", table["x"].cast(named)), "payments", directory=store)
    assert verify(one([0, None], named), "payments", directory=store)


MAIL = pd.DataFrame({"mail": ["ann@example.org"]})


@pytest.mark.parametrize(
    ("arguments", "error"),
    [
        ({"name": MAIL}, SnapshotNameError),
        ({"table": "orders", "name": MAIL}, SnapshotNameError),
        ({"schema": MAIL}, OptionError),
        ({"rounding": MAIL}, OptionError),
        ({"rounding": {"amount": MAIL}}, OptionError),
        ({"row_order": MAIL}, OptionError),
        ({"column_order": MAIL}, OptionError),
        ({"nan_is_null": MAIL}, OptionError),
        ({"index": MAIL}, OptionError),
        ({"column_fingerprints": MAIL}, OptionError),
        ({"frozen_copy": MAIL}, OptionError),
        ({"url_env": MAIL}, OptionError),
    ],
    ids=lambda given: "-".join(given) if isinstance(given, dict) else "",
)
def test_a_table_given_as_another_argument_is_not_shown(
    store: Path, arguments: dict[str, Any], error: type[IcecrownError]
) -> None:
    call: Any = {"table": ORDERS, "name": "orders", "directory": store, **arguments}
    with pytest.raises(error, match="is a DataFrame, which") as caught:
        freeze(**call)
    assert "ann@example.org" not in str(caught.value)
    assert not store.exists()


# --- Accepting ----------------------------------------------------------------------------------

CHANGED = with_column(ORDERS, "amount", pa.array([1.5, 2.25, 9.0]))
EVERY_OPTION: dict[str, Any] = {
    "schema": pa.schema({"id": pa.int32()}),
    "rounding": {"amount": 1},
    "row_order": True,
    "column_order": True,
    "nan_is_null": False,
    "index": False,
}


def contents(store: Path) -> dict[str, bytes]:
    return {name: (store / name).read_bytes() for name in tree(store) if (store / name).is_file()}


def test_accept_replaces_the_baseline_and_returns_it(store: Path) -> None:
    freeze(ORDERS, "orders", directory=store)
    soul = accept(CHANGED, "orders", directory=store)
    assert read_baseline(store, "orders") == soul
    assert verify(CHANGED, "orders", directory=store)
    assert not verify(ORDERS, "orders", directory=store)
    assert tree(store) == [".gitignore", "snapshots", "snapshots/orders.json"]


def test_accept_takes_a_reference(store: Path, tmp_path: Path) -> None:
    path = tmp_path / "orders.csv"
    path.write_text("id\n1\n", encoding="utf-8")
    freeze(path, "orders", schema=pa.schema({"id": pa.int64()}), directory=store)
    path.write_text("id\n2\n", encoding="utf-8")
    assert accept(path, "orders", directory=store).columns[0].type == "integer"
    assert verify(pa.table({"id": [2]}), "orders", directory=store)


def test_accept_keeps_every_option_that_is_not_given(store: Path) -> None:
    before = freeze(ORDERS, "orders", column_fingerprints=False, directory=store, **EVERY_OPTION)
    after = accept(CHANGED, "orders", directory=store)
    assert after.options == before.options
    assert not any(column.fingerprint for column in after.columns)


@pytest.mark.parametrize("option", EVERY_OPTION)
def test_a_given_option_replaces_only_the_recorded_one(store: Path, option: str) -> None:
    before = freeze(ORDERS, "orders", directory=store)
    after = accept(ORDERS, "orders", directory=store, **{option: EVERY_OPTION[option]})
    changed = [
        name
        for name in EVERY_OPTION
        if getattr(after.options, name) != getattr(before.options, name)
    ]
    assert changed == [option]
    assert after == freeze(
        ORDERS, "orders", directory=store / "new", **{option: EVERY_OPTION[option]}
    )


def test_a_given_false_replaces_a_recorded_true(store: Path) -> None:
    freeze(ORDERS, "orders", row_order=True, frozen_copy=True, directory=store)
    soul = accept(
        ORDERS,
        "orders",
        row_order=False,
        column_fingerprints=False,
        frozen_copy=False,
        directory=store,
    )
    assert not soul.options.row_order
    assert not any(column.fingerprint for column in soul.columns)
    assert not (store / "frozen" / "orders.parquet").exists()
    again = accept(ORDERS, "orders", column_fingerprints=True, directory=store)
    assert all(column.fingerprint for column in again.columns)


def test_an_empty_schema_or_rounding_clears_the_recorded_one(store: Path) -> None:
    freeze(ORDERS, "orders", directory=store, **EVERY_OPTION)
    soul = accept(ORDERS, "orders", schema=pa.schema([]), directory=store)
    assert soul.options.schema is None
    assert soul.options.rounding == {"amount": 1}
    assert accept(ORDERS, "orders", rounding={}, directory=store).options.rounding == {}


def test_a_baseline_without_columns_gives_way_to_one_with_column_fingerprints(store: Path) -> None:
    freeze(pa.table({}), "orders", directory=store)
    assert all(column.fingerprint for column in accept(ORDERS, "orders", directory=store).columns)


def test_accept_replaces_the_copy_that_the_store_holds(store: Path) -> None:
    freeze(ORDERS, "orders", frozen_copy=True, directory=store)
    soul = accept(CHANGED, "orders", directory=store)
    assert read_copy(store, soul).values.equals(CHANGED)


def test_accept_writes_a_copy_when_asked(store: Path) -> None:
    freeze(ORDERS, "orders", directory=store)
    soul = accept(CHANGED, "orders", frozen_copy=True, directory=store)
    assert read_copy(store, soul).values.equals(CHANGED)


def test_an_interrupted_accept_pairs_no_baseline_with_another_copy(
    store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = freeze(ORDERS, "orders", frozen_copy=True, directory=store)
    with monkeypatch.context() as patch:
        patch.setattr("icecrown._gate.write_baseline", interrupt)
        with pytest.raises(KeyboardInterrupt):
            accept(CHANGED, "orders", directory=store)
    assert read_baseline(store, "orders") == before
    with pytest.raises(FrozenCopyError, match="is not of this baseline"):
        read_copy(store, before)
    # The same call again completes what was interrupted.
    soul = accept(CHANGED, "orders", directory=store)
    assert read_copy(store, soul).values.equals(CHANGED)


def test_an_accept_without_a_copy_keeps_the_old_one_until_the_baseline_is_written(
    store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = freeze(ORDERS, "orders", frozen_copy=True, directory=store)
    with monkeypatch.context() as patch:
        patch.setattr("icecrown._gate.write_baseline", interrupt)
        with pytest.raises(KeyboardInterrupt):
            accept(CHANGED, "orders", frozen_copy=False, directory=store)
    assert read_baseline(store, "orders") == before
    assert read_copy(store, before).values.equals(ORDERS)


def test_an_accept_interrupted_before_it_deletes_the_copy(
    store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    freeze(ORDERS, "orders", frozen_copy=True, directory=store)
    with monkeypatch.context() as patch:
        patch.setattr("icecrown._gate.delete_copy", interrupt)
        with pytest.raises(KeyboardInterrupt):
            accept(CHANGED, "orders", frozen_copy=False, directory=store)
    soul = read_baseline(store, "orders")
    assert verify(CHANGED, "orders", directory=store)
    with pytest.raises(FrozenCopyError, match="is not of this baseline"):
        read_copy(store, soul)
    # Without the argument, the copy left behind counts as one to keep, and is made to fit.
    assert read_copy(store, accept(CHANGED, "orders", directory=store)).values.equals(CHANGED)
    # The same call again completes what was interrupted.
    accept(CHANGED, "orders", frozen_copy=False, directory=store)
    assert not (store / "frozen" / "orders.parquet").exists()


def test_accept_without_a_baseline_is_refused(store: Path) -> None:
    unreadable: Any = object()
    with pytest.raises(BaselineNotFoundError):
        accept(unreadable, "orders", directory=store)
    with pytest.raises(BaselineNotFoundError):  # also when an option is wrong too
        accept(ORDERS, "orders", schema=unreadable, directory=store)
    assert not store.exists()


@pytest.mark.parametrize(
    ("old", "new"), [("{", "<<<<<<<"), ('"store_format": 1', '"store_format": 99')]
)
def test_accept_refuses_an_unreadable_baseline_as_verify_does(
    store: Path, old: str, new: str
) -> None:
    freeze(ORDERS, "orders", directory=store)
    path = store / "snapshots" / "orders.json"
    path.write_text(path.read_text(encoding="utf-8").replace(old, new, 1), encoding="utf-8")
    before = contents(store)
    with pytest.raises(BaselineFormatError) as verified:
        verify(ORDERS, "orders", directory=store)
    with pytest.raises(BaselineFormatError) as accepted:
        accept(ORDERS, "orders", directory=store)
    assert str(accepted.value) == str(verified.value)
    assert "elete" in str(accepted.value)
    assert contents(store) == before


@pytest.mark.parametrize(
    ("table", "options", "error"),
    [
        ([1, 2], {}, UnsupportedDataError),
        (ORDERS, {"rounding": {"id": 2}}, OptionError),
        (ORDERS, {"rounding": {"nope": 2}}, OptionError),
        (ORDERS, {"row_order": "yes"}, OptionError),
        (ORDERS, {"column_fingerprints": 1}, OptionError),
        (ORDERS, {"frozen_copy": 1}, OptionError),
        (ORDERS, {"url_env": "WAREHOUSE_URL"}, OptionError),
        (ORDERS, {"schema": pa.schema({"city": pa.int64()})}, DeclaredSchemaError),
        (one([b""], pa.binary(0)), {}, FrozenCopyError),
    ],
)
def test_a_refused_accept_writes_nothing(
    store: Path, table: Any, options: dict[str, Any], error: type[IcecrownError]
) -> None:
    freeze(ORDERS, "orders", frozen_copy=True, directory=store)
    before = contents(store)
    with pytest.raises(error):
        accept(table, "orders", directory=store, **options)
    assert contents(store) == before


@pytest.mark.parametrize(
    ("option", "recorded", "kept"),
    [
        ("schema", pa.schema({"id": pa.int32(), "amount": pa.float32()}), pa.schema([])),
        ("rounding", {"amount": 1}, {}),
    ],
)
def test_a_recorded_option_for_an_absent_column_says_what_to_give(
    store: Path, option: str, recorded: Any, kept: Any
) -> None:
    freeze(ORDERS, "orders", directory=store, **{option: recorded})
    before = contents(store)
    fewer = ORDERS.select(["id", "city"])
    with pytest.raises(OptionError) as caught:
        accept(fewer, "orders", directory=store)
    assert str(caught.value) == (
        f"The option {option} that the baseline recorded names the column 'amount', which the "
        f"table does not have. Give the option {option} without that column."
    )
    assert contents(store) == before
    with pytest.raises(OptionError, match="Correct the name"):
        accept(fewer, "orders", directory=store, **{option: recorded})
    accept(fewer, "orders", directory=store, **{option: kept})
    assert verify(fewer, "orders", directory=store)


# --- Accepting: what moved ----------------------------------------------------------------------


def moved(
    store: Path, before: pa.Table, after: pa.Table, given: dict[str, Any], **options: Any
) -> list[str]:
    """Freeze one table, accept the other with the options given, and return the report."""
    was = freeze(before, "orders", directory=store, **options)
    now = accept(after, "orders", directory=store, **given)
    assert read_baseline(store, "orders") == now
    first, *rest = describe_change(was, now, "orders: accepted.").split("\n")
    assert first == (
        "orders: accepted. The baseline is the same as before."
        if was == now
        else f"orders: accepted. The earlier baseline had {before.num_rows} rows."
    )
    return rest


def test_an_equal_baseline_has_nothing_to_tell(store: Path) -> None:
    assert moved(store, ORDERS, ORDERS, {}) == []


AMOUNTS = pa.array([1.5, 2.25, 9.0])
SWAPPED = pa.array([2.25, 1.5, 4.0])
UNKNOWN = (
    "  note: without column fingerprints in both baselines, whether and which columns changed is "
    "unknown"
)


@pytest.mark.parametrize(
    ("after", "report"),
    [
        (with_column(ORDERS, "amount", AMOUNTS), ["  changed: amount"]),
        # A column fingerprint covers the number of rows.
        (
            ORDERS.slice(0, 2),
            ["  changed: id, amount, city", "  note: city held nulls, and holds none now"],
        ),
        (ORDERS.append_column("day", AMOUNTS), ["  added: day"]),
        (ORDERS.drop_columns(["city"]), ["  removed: city"]),
        (
            with_column(ORDERS, "id", pa.array([1.0, 2.0, 3.0])),
            ["  retyped: id (was integer, now float)"],
        ),
        (
            with_column(ORDERS, "amount", SWAPPED),
            ["  note: the same values, paired differently across rows"],
        ),
        # What changes the baseline file and no fingerprint.
        (
            with_column(ORDERS, "id", pa.array([1, 2, 3], pa.int32())),
            ["  note: id storage was int64, now int32"],
        ),
        (
            ORDERS.select(["city", "id", "amount"]),
            ["  note: the columns are in another order"],
        ),
    ],
    ids=["changed", "rows", "added", "removed", "retyped", "paired", "storage", "reordered"],
)
def test_accepting_tells_each_difference(store: Path, after: pa.Table, report: list[str]) -> None:
    assert moved(store, ORDERS, after, {}) == report


@pytest.mark.parametrize(
    ("before", "after", "note"),
    [
        (
            one([0], pa.timestamp("us", "UTC")),
            one([0], pa.timestamp("us", "Europe/Oslo")),
            "x time zone was UTC, now Europe/Oslo",
        ),
        (
            one([Decimal("1.5")], pa.decimal128(9, 1)),
            one([Decimal("1.5")], pa.decimal128(9, 2)),
            "x decimal scale was 1, now 2",
        ),
    ],
    ids=["time-zone", "scale"],
)
def test_accepting_equal_values_of_another_form(
    store: Path, before: pa.Table, after: pa.Table, note: str
) -> None:
    was = freeze(before, "orders", directory=store)
    now = accept(after, "orders", directory=store)
    assert describe_change(was, now, "x.") == (
        f"x. The earlier baseline had 1 row.\n  note: {note}"
    )


NANS = with_column(ORDERS, "amount", pa.array([1.5, float("nan"), 4.0]))


@pytest.mark.parametrize(
    ("table", "given", "report"),
    [
        (ORDERS, {"rounding": {"amount": 1}}, ["rounding"]),
        (ORDERS, {"schema": pa.schema({"amount": pa.float32()})}, ["schema"]),
        (ORDERS, {"row_order": True}, ["row_order"]),
        (ORDERS, {"column_order": True}, ["column_order"]),
        (ORDERS, {"index": False}, ["index"]),
        # The null that the baseline no longer has was a NaN all along.
        (NANS, {"nan_is_null": False}, ["nan_is_null"]),
        (
            ORDERS,
            {"rounding": {"amount": 1}, "row_order": True, "column_fingerprints": False},
            ["rounding", "row_order", "column_fingerprints"],
        ),
    ],
    ids=lambda given: "-".join(given) if isinstance(given, list) else None,
)
def test_the_same_data_under_other_options_did_not_change(
    store: Path, table: pa.Table, given: dict[str, Any], report: list[str]
) -> None:
    note = f"  note: changed options: {', '.join(report)}; the values were not compared"
    assert moved(store, table, table, given) == [note]


def test_the_schema_is_compared_under_other_options(store: Path) -> None:
    after = with_column(ORDERS, "amount", AMOUNTS).append_column("day", AMOUNTS)
    given = {"schema": pa.schema({"id": pa.float64()})}
    assert moved(store, ORDERS, after, given) == [
        "  added: day",
        "  retyped: id (was integer, now float)",
        "  note: changed options: schema; the values were not compared",
    ]


@pytest.mark.parametrize("recorded", [True, False])
def test_switching_the_column_fingerprints_is_no_change_of_the_data(
    store: Path, recorded: bool
) -> None:
    given: dict[str, Any] = {"column_fingerprints": not recorded}
    switched = "  note: changed options: column_fingerprints"
    report = moved(store, ORDERS, ORDERS, given, column_fingerprints=recorded)
    assert report == [switched]
    after = with_column(ORDERS, "amount", AMOUNTS)
    was = freeze(ORDERS, "other", directory=store, column_fingerprints=recorded)
    now = accept(after, "other", directory=store, **given)
    assert describe_change(was, now, "").split("\n")[1:] == [UNKNOWN, switched]


def test_without_column_fingerprints_what_moved_is_unknown(store: Path) -> None:
    after = with_column(ORDERS, "amount", AMOUNTS)
    assert moved(store, ORDERS, after, {}, column_fingerprints=False) == [UNKNOWN]


def test_a_baseline_without_columns_had_no_column_fingerprints_to_switch(store: Path) -> None:
    given = {"column_fingerprints": False}
    assert moved(store, ORDERS.select([]), ORDERS, given) == ["  added: id, amount, city"]


def test_what_moved_holds_no_value_and_no_hash(store: Path) -> None:
    before = pa.table({"id": ["k-7731", "k-2"], "amount": [5150.0, 1.0]})
    after = pa.table({"id": ["k-7732", "k-2"], "amount": [5177.0, 1.0]})
    souls = [
        freeze(before, "orders", directory=store),
        accept(after, "orders", directory=store),
        accept(after, "orders", directory=store, rounding={"amount": 7}),
    ]
    text = describe_change(souls[0], souls[1], "") + describe_change(souls[1], souls[2], "")
    assert "changed: id, amount" in text
    assert "changed options: rounding" in text
    assert not any(cell in text for cell in ("k-7", "5150", "5177", "7"))
    assert not re.search("[0-9a-f]{16}", text)


# --- Verifying: the options ---------------------------------------------------------------------


def test_verify_without_a_baseline_is_refused(store: Path) -> None:
    with pytest.raises(BaselineNotFoundError):
        verify(ORDERS, "orders", directory=store)
    assert not store.exists()


def test_the_recorded_options_are_used(store: Path) -> None:
    reversed_rows = ORDERS.take([2, 1, 0])
    reversed_columns = ORDERS.select(["city", "amount", "id"])
    close = with_column(ORDERS, "amount", pa.array([1.501, 2.25, 4.0]))
    narrow = with_column(ORDERS, "id", pa.array(["1", "2", "3"]))
    freeze(ORDERS, "loose", rounding={"amount": 2}, directory=store)
    freeze(ORDERS, "strict", row_order=True, column_order=True, directory=store)
    for table in (reversed_rows, reversed_columns, close):
        assert verify(table, "loose", directory=store)
        assert not verify(table, "strict", directory=store)
    assert not verify(narrow, "loose", directory=store)

    missing, nan = one([1.0, None], pa.float64()), one([1.0, float("nan")], pa.float64())
    freeze(missing, "null", directory=store)
    freeze(missing, "value", nan_is_null=False, directory=store)
    assert verify(nan, "null", directory=store)
    assert not verify(nan, "value", directory=store)

    freeze(ORDERS, "declared", schema=pa.schema({"id": pa.float64()}), directory=store)
    floats = with_column(ORDERS, "id", pa.array([1.0, 2.0, 3.0]))
    assert verify(floats, "declared", directory=store)


def test_an_option_given_again_is_accepted(store: Path) -> None:
    options: dict[str, Any] = {
        "schema": pa.schema({"city": pa.dictionary(pa.int8(), pa.string()), "id": pa.int32()}),
        "rounding": {"amount": 1},
        "row_order": True,
        "column_order": False,
        "nan_is_null": False,
        "index": True,
    }
    freeze(ORDERS, "orders", directory=store, **options)
    assert verify(ORDERS, "orders", directory=store, **options)
    # The recorded form is the plain type.
    options["schema"] = pa.schema({"id": pa.int32(), "city": pa.string()})
    assert verify(ORDERS, "orders", directory=store, **options)


@pytest.mark.parametrize(
    ("option", "given", "words"),
    [
        ("schema", pa.schema({"id": pa.int32()}), ["int32", "None"]),
        ("rounding", {"amount": 3}, ["{'amount': 3}", "{'amount': 2}"]),
        ("rounding", {}, ["{}", "{'amount': 2}"]),
        ("row_order", True, ["True", "False"]),
        ("column_order", True, ["True", "False"]),
        ("nan_is_null", False, ["False", "True"]),
        ("index", True, ["True", "False"]),
    ],
)
def test_an_option_that_differs_is_refused(
    store: Path, option: str, given: Any, words: list[str]
) -> None:
    freeze(ORDERS, "orders", rounding={"amount": 2}, index=False, directory=store)
    with pytest.raises(OptionError) as caught:
        verify(ORDERS, "orders", directory=store, **{option: given})
    message = str(caught.value)
    assert f"The option {option} is " in message
    assert all(word in message for word in words)
    assert "Leave the argument out" in message
    assert "replace the baseline with accept" in message


@pytest.mark.parametrize(
    ("option", "given"),
    [("schema", {"id": pa.int64()}), ("rounding", 2), ("row_order", "yes")],
)
def test_an_invalid_option_is_refused(store: Path, option: str, given: Any) -> None:
    freeze(ORDERS, "orders", directory=store)
    with pytest.raises(OptionError, match=option):
        verify(ORDERS, "orders", directory=store, **{option: given})


def test_a_schema_without_columns_is_no_schema(store: Path) -> None:
    empty = pa.schema([])
    assert freeze(ORDERS, "empty", schema=empty, directory=store).options.schema is None
    freeze(ORDERS, "none", directory=store)
    freeze(ORDERS, "declared", schema=pa.schema({"id": pa.int32()}), directory=store)
    assert verify(ORDERS, "none", schema=empty, directory=store)
    with pytest.raises(OptionError, match="option schema"):
        verify(ORDERS, "declared", schema=empty, directory=store)


def test_an_index_that_was_not_recorded_may_be_given(store: Path) -> None:
    frame = pd.DataFrame({"x": [1, 2]})
    moved = frame.set_axis([5, 6])
    freeze(frame, "orders", directory=store)
    with pytest.raises(OptionError, match="index=True"):
        verify(moved, "orders", directory=store)
    result = verify(moved, "orders", index=False, directory=store)
    assert result
    assert result.baseline.options.index is None
    assert result.actual.options.index is False
    kept = verify(moved.rename_axis("key"), "orders", index=True, directory=store)
    assert kept.added_columns == ("key",)


# --- Verifying: the result ----------------------------------------------------------------------


def test_the_same_table_matches(store: Path) -> None:
    result = compare(store, ORDERS, ORDERS)
    assert result
    assert result.matches
    assert result.baseline == result.actual
    assert isinstance(result.actual, Soul)
    assert result.notes == ()
    assert str(result) == "orders: match. 3 rows."


def test_verify_writes_and_prints_nothing(store: Path, capsys: pytest.CaptureFixture[str]) -> None:
    freeze(ORDERS, "orders", directory=store)
    before = tree(store)
    verify(ORDERS.slice(1), "orders", directory=store)
    assert tree(store) == before
    assert capsys.readouterr() == ("", "")


def test_a_changed_column_is_named(store: Path) -> None:
    after = with_column(ORDERS, "amount", pa.array([1.5, 2.25, 9.0]))
    result = compare(store, ORDERS, after)
    assert not result
    assert result.changed_columns == ("amount",)
    assert str(result) == "orders: drift. 3 rows, as in the baseline.\n  changed: amount"


def test_a_changed_number_of_rows_changes_every_column(store: Path) -> None:
    result = compare(store, ORDERS.slice(0, 2), ORDERS.slice(0, 1))
    assert result.changed_columns == ("id", "amount", "city")
    assert str(result).startswith("orders: drift. 1 row, 2 in the baseline.\n")


def test_columns_are_named_in_the_order_of_their_table(store: Path) -> None:
    before = pa.table({"c": [1], "z": [1], "b": [1], "y": [1], "a": [1]})
    after = pa.table({"new2": [1], "a": ["1"], "b": [2], "new1": [1], "c": [2], "extra": [1]})
    result = compare(store, before, after)
    assert result.changed_columns == ("c", "b")
    assert result.added_columns == ("new2", "new1", "extra")
    assert result.removed_columns == ("z", "y")
    assert result.retyped_columns == ("a",)


def test_an_unfit_column_is_drift_and_hashed_as_it_arrived(store: Path) -> None:
    schema = pa.schema({"id": pa.int64()})
    after = with_column(ORDERS, "id", pa.array(["secret", "2", "3"]))
    result = compare(store, ORDERS, after, schema=schema)
    assert result.unfit_columns == ("id",)
    assert result.retyped_columns == result.changed_columns == ()
    assert result.actual.columns[0].type == "string"
    [note] = result.notes
    assert note.startswith('Column "id" has the type string and is declared as int64')
    assert "secret" not in note
    assert ". " not in note


def test_an_unfit_column_of_the_same_type_is_drift(store: Path) -> None:
    before = one([1, 2], pa.int64())
    result = compare(store, before, one([1, 2**40], pa.int64()), schema=pa.schema({"x": pa.int8()}))
    assert result.baseline.schema_fingerprint == result.actual.schema_fingerprint
    assert not result
    assert result.unfit_columns == ("x",)
    assert result.changed_columns == ()
    [note] = result.notes
    assert "cannot hold every value exactly" in note


def test_an_absent_declared_or_rounded_column_is_drift(store: Path) -> None:
    result = compare(
        store,
        ORDERS,
        ORDERS.select(["city"]),
        schema=pa.schema({"id": pa.int32()}),
        rounding={"amount": 1},
    )
    assert result.removed_columns == ("id", "amount")


def test_a_rounded_column_of_another_type_is_drift(store: Path) -> None:
    after = with_column(ORDERS, "amount", pa.array(["a", "b", "c"]))
    assert compare(store, ORDERS, after, rounding={"amount": 1}).retyped_columns == ("amount",)


def test_every_line_of_the_report(store: Path) -> None:
    zone = pa.timestamp("us", "Europe/Paris")
    at = [datetime(2026, 3, 1, tzinfo=UTC)]
    before = pa.table(
        {
            "paid_at": pa.array(at, zone),
            "price": pa.array([1.0]),
            "c": pa.array([1]),
            "amount": pa.array([1]),
            "size": pa.array([1]),
            "d": pa.array([1]),
        }
    )
    after = pa.table(
        {
            "a": pa.array([1]),
            "paid_at": pa.array(at, pa.timestamp("us", "UTC")),
            "price": pa.array([2.0]),
            "amount": pa.array([1.0]),
            "size": pa.array(["1"]),
            "d": pa.array(["1"]),
            "b": pa.array([1]),
        }
    )
    result = compare(store, before, after, schema=pa.schema({"d": pa.int64()}))
    assert str(result) == (
        "orders: drift. 1 row, as in the baseline.\n"
        "  changed: price\n"
        "  added: a, b\n"
        "  removed: c\n"
        "  retyped: amount (was integer, now float), size (was integer, now string)\n"
        "  unfit: d\n"
        '  note: Column "d" has the type string and is declared as int64: there is no conversion '
        "from string to integer, and a CSV column stays text when a value in it does not parse as "
        "its type\n"
        "  note: paid_at time zone was Europe/Paris, now UTC"
    )


def test_a_column_name_cannot_forge_a_line_of_the_report(store: Path) -> None:
    forged = "x\norders: match. 1 row.\r\x1b[2K\u2028\u202e"
    escaped = r"x\norders: match. 1 row.\r\x1b[2K\u2028\u202e"
    at = pa.timestamp("us", "UTC")
    before = pa.table({"kept": [1], forged: pa.array([0], at)})
    after = pa.table({"kept": [1], forged: pa.array([0], pa.timestamp("us", "Europe/Paris"))})
    match = compare(store, before, after)
    assert match
    assert str(match) == (
        f"orders: match. 1 row.\n  note: {escaped} time zone was UTC, now Europe/Paris"
    )
    drift = verify(before.select(["kept"]), "orders", directory=store)
    assert str(drift) == f"orders: drift. 1 row, as in the baseline.\n  removed: {escaped}"
    assert drift.removed_columns == (forged,)


def test_a_printable_name_is_reported_as_it_is(store: Path) -> None:
    name = "größe der Ware, 数量 \\n"
    result = compare(store, pa.table({name: [1]}), pa.table({name: [2]}))
    assert str(result).endswith(f"\n  changed: {name}")


def test_a_long_name_is_shortened_in_the_report_alone(store: Path) -> None:
    longest, name = "n" * 300, "a" * 200_000 + "z"
    before = pa.table({longest: [1], name: [1]})
    after = pa.table({longest: [2], name: pa.array([2], pa.int32())})
    result = compare(store, before, after, schema=pa.schema({name: pa.float64()}))
    assert result.changed_columns == (longest, name)
    _, changed, note = str(result).splitlines()
    assert changed == f"  changed: {longest}, {'a' * 147}[...]{'a' * 146}z"
    # What a note says of the column stays.
    assert len(note) < 320
    assert note.endswith("z arrived as integer, and the schema makes it float")


# --- Verifying: the notes -----------------------------------------------------------------------


def test_another_time_zone_is_noted_on_a_match(store: Path) -> None:
    at = [datetime(2026, 3, 1, tzinfo=UTC)]
    before = one(at, pa.timestamp("us", "Europe/Paris"))
    result = compare(store, before, one(at, pa.timestamp("us", "UTC")))
    assert str(result) == ("orders: match. 1 row.\n  note: x time zone was Europe/Paris, now UTC")


@pytest.mark.parametrize(
    ("before", "after", "said"),
    [("UTC", None, "was UTC, now none"), (None, "UTC", "was none, now UTC")],
)
def test_a_time_zone_on_one_side_is_noted(
    store: Path, before: str | None, after: str | None, said: str
) -> None:
    result = compare(
        store, one([0], pa.timestamp("us", before)), one([0], pa.timestamp("us", after))
    )
    assert result.retyped_columns == ("x",)
    assert result.notes == (f"x time zone {said}",)


def test_a_time_zone_lost_with_the_type_is_not_noted(store: Path) -> None:
    result = compare(store, one([0], pa.timestamp("us", "UTC")), one([0], pa.int64()))
    assert result.retyped_columns == ("x",)
    assert result.notes == ()


def test_another_decimal_scale_is_noted_on_a_match(store: Path) -> None:
    amount = [Decimal("1.5")]
    result = compare(store, one(amount, pa.decimal128(5, 2)), one(amount, pa.decimal128(5, 1)))
    assert result
    assert result.notes == ("x decimal scale was 2, now 1",)


def test_a_decimal_scale_on_one_side_is_noted(store: Path) -> None:
    schema = pa.schema({"x": pa.decimal128(5, 0)})
    before = one([Decimal(1)], pa.decimal128(5, 0))
    result = compare(store, before, one([1], pa.int64()), schema=schema)
    assert result
    assert result.notes == (
        "x arrived as integer, and the schema makes it decimal",
        "x decimal scale was 0, now none",
    )


def test_a_column_that_the_schema_converts_is_noted_on_a_match(store: Path) -> None:
    schema = pa.schema({"id": pa.float64()})
    result = compare(store, ORDERS, ORDERS, schema=schema)
    assert result
    assert result.notes == ("id arrived as integer, and the schema makes it float",)


def test_information_does_not_hide_why_a_column_is_unfit(store: Path) -> None:
    names = [f"c{number}" for number in range(11)]
    schema = pa.schema([(name, pa.float64()) for name in names] + [("x", pa.int64())])
    before = pa.table({**{name: [1] for name in names}, "x": [1]})
    after = before.set_column(11, "x", pa.array(["a"]))
    result = compare(store, before, after, schema=schema)
    (unfit,) = [one for one in result.findings if one.kind == "unfit"]
    notes = [line for line in str(result).splitlines() if line.startswith("  note: ")]
    assert notes[0] == f"  note: {unfit.detail}"
    assert notes[-1] == "  note: and 2 more"
    # Only the report puts it first.
    assert result.notes.index(str(unfit.detail)) == 11


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (one([1, 2], pa.int32()), one([1, 2], pa.int64())),
        (one([1, 2], pa.int64()), one([1, None], pa.int64())),
        (one([1, None], pa.int64()), one([1, 2], pa.int64())),
    ],
    ids=["storage", "gained", "lost"],
)
def test_verify_says_nothing_of_storage_or_of_nulls(
    store: Path, before: pa.Table, after: pa.Table
) -> None:
    result = compare(store, before, after)
    assert {str(finding.kind) for finding in result.findings} <= {"changed"}
    assert result.notes == ()


def test_without_column_fingerprints_the_changed_columns_are_unknown(store: Path) -> None:
    unknown = (
        "the baseline has no column fingerprints, so whether and which columns changed is unknown"
    )
    after = with_column(ORDERS, "id", pa.array([1, 2, 4]))
    result = compare(store, ORDERS, after, column_fingerprints=False)
    assert not result
    assert result.changed_columns == ()
    assert result.notes == (unknown,)
    assert not any(column.fingerprint for column in result.actual.columns)
    assert verify(ORDERS, "orders", directory=store).notes == ()


PAIRS = pa.table({"x": [1, 2], "y": ["a", "b"]})


def test_values_paired_differently_are_noted(store: Path) -> None:
    result = compare(store, PAIRS, pa.table({"x": [1, 2], "y": ["b", "a"]}))
    assert not result
    assert result.changed_columns == ()
    assert result.notes == ("the same values, paired differently across rows",)


@pytest.mark.parametrize("after", [PAIRS.take([1, 0]), pa.table({"x": [1, 2], "y": ["b", "a"]})])
def test_with_row_order_both_causes_are_noted(store: Path, after: pa.Table) -> None:
    result = compare(store, PAIRS, after, row_order=True)
    assert not result
    assert result.changed_columns == ()
    assert result.notes == (
        "the same values, with the rows in another order or paired differently across rows",
    )


def test_an_unfit_column_is_not_taken_for_another_pairing(store: Path) -> None:
    before = pa.table({"x": pa.array([1, 2]), "y": ["a", "b"]})
    after = pa.table({"x": pa.array([1, 300]), "y": ["a", "b"]})
    result = compare(store, before, after, schema=pa.schema({"x": pa.int8()}))
    assert result.unfit_columns == ("x",)
    assert not any("paired" in note for note in result.notes)


def test_with_column_order_another_order_is_noted(store: Path) -> None:
    result = compare(store, PAIRS, PAIRS.select(["y", "x"]), column_order=True)
    assert not result
    assert result.notes == ("the columns are in another order",)


def test_with_column_order_another_set_of_columns_is_not_another_order(store: Path) -> None:
    after = pa.table({"y": ["a", "b"], "z": [1, 2]})
    assert compare(store, PAIRS, after, column_order=True).notes == ()


def test_columns_in_another_order_are_noted_beside_an_added_one(store: Path) -> None:
    after = pa.table({"y": ["a", "b"], "z": [1, 2], "x": [1, 2]})
    result = compare(store, PAIRS, after, column_order=True)
    assert result.added_columns == ("z",)
    assert result.notes == ("the columns are in another order",)
    freeze(PAIRS, "loose", directory=store)
    assert verify(after, "loose", directory=store).notes == ()


# --- Verifying: the findings --------------------------------------------------------------------


def breaking(kind: str, **fields: str) -> Finding:
    return Finding(kind=FindingKind(kind), severity=Severity.BREAKING, **fields)


def info(kind: str, **fields: str) -> Finding:
    return Finding(kind=FindingKind(kind), severity=Severity.INFO, **fields)


INT8 = pa.schema({"x": pa.int8()})
UTC_TIME, LOCAL_TIME = pa.timestamp("us", "UTC"), pa.timestamp("us")


@pytest.mark.parametrize(
    ("before", "after", "options", "found"),
    [
        (PAIRS, PAIRS, {}, []),
        (one([1], pa.int64()), one([2], pa.int64()), {}, [breaking("changed", column="x")]),
        (PAIRS.select(["x"]), PAIRS, {}, [breaking("added", column="y", after="string")]),
        (PAIRS, PAIRS.select(["x"]), {}, [breaking("removed", column="y", before="string")]),
        (
            one([1], pa.int64()),
            one([1.0], pa.float64()),
            {},
            [breaking("retyped", column="x", before="integer", after="float")],
        ),
        (PAIRS, PAIRS.select(["y", "x"]), {}, []),
        (PAIRS, PAIRS.select(["y", "x"]), {"column_order": True}, [breaking("reordered")]),
        (PAIRS, pa.table({"x": [1, 2], "y": ["b", "a"]}), {}, [breaking("paired")]),
        (
            PAIRS,
            PAIRS.take([1, 0]),
            {"row_order": True},
            [
                breaking(
                    "paired",
                    detail="the same values, with the rows in another order or paired differently "
                    "across rows",
                )
            ],
        ),
        (
            one([1], pa.int64()),
            one([2], pa.int64()),
            {"column_fingerprints": False},
            [breaking("unattributed")],
        ),
        (
            one([1], pa.int64()),
            one([1], pa.int64()),
            {"schema": pa.schema({"x": pa.float64()})},
            [info("converted", column="x", before="integer", after="float")],
        ),
        (
            one([0], UTC_TIME),
            one([0], LOCAL_TIME),
            {},
            [
                breaking("retyped", column="x", before="timestamp_aware", after="timestamp"),
                info("time_zone", column="x", before="UTC", after="none"),
            ],
        ),
        (
            one([Decimal(1)], pa.decimal128(5, 2)),
            one([Decimal(1)], pa.decimal128(5, 0)),
            {},
            [info("scale", column="x", before="2", after="0")],
        ),
    ],
)
def test_the_findings_of_each_difference(
    store: Path, before: pa.Table, after: pa.Table, options: dict[str, Any], found: list[Finding]
) -> None:
    assert compare(store, before, after, **options).findings == tuple(found)


def test_the_finding_of_an_unfit_column_says_why(store: Path) -> None:
    result = compare(store, one([1], pa.int64()), one(["a"], pa.string()), schema=INT8)
    [finding] = result.findings
    assert finding.detail is not None
    assert finding.detail.startswith('Column "x" has the type string and is declared as int8')
    assert finding == breaking(
        "unfit", column="x", before="integer", after="string", detail=finding.detail
    )
    assert result.notes == (finding.detail,)


# --- Tolerances ---------------------------------------------------------------------------------

LIMITS = {"amount": Tolerance(absolute=0.1)}
WITHIN = with_column(ORDERS, "amount", pa.array([1.5, 2.3, 4.0]))
BEYOND = with_column(ORDERS, "amount", pa.array([1.5, 2.3, 8.5]))


def tolerate(
    store: Path, after: pa.Table, before: pa.Table = ORDERS, limits: Any = LIMITS, **options: Any
) -> VerifyResult:
    """Freeze one table with a copy and the options, and verify the other with tolerances."""
    freeze(before, "orders", directory=store, **{"frozen_copy": True, **options})
    return verify(after, "orders", key="id", tolerances=limits, directory=store)


def unapplied(result: VerifyResult) -> str:
    """Return why the tolerances were not applied, once that is known to be drift."""
    assert not result
    (finding,) = (one for one in result.findings if one.kind is FindingKind.TOLERANCES_UNAPPLIED)
    assert (finding.severity, finding.column) == (Severity.BREAKING, None)
    assert finding.detail is not None
    assert finding.detail.startswith("the tolerances were not applied")
    assert f"  note: {finding.detail[:100]}" in str(result)
    return finding.detail


def test_rows_within_tolerance_match(store: Path) -> None:
    result = tolerate(store, WITHIN)
    assert result
    assert str(result) == "orders: match. 3 rows.\n  within tolerance: 1 row"
    assert (result.findings, result.changed_columns) == ((), ())
    assert isinstance(result.diff, TableDiff)
    assert result.diff.rows_within_tolerance == 1
    assert not verify(WITHIN, "orders", directory=store)


def test_rows_beyond_tolerance_are_drift(store: Path) -> None:
    after = pa.concat_tables([BEYOND, ORDERS[:1].set_column(0, "id", pa.array([9]))])
    result = tolerate(store, after)
    assert not result
    assert str(result) == (
        "orders: drift. 1 row added, 1 row changed. 3 rows before, 4 rows after.\n"
        "  changed amount: 1 row, largest move 4.5\n"
        "  within tolerance: 1 row"
    )
    # Not the city, whose fingerprint differs too because a row was added.
    assert result.changed_columns == ("amount",)
    assert result.findings == (breaking("changed", column="amount"),)


def test_rows_added_alone_change_no_column(store: Path) -> None:
    result = tolerate(store, pa.concat_tables([ORDERS, ORDERS[:1].set_column(0, "id", [[9]])]))
    assert str(result) == "orders: drift. 1 row added. 3 rows before, 4 rows after."
    assert (bool(result), result.changed_columns) == (False, ())


def test_a_column_without_a_tolerance_is_compared_exactly(store: Path) -> None:
    result = tolerate(store, with_column(WITHIN, "city", pa.array(["Oslo", "Bonn", None])))
    assert not result
    assert result.changed_columns == ("city",)


def test_equal_fingerprints_do_not_read_the_copy(
    store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_: object) -> NoReturn:
        pytest.fail("the copy was read")

    monkeypatch.setattr("icecrown._gate.read_copy", refuse)
    result = tolerate(store, ORDERS, frozen_copy=False)
    assert (bool(result), result.diff, result.findings) == (True, None, ())
    # Nor does a verify without tolerances.
    assert verify(WITHIN, "orders", directory=store).diff is None


def test_the_source_is_read_once(store: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[Any] = []

    def count(*arguments: Any, **options: Any) -> pa.Table:
        calls.append(arguments)
        return read_table(*arguments, **options)

    freeze(ORDERS, "orders", directory=store, frozen_copy=True)
    monkeypatch.setattr("icecrown._gate.read_table", count)
    assert verify(WITHIN, "orders", key="id", tolerances=LIMITS, directory=store)
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("given", "problem"),
    [
        ({"tolerances": LIMITS}, "tolerances is given without a key"),
        ({"key": "id"}, "key is given without tolerances.*with diff"),
        ({"key": "id", "tolerances": {}}, "key is given without tolerances"),
        ({"key": [], "tolerances": LIMITS}, "key names no column"),
        ({"key": "amount", "tolerances": LIMITS}, "names the key column 'amount'"),
        ({"key": "id", "tolerances": {"amount": 0.1}}, "not a Tolerance"),
    ],
)
def test_a_key_or_tolerances_that_cannot_be_used(store: Path, given: Any, problem: str) -> None:
    freeze(ORDERS, "orders", directory=store)
    with pytest.raises(OptionError, match=problem):
        # Before the source is read, which would be another error.
        verify(store / "gone.parquet", "orders", directory=store, **given)


@pytest.mark.parametrize("after", [ORDERS, BEYOND], ids=["equal", "drift"])
@pytest.mark.parametrize(
    ("given", "problem"),
    [
        ({"key": "gone", "tolerances": LIMITS}, "key names the column 'gone'"),
        ({"key": "id", "tolerances": {"gone": Tolerance(absolute=1)}}, "names the column 'gone'"),
        ({"key": "id", "tolerances": {"city": Tolerance(absolute=1)}}, "hashed as string"),
    ],
)
def test_a_mistake_does_not_wait_for_the_day_of_drift(
    store: Path, after: pa.Table, given: Any, problem: str
) -> None:
    freeze(ORDERS, "orders", directory=store)
    with pytest.raises(OptionError, match=problem):
        verify(after, "orders", directory=store, **given)


def test_without_a_copy_the_tolerances_are_not_applied(store: Path) -> None:
    result = tolerate(store, WITHIN, frozen_copy=False)
    detail = unapplied(result)
    assert "No frozen copy for snapshot" in detail
    assert detail.endswith("and helps only from the next change.")
    assert str(result).startswith(
        "orders: drift. 3 rows, as in the baseline.\n  changed: amount\n  note: "
    )
    assert (result.diff, result.changed_columns) == (None, ("amount",))


def test_a_stale_or_damaged_copy_is_not_used(store: Path) -> None:
    freeze(BEYOND, "other", directory=store, frozen_copy=True)
    freeze(ORDERS, "orders", directory=store)
    copy = store / "frozen" / "orders.parquet"
    (store / "frozen" / "other.parquet").rename(copy)
    given: Any = {"key": "id", "tolerances": LIMITS, "directory": store}
    assert "is not of this baseline" in unapplied(verify(WITHIN, "orders", **given))
    copy.write_bytes(b"not Parquet")
    assert "cannot be read as a Parquet file" in unapplied(verify(WITHIN, "orders", **given))
    assert verify(ORDERS, "orders", **given)


@pytest.mark.parametrize(
    ("ids", "problem"),
    [([1, 2, 2], "is not unique in the side after"), ([1, 2, None], "is null in 1 row")],
)
def test_a_key_that_matches_no_rows_is_drift(store: Path, ids: list[Any], problem: str) -> None:
    result = tolerate(store, with_column(WITHIN, "id", pa.array(ids, pa.int64())))
    assert problem in unapplied(result)
    assert (result.diff, result.changed_columns) == (None, ("id", "amount"))


def moved_columns(copy: Path) -> None:
    pq.write_table(pq.read_table(copy).rename_columns(["id", "a", "b", "c"]), copy)


def moved_values(copy: Path) -> None:
    pq.write_table(with_column(pq.read_table(copy), "amount", pa.array([1.0, 2.0, 3.0])), copy)


def moved_types(copy: Path) -> None:
    pq.write_table(with_column(pq.read_table(copy), "amount", pa.array([[1], [2], [3]])), copy)


def moved_hashes(copy: Path) -> None:
    table = pq.read_table(copy)
    pq.write_table(with_column(table, "icecrown.row_hash", table[3].take([1, 0, 2])), copy)


LONG_NAME = "tests.test_orders.test_daily"  # as long as a default name of the pytest plugin
DAMAGED = "The frozen copy cannot be read as a Parquet file, as when it was cut off or changed."
STALE = "The frozen copy is not of this baseline, as after a branch switch:"
RESTORE = (
    "Restore it. Accepting with a copy makes the current data the baseline, and helps only from "
    "the next change."
)


@pytest.mark.parametrize(
    ("damage", "ids", "cause"),
    [
        (Path.unlink, [1, 2, 3], f'No frozen copy for snapshot "{LONG_NAME}": there is no file '),
        (lambda copy: copy.write_bytes(b""), [1, 2, 3], f"{DAMAGED} File: "),
        (moved_columns, [1, 2, 3], f"{STALE} it has other columns. File: "),
        (moved_values, [1, 2, 3], f"{STALE} it has other values. File: "),
        (moved_types, [1, 2, 3], f"{STALE} it does not fit the schema. File: "),
        (moved_hashes, [1, 2, 3], f"{STALE} its row hashes are wrong. File: "),
        (lambda _: None, [1, 2, None], 'The key "id" is null in 1 row of the side after'),
        (lambda _: None, [1, 2, 2], 'The key "id" is not unique in the side after'),
    ],
    ids=["missing", "damaged", "columns", "values", "types", "hashes", "null-key", "repeated-key"],
)
def test_the_report_gives_the_whole_reason(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    damage: Callable[[Path], object],
    ids: list[Any],
    cause: str,
) -> None:
    monkeypatch.chdir(tmp_path)
    freeze(ORDERS, LONG_NAME, frozen_copy=True)
    damage(Path(f".icecrown/frozen/{LONG_NAME}.parquet"))
    after = with_column(WITHIN, "id", pa.array(ids, pa.int64()))
    given: Any = {"key": "id", "tolerances": LIMITS}
    result = verify(after, LONG_NAME, **given)
    detail = unapplied(result)
    start = f"  note: the tolerances were not applied. {cause}"
    assert f"  note: {detail}" in str(result).split("\n")
    assert f"  note: {detail}".startswith(start)

    # In a longer store path, only the path may lose its middle.
    result = verify(after, LONG_NAME, **given, directory=tmp_path / ".icecrown")
    detail = unapplied(result)
    assert (str(tmp_path) in detail) is (ids == [1, 2, 3])
    end = f". {RESTORE}" if str(tmp_path) in detail else detail[-100:]
    # Not as folders of the test, because some systems refuse a path that is this long.
    for root in (str(tmp_path), "/home/runner/work/shop/shop", "/srv" + "/deep" * 200):
        moved = replace(result.findings[0], detail=detail.replace(str(tmp_path), root))
        (note,) = str(replace(result, findings=(moved,))).split("\n")[1:]
        assert note.startswith(start)
        assert note.endswith(end)


@pytest.mark.parametrize("unfit", [True, False], ids=["breaking", "information"])
def test_no_number_of_notes_hides_that_the_tolerances_were_not_applied(
    store: Path, unfit: bool
) -> None:
    ids = pa.array([1, 2, 3])
    before = pa.table({"id": ids} | {f"c{number}": [1, 2, 3] for number in range(12)})
    # Text that the declared type refuses, or that it converts.
    moved = ["1", "2", "x" if unfit else "9"]
    after = pa.table({"id": ids} | {f"c{number}": moved for number in range(12)})
    limits = {"c0": Tolerance(absolute=5)}
    declared = pa.schema([(f"c{number}", pa.int64()) for number in range(12)])
    result = tolerate(store, after, before, limits, frozen_copy=False, schema=declared)
    unapplied(result)
    assert "  note: and 3 more" in str(result)


@pytest.mark.parametrize("ids", [None, ["1", "2", "3"]], ids=["removed", "retyped"])
def test_rows_without_their_key_column_are_not_compared(store: Path, ids: Any) -> None:
    after = WITHIN.drop_columns(["id"]) if ids is None else with_column(WITHIN, "id", pa.array(ids))
    result = tolerate(store, after)
    assert "these key columns are not on both sides with the same type: id" in unapplied(result)
    assert result.diff is not None
    assert result.diff.rows_changed is None
    assert result.changed_columns == ("amount",)
    assert str(result).startswith("orders: drift. 3 rows, as in the baseline.\n  changed: amount\n")


def test_an_added_column_is_drift_whatever_the_rows_say(store: Path) -> None:
    result = tolerate(store, WITHIN.append_column("new", pa.array([1, 2, 3])))
    assert result.diff
    assert not result
    assert result.findings == (breaking("added", column="new", after="integer"),)
    assert str(result) == (
        "orders: drift. 3 rows, as in the baseline.\n  within tolerance: 1 row\n  added: new"
    )


@pytest.mark.parametrize("after", [ORDERS, WITHIN], ids=["order alone", "values too"])
@pytest.mark.parametrize("declared", [True, False])
def test_another_order_of_the_columns_is_drift_when_it_counts(
    store: Path, after: pa.Table, declared: bool
) -> None:
    result = tolerate(store, after.select(["amount", "id", "city"]), column_order=declared)
    assert bool(result) is not declared
    assert result.findings == ((breaking("reordered"),) if declared else ())


@pytest.mark.parametrize("declared", [True, False])
def test_another_order_of_the_rows_is_drift_when_it_counts(store: Path, declared: bool) -> None:
    result = tolerate(store, WITHIN.take([1, 0, 2]), row_order=declared)
    assert bool(result) is not declared
    assert result.findings == ((breaking("rows_reordered"),) if declared else ())
    assert ("  note: the rows are in another order" in str(result)) is declared


def test_another_time_zone_or_scale_is_noted_once(store: Path) -> None:
    def table(zone: str, scale: int, second: int) -> pa.Table:
        return pa.table(
            {
                "id": [1],
                "at": pa.array([second], pa.timestamp("s", zone)),
                "price": pa.array([Decimal(second)], pa.decimal128(9, scale)),
            }
        )

    limits = {"at": Tolerance(absolute=1), "price": Tolerance(absolute=1)}
    after = table("Europe/Oslo", 3, 11)
    result = tolerate(store, after, before=table("UTC", 2, 10), limits=limits)
    # The gate calls neither drift, with tolerances or without.
    assert result
    assert result.findings == (
        info("time_zone", column="at", before="UTC", after="Europe/Oslo"),
        info("scale", column="price", before="2", after="3"),
    )


def test_a_rounded_column_has_a_tolerance_too(store: Path) -> None:
    before = with_column(ORDERS, "amount", pa.array([1.04, 2.04, 3.04]))
    # Equal once rounded; rounded to another number but within the tolerance; and beyond it.
    after = with_column(ORDERS, "amount", pa.array([0.96, 2.06, 3.5]))
    limits = {"amount": Tolerance(absolute=0.05)}
    result = tolerate(store, after, before=before, limits=limits, rounding={"amount": 1})
    assert result.diff is not None
    assert (result.diff.rows_changed, result.diff.rows_within_tolerance) == (1, 1)
    given: Any = {"key": "id", "tolerances": limits, "directory": store}
    assert verify(with_column(after, "amount", pa.array([0.96, 2.06, 3.04])), "orders", **given)


def test_an_unfit_column_is_drift_whatever_the_rows_say(store: Path) -> None:
    schema = pa.schema({"city": pa.int64()})
    before = with_column(ORDERS, "city", pa.array([1, 2, 3]))
    after = with_column(WITHIN, "city", pa.array(["1", "x", "3"]))
    result = tolerate(store, after, before=before, schema=schema)
    assert not result
    assert (result.unfit_columns, result.changed_columns) == (("city",), ())
    assert result.diff is not None
    assert result.diff.rows_within_tolerance == 1
    # Also when it is the one with the tolerance.
    limits = {"city": Tolerance(absolute=1)}
    again = verify(after, "orders", key="id", tolerances=limits, directory=store)
    assert (again.unfit_columns, again.changed_columns) == (("city",), ("amount",))


def test_rows_tell_what_absent_column_fingerprints_do_not(store: Path) -> None:
    result = tolerate(store, BEYOND, column_fingerprints=False)
    assert result.findings == (breaking("changed", column="amount"),)
    copy = store / "frozen" / "orders.parquet"
    copy.unlink()
    again = verify(BEYOND, "orders", key="id", tolerances=LIMITS, directory=store)
    unapplied(again)
    assert again.findings[1] == breaking("unattributed")


def test_neither_text_nor_repr_holds_a_key_or_a_value(store: Path) -> None:
    before = pa.table({"id": ["k-7731", "k-2"], "amount": [5150.0, 1.0]})
    after = pa.table({"id": ["k-7731", "k-2"], "amount": [5177.0, 1.05]})
    compared = tolerate(store, after, before=before)
    repeated = with_column(after, "id", pa.array(["k-7731", "k-7731"]))
    given: Any = {"key": "id", "tolerances": LIMITS, "directory": store}
    unmatched = verify(repeated, "orders", **given)
    (store / "frozen" / "orders.parquet").unlink()
    for result in (compared, unmatched, verify(after, "orders", **given)):
        assert not result
        for text in (str(result), repr(result)):
            assert not any(cell in text for cell in ("k-7731", "5150", "5177"))


# --- Without pandas -----------------------------------------------------------------------------


WITHOUT_PANDAS = """
import sys
import icecrown

assert "pandas" not in sys.modules


class NoPandas:
    def find_spec(self, name, path=None, target=None):
        if name == "pandas":
            raise ModuleNotFoundError(name)


# pyarrow itself imports pandas where it is installed, so it has to look as if it were not.
sys.meta_path.insert(0, NoPandas())
import pyarrow as pa

table = pa.table({"x": pa.array([1, 2])})
icecrown.freeze(table, "orders", directory=sys.argv[1])
assert icecrown.verify(table, "orders", directory=sys.argv[1])
assert "pandas" not in sys.modules
assert "icecrown._sources._pandas" not in sys.modules
"""


def test_an_arrow_table_needs_no_pandas(store: Path) -> None:
    done = subprocess.run(
        [sys.executable, "-c", WITHOUT_PANDAS, store], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr
