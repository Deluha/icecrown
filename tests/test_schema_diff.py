"""The schema diff: what counts as a difference, how much it matters, and what is compared."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import FrozenInstanceError
from typing import TYPE_CHECKING, Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from hypothesis import given

import strategies
from icecrown import (
    ConfigError,
    Finding,
    FindingKind,
    OptionError,
    SchemaDiff,
    Severity,
    SourceError,
    UnsupportedDataError,
    diff_schema,
    freeze,
    verify,
)
from icecrown import diff as diff_tables  # `diff` is a local name all over this file.

if TYPE_CHECKING:
    from pathlib import Path

BREAKING, WARNING, INFO = Severity.BREAKING, Severity.WARNING, Severity.INFO
WITHOUT_REFERENCE = "The option url_env is given with a table, which is not read from a database"


@pytest.fixture(autouse=True)
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ICECROWN_DB_URL", raising=False)
    return tmp_path


def table(**columns: pa.DataType) -> pa.Table:
    """Return a table with one row of nulls, in columns of these types."""
    return pa.table({name: pa.nulls(1, arrow) for name, arrow in columns.items()})


def facts(diff: SchemaDiff) -> list[tuple[object, ...]]:
    return [
        (str(one.kind), one.severity, one.column, one.before, one.after) for one in diff.findings
    ]


# --- The kinds ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [
        (
            table(x=pa.int64(), y=pa.string()),
            table(x=pa.int64()),
            ("removed", BREAKING, "y", "string", None),
        ),
        (
            table(x=pa.int64()),
            table(x=pa.int64(), y=pa.string()),
            ("added", WARNING, "y", None, "string"),
        ),
        (
            table(x=pa.int32()),
            table(x=pa.float64()),
            ("retyped", BREAKING, "x", "integer", "float"),
        ),
        (
            table(x=pa.int64(), y=pa.int64()),
            table(y=pa.int64(), x=pa.int64()),
            ("reordered", WARNING, None, None, None),
        ),
        (
            table(x=pa.int32()),
            table(x=pa.int64()),
            ("storage", INFO, "x", "int32", "int64"),
        ),
        (
            table(x=pa.timestamp("us", "UTC")),
            table(x=pa.timestamp("us", "Europe/Paris")),
            ("time_zone", INFO, "x", "UTC", "Europe/Paris"),
        ),
        (
            table(x=pa.decimal128(5, 2)),
            table(x=pa.decimal128(5, 1)),
            ("scale", INFO, "x", "2", "1"),
        ),
        (pa.table({"x": [1]}), table(x=pa.int64()), ("nulls", INFO, "x", "none", "some")),
        (table(x=pa.int64()), pa.table({"x": [1]}), ("nulls", INFO, "x", "some", "none")),
    ],
    ids=["removed", "added", "retyped", "reordered", "storage", "zone", "scale", "gained", "lost"],
)
def test_each_kind_has_its_severity(
    before: pa.Table, after: pa.Table, expected: tuple[object, ...]
) -> None:
    diff = diff_schema(before, after)
    assert facts(diff) == [expected]
    assert bool(diff) is (expected[1] is not BREAKING)


def test_values_and_the_order_of_rows_are_no_matter_of_the_schema() -> None:
    assert str(diff_schema(pa.table({"x": [1, 2]}), pa.table({"x": [3, 2, 1]}))) == "schema: equal."


def test_a_column_that_only_one_side_has_does_not_reorder() -> None:
    before = table(x=pa.int64(), y=pa.int64())
    after = table(new=pa.int64(), x=pa.int64(), y=pa.int64())
    assert [one.kind for one in diff_schema(before, after).findings] == [FindingKind.ADDED]
    after = after.select(["y", "new", "x"])
    kinds = [one.kind for one in diff_schema(before, after).findings]
    assert kinds == [FindingKind.ADDED, FindingKind.REORDERED]


def test_a_retyped_column_says_nothing_of_its_storage_but_of_its_nulls() -> None:
    diff = diff_schema(pa.table({"x": [1]}), table(x=pa.float32()))
    assert [one.kind for one in diff.findings] == [FindingKind.RETYPED, FindingKind.NULLS]


def test_a_decimal_that_becomes_another_type_has_no_scale_to_compare() -> None:
    before, after = table(x=pa.decimal128(5, 2)), table(x=pa.float64())
    for diff in (diff_schema(before, after), diff_schema(after, before)):
        assert [one.kind for one in diff.findings] == [FindingKind.RETYPED]


def test_the_precision_of_a_decimal_is_not_reported() -> None:
    assert not diff_schema(table(x=pa.decimal128(5, 2)), table(x=pa.decimal128(9, 2))).findings


# --- The report ---------------------------------------------------------------------------------


def test_the_report_of_a_breaking_change() -> None:
    before = table(id=pa.int32(), discount=pa.float64(), amount=pa.int64(), note=pa.string())
    after = table(note=pa.string(), id=pa.int64(), amount=pa.float64(), channel=pa.string())
    diff = diff_schema(before, after)
    assert not diff
    assert str(diff) == (
        "schema: breaking. 2 breaking changes, 2 warnings, 1 note.\n"
        "  added (warning): channel\n"
        "  removed: discount\n"
        "  retyped: amount (was integer, now float)\n"
        "  warning: the columns are in another order\n"
        "  note: id storage was int32, now int64"
    )


@pytest.mark.parametrize(
    ("before", "after", "headline"),
    [
        (table(x=pa.int64()), table(x=pa.int64()), "schema: equal."),
        (table(x=pa.int64()), table(x=pa.int32()), "schema: compatible. 1 note."),
        (
            table(x=pa.int64()),
            table(x=pa.int32(), y=pa.int64(), z=pa.int64()),
            "schema: compatible. 2 warnings, 1 note.",
        ),
        (table(x=pa.int64()), table(x=pa.string()), "schema: breaking. 1 breaking change."),
    ],
)
def test_the_headline_leaves_out_what_there_is_none_of(
    before: pa.Table, after: pa.Table, headline: str
) -> None:
    assert str(diff_schema(before, after)).split("\n")[0] == headline


def test_information_does_not_hide_why_a_column_is_unfit() -> None:
    names = [f"c{number}" for number in range(11)]
    before = pa.table({**{name: pa.array([1], pa.int32()) for name in names}, "x": [1]})
    after = pa.table({**{name: [1] for name in names}, "x": ["a"]})
    soul = freeze(before, "orders", schema=pa.schema([("x", pa.int64())]))
    diff = diff_schema(soul, after)
    lines = str(diff).split("\n")
    assert lines[1:3] == ["  unfit: x", f"  note: {diff.findings[-1].detail}"]
    assert lines[-1] == "  note: and 2 more"
    assert [one.kind for one in diff.findings[:-1]] == [FindingKind.STORAGE] * 11


def test_a_hostile_column_name_stays_on_its_line() -> None:
    name = "a\n  removed: b\x1b[31m{0.kind}"
    diff = diff_schema(pa.table({name: pa.array([1], pa.int32())}), pa.table({name: [1]}))
    assert diff.findings[0].column == name
    lines = str(diff).split("\n")
    assert len(lines) == 2
    assert "\x1b" not in lines[1]
    assert "{0.kind} storage was int32, now int64" in lines[1]


def test_a_schema_diff_cannot_be_changed() -> None:
    diff: Any = SchemaDiff(findings=())
    assert diff
    with pytest.raises(FrozenInstanceError):
        diff.findings = (Finding(kind=FindingKind.ADDED, severity=WARNING),)


# --- The sides ----------------------------------------------------------------------------------


def test_a_table_beside_a_soul_gets_the_types_that_the_soul_declares() -> None:
    given = pa.table({"x": pa.array([1], pa.int64())})
    schema = pa.schema([("x", pa.float64())])
    soul = freeze(given, "orders", schema=schema)
    assert diff_schema(soul, given).findings == ()
    assert diff_schema(given, soul).findings == ()
    # What it arrived as is still compared.
    narrow = pa.table({"x": pa.array([1], pa.int32())})
    assert facts(diff_schema(soul, narrow)) == [("storage", INFO, "x", "int64", "int32")]
    assert facts(diff_schema(narrow, soul)) == [("storage", INFO, "x", "int32", "int64")]


def test_a_soul_says_whether_a_nan_is_a_null() -> None:
    whole, missing = pa.table({"x": [1.0]}), pa.table({"x": [float("nan")]})
    for nan_is_null, kinds in ((True, [FindingKind.NULLS]), (False, [])):
        soul = freeze(whole, str(nan_is_null).lower(), nan_is_null=nan_is_null)
        assert [one.kind for one in diff_schema(soul, missing).findings] == kinds
        assert [one.kind for one in diff_schema(missing, soul).findings] == kinds


def test_a_column_that_does_not_fit_breaks_on_either_side() -> None:
    soul = freeze(pa.table({"x": [1]}), "orders", schema=pa.schema([("x", pa.int64())]))
    other = pa.table({"x": ["a"]})
    for diff, types in (
        (diff_schema(soul, other), ("integer", "string")),
        (diff_schema(other, soul), ("string", "integer")),
    ):
        assert facts(diff) == [("unfit", BREAKING, "x", *types)]
        detail = diff.findings[0].detail
        assert detail is not None
        assert '"x"' in detail
        assert "schema: breaking. 1 breaking change.\n  unfit: x\n  note: " in str(diff)


def test_an_unfit_column_that_the_soul_lacks_is_reported_as_both() -> None:
    schema = pa.schema([("x", pa.int64())])
    freeze(pa.table({"x": [1], "y": [1]}), "orders", schema=schema)
    # The soul of a table that lost the column still declares its type.
    soul = verify(pa.table({"y": [1]}), "orders").actual
    other = pa.table({"x": ["a"], "y": [1]})
    assert facts(diff_schema(soul, other)) == [
        ("added", WARNING, "x", None, "string"),
        ("unfit", BREAKING, "x", None, "string"),
    ]
    assert facts(diff_schema(other, soul)) == [
        ("removed", BREAKING, "x", "string", None),
        ("unfit", BREAKING, "x", "string", None),
    ]


def test_two_souls_are_compared_as_they_are() -> None:
    before = freeze(pa.table({"x": [1]}), "before", schema=pa.schema([("x", pa.float64())]))
    after = freeze(pa.table({"x": [1]}), "after")
    assert facts(diff_schema(before, after)) == [("retyped", BREAKING, "x", "float", "integer")]
    assert diff_schema(before, before).findings == ()


def test_the_option_column_order_changes_nothing() -> None:
    given = table(x=pa.int64(), y=pa.int64())
    for name, column_order in (("on", True), ("off", False)):
        soul = freeze(given, name, column_order=column_order)
        kinds = [one.kind for one in diff_schema(soul, given.select(["y", "x"])).findings]
        assert kinds == [FindingKind.REORDERED]


def test_references_start_at_the_working_directory(folder: Path) -> None:
    pq.write_table(pa.table({"x": pa.array([1], pa.int32())}), folder / "before.parquet")
    pq.write_table(pa.table({"x": [1]}), folder / "after.parquet")
    expected = [("storage", INFO, "x", "int32", "int64")]
    assert facts(diff_schema("before.parquet", "after.parquet")) == expected
    assert facts(diff_schema(folder / "before.parquet", pa.table({"x": [1]}))) == expected
    with pytest.raises(SourceError):
        diff_schema("before.parquet", "gone.parquet")
    with pytest.raises(ConfigError):
        diff_schema("before.parquet", "nothing-known")


def test_what_is_no_table_is_refused() -> None:
    wrong: Any = [1]
    with pytest.raises(UnsupportedDataError):
        diff_schema(table(x=pa.int64()), wrong)


# --- The index of a DataFrame -------------------------------------------------------------------


def test_the_index_of_a_dataframe() -> None:
    pd = pytest.importorskip("pandas")
    frame = pd.DataFrame({"x": [1]}, index=pd.Index([7], name="key"))
    plain = pa.table({"x": [1]})
    with pytest.raises(OptionError):
        diff_schema(plain, frame)
    assert diff_schema(plain, frame, index=False).findings == ()
    assert [one.column for one in diff_schema(plain, frame, index=True).findings] == ["key"]
    # A soul has recorded what its index is, and the argument goes before that.
    soul = freeze(frame, "orders", index=True)
    assert diff_schema(soul, frame).findings == ()
    assert diff_schema(frame, soul).findings == ()
    assert facts(diff_schema(soul, frame, index=False)) == [
        ("removed", BREAKING, "key", "integer", None)
    ]


def test_an_invalid_index_is_refused_whatever_the_sides_are() -> None:
    wrong: Any = "yes"
    soul = freeze(table(x=pa.int64()), "orders")
    for side in (soul, table(x=pa.int64())):
        with pytest.raises(OptionError, match="index"):
            diff_schema(side, side, index=wrong)


# --- The variable of a database -----------------------------------------------------------------


def test_url_env_needs_a_reference() -> None:
    given = table(x=pa.int64())
    soul = freeze(given, "orders")
    for before, after in ((given, given), (soul, given), (soul, soul)):
        with pytest.raises(OptionError, match=WITHOUT_REFERENCE):
            diff_schema(before, after, url_env="SHOP_URL")
        with pytest.raises(OptionError) as caught:
            diff_schema(before, after, url_env="sqlite:///hidden.db")
        assert WITHOUT_REFERENCE not in str(caught.value)
        assert "hidden" not in str(caught.value)


def test_a_database_beside_a_table_and_beside_a_soul_with_a_row_order(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("sqlalchemy")
    path = folder / "shop.db"
    with closing(sqlite3.connect(path)) as connection:
        connection.executescript("CREATE TABLE sales (id INTEGER); INSERT INTO sales VALUES (1);")
    monkeypatch.setenv("SHOP_URL", f"sqlite:///{path}")
    given = pa.table({"id": [1]})
    # A table of a database has no order of its own, which a schema does not need.
    soul = freeze(given, "sales", row_order=True, frozen_copy=True)
    for side in (given, soul, "sql:sales"):
        assert diff_schema(side, "sql:sales", url_env="SHOP_URL").findings == ()
        assert diff_schema("sql:sales", side, url_env="SHOP_URL").findings == ()
    query = folder / "sales.sql"
    query.write_text("SELECT id FROM sales", encoding="utf-8")
    assert diff_schema(given, query, url_env="SHOP_URL").findings == ()
    assert diff_schema(query, given, url_env="SHOP_URL").findings == ()
    with pytest.raises(ConfigError, match="ICECROWN_DB_URL"):
        diff_schema(given, "sql:sales")
    # The rows do need one.
    with pytest.raises(OptionError, match="row_order is set, and a table has no order"):
        diff_tables(soul, "sql:sales", key="id", url_env="SHOP_URL")


# --- Properties ---------------------------------------------------------------------------------


@given(sample=strategies.samples())
def test_a_table_has_the_schema_of_itself(sample: strategies.Sample) -> None:
    assert str(diff_schema(sample.table, sample.table)) == "schema: equal."


@given(before=strategies.samples(), after=strategies.samples())
def test_swapping_the_sides_swaps_added_and_removed(
    before: strategies.Sample, after: strategies.Sample
) -> None:
    there = diff_schema(before.table, after.table)
    back = diff_schema(after.table, before.table)

    def columns(diff: SchemaDiff, kind: FindingKind) -> list[str | None]:
        return [one.column for one in diff.findings if one.kind is kind]

    assert columns(there, FindingKind.ADDED) == columns(back, FindingKind.REMOVED)
    assert columns(there, FindingKind.REMOVED) == columns(back, FindingKind.ADDED)
    # Of a column that both have, each difference reads the same from the other side.
    swapped = {(one.kind, one.column, one.after, one.before) for one in back.findings}
    one_sided = {FindingKind.ADDED, FindingKind.REMOVED}
    for one in there.findings:
        if one.kind not in one_sided:
            assert (one.kind, one.column, one.before, one.after) in swapped
