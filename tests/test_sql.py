"""The SQL source: what a database returns as a table, and an error that never shows its URL."""

from __future__ import annotations

import datetime as dt
import sqlite3
import sys
import traceback
import uuid
from contextlib import closing
from decimal import Decimal
from typing import TYPE_CHECKING, Any

import pyarrow as pa
import pytest

from icecrown import (
    ConfigError,
    IcecrownError,
    OptionError,
    SourceError,
    UnsupportedDataError,
    freeze,
    verify,
)
from icecrown._sources import Request, _sql, read_table

if TYPE_CHECKING:
    from pathlib import Path

HIDDEN = "hidden"
NAIVE = dt.datetime(2026, 3, 1, 8, 30, 0, 5)  # noqa: DTZ001  # a datetime without a zone is the case
EAST = dt.timezone(dt.timedelta(hours=2))


@pytest.fixture(autouse=True)
def database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Make a database with one table, and point the default variable at it."""
    path = tmp_path / "shop.db"
    with closing(sqlite3.connect(path)) as connection:
        connection.executescript(
            """
            CREATE TABLE orders (id INTEGER, amount REAL, note TEXT, receipt BLOB, gone TEXT);
            INSERT INTO orders VALUES (1, 19.5, 'a', x'00ff', NULL), (2, NULL, '', NULL, NULL);
            CREATE VIEW large AS SELECT id FROM orders WHERE amount > 10;
            CREATE TABLE "Order % :x" ("select" INTEGER);
            INSERT INTO "Order % :x" VALUES (7);
            """
        )
    monkeypatch.setenv("ICECROWN_DB_URL", f"sqlite:///{path}")
    return path


def read(reference: str | Path, *, row_order: bool = False, url_env: str | None = None) -> pa.Table:
    request = Request(schema=None, row_order=row_order, url_env=url_env)
    return read_table(reference, index=None, request=request)


def run(folder: Path, query: str, *, row_order: bool = False) -> pa.Table:
    path = folder / "query.sql"
    path.write_bytes(query.encode())
    return read(path, row_order=row_order)


def column(*values: object) -> pa.ChunkedArray:
    """Return a column of a synthetic result set, each value in a batch of its own."""
    return _sql._to_table(["x"], [[(value,)] for value in values]).column("x")


def assert_hidden(error: BaseException) -> None:
    assert HIDDEN not in str(error)
    assert HIDDEN not in "".join(traceback.format_exception(error))
    assert error.__cause__ is None
    assert error.__context__ is None


# --- Tables -------------------------------------------------------------------------------------


@pytest.mark.parametrize("reference", ["sql:orders", "sql:main.orders"])
def test_a_table_is_read_with_the_types_of_its_values(reference: str) -> None:
    table = read(reference)
    assert table.equals(
        pa.table(
            {
                "id": pa.array([1, 2]),
                "amount": pa.array([19.5, None]),
                "note": pa.array(["a", ""]),
                "receipt": pa.array([b"\x00\xff", None]),
                "gone": pa.nulls(2),
            }
        )
    )


def test_a_view_is_read() -> None:
    assert read("sql:large").to_pydict() == {"id": [1]}


def test_a_name_is_quoted() -> None:
    assert read("sql:Order % :x").to_pydict() == {"select": [7]}


@pytest.mark.parametrize(
    "reference", ["sql:order", "sql:main.order", "sql:orders; DROP TABLE orders"]
)
def test_a_table_that_does_not_exist_is_named(reference: str) -> None:
    with pytest.raises(SourceError, match="no table or view") as caught:
        read(reference)
    assert reference.removeprefix("sql:") in str(caught.value)


def test_a_table_has_no_order() -> None:
    with pytest.raises(OptionError, match="a table has no order"):
        read("sql:orders", row_order=True)


# --- Query files --------------------------------------------------------------------------------


def test_a_query_runs_as_it_is_written(tmp_path: Path) -> None:
    query = "\ufeffSELECT '%s 100% :id ::x' AS text, 'a\r\nb' AS lines, 7 % 4 AS rest -- é :x %"
    assert run(tmp_path, query).to_pylist() == [
        {"text": "%s 100% :id ::x", "lines": "a\r\nb", "rest": 3}
    ]


def test_a_column_name_keeps_its_dots(tmp_path: Path) -> None:
    assert run(tmp_path, 'SELECT 1 AS "a.x", 2 AS "b.x"').column_names == ["a.x", "b.x"]


def test_two_columns_of_one_name_are_refused(tmp_path: Path) -> None:
    (tmp_path / "query.sql").write_text("SELECT 1 AS x, 2 AS x")
    with pytest.raises(UnsupportedDataError, match='More than one column is named "x"'):
        freeze(tmp_path / "query.sql", "twice", directory=tmp_path / "store")


def test_a_query_without_rows_keeps_its_columns(tmp_path: Path) -> None:
    table = run(tmp_path, "SELECT id, note FROM orders WHERE id > 5")
    assert table.schema == pa.schema({"id": pa.null(), "note": pa.null()})
    assert table.num_rows == 0


def test_more_rows_than_a_batch_are_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_sql, "_BATCH", 3)
    query = (
        "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n WHERE x < 8) "
        "SELECT x, CASE WHEN x > 6 THEN 'late' END AS y FROM n ORDER BY x"
    )
    assert run(tmp_path, query, row_order=True).to_pydict() == {
        "x": list(range(1, 9)),
        "y": [None] * 6 + ["late"] * 2,
    }


@pytest.mark.parametrize("query", ["CREATE TABLE made (x)", "DELETE FROM orders", ""])
def test_a_query_without_a_result_is_refused_and_rolled_back(
    tmp_path: Path, database: Path, query: str
) -> None:
    with pytest.raises(SourceError, match="no result"):
        run(tmp_path, query)
    with closing(sqlite3.connect(database)) as connection:
        assert connection.execute("SELECT count(*) FROM orders").fetchone() == (2,)
        assert not connection.execute("SELECT 1 FROM sqlite_master WHERE name = 'made'").fetchall()


def test_a_change_that_returns_rows_is_rolled_back(tmp_path: Path) -> None:
    if sqlite3.sqlite_version_info < (3, 35):
        pytest.skip("this SQLite has no RETURNING")
    assert run(tmp_path, "DELETE FROM orders RETURNING id").num_rows == 2
    assert read("sql:orders").num_rows == 2


def test_a_missing_query_file_is_a_source_error(tmp_path: Path) -> None:
    with pytest.raises(SourceError, match="There is no file"):
        read(tmp_path / "query.sql")


@pytest.mark.parametrize("content", [None, b"SELECT '\xff'"])
def test_an_unreadable_query_file_is_a_source_error(tmp_path: Path, content: bytes | None) -> None:
    path = tmp_path / "query.sql"
    if content is None:
        path.mkdir()
    else:
        path.write_bytes(content)
    with pytest.raises(SourceError, match="query file cannot be read"):
        read(path)


# --- The order of the rows ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "query",
    [
        "SELECT * FROM t ORDER BY x",
        "select * from t\norder\n  by x",
        "SELECT * FROM t ORDER /* the */ BY x",
        "SELECT * FROM t ORDER -- the\n BY x",
        "SELECT ')' FROM (SELECT 1) AS t ORDER BY x",
        "SELECT '(', \"(\", `(` FROM t /* ( */ -- (\n ORDER BY x",
        "SELECT 'it''s (', E'it\\'s (', $$ ( $$, $a$ $$ ( $a$ FROM t ORDER BY x",
        "SELECT ARRAY['a]b'], y[1] FROM t ORDER BY x",
    ],
)
def test_a_stated_order_is_found(query: str) -> None:
    assert _sql._states_order(query)


@pytest.mark.parametrize(
    "query",
    [
        "SELECT * FROM t",
        "SELECT * FROM (SELECT * FROM t ORDER BY x) AS s",
        "SELECT row_number() OVER (PARTITION BY (y) ORDER BY x) FROM t",
        "SELECT * FROM t -- ORDER BY x",
        "SELECT * FROM t /* \n ORDER BY x */",
        "SELECT 'it''s ORDER BY x' FROM t",
        "SELECT E'it\\'s ORDER BY x' FROM t",
        "SELECT $$ ORDER BY x $$, $a$ $$ ORDER BY x $a$ FROM t",
        'SELECT "ORDER BY x", `ORDER BY x`, [ORDER BY x] FROM t',
        "SELECT * FROM border by_x",
        "SELECT reorder, bylaw FROM t",
    ],
)
def test_an_order_of_something_else_does_not_count(query: str) -> None:
    assert not _sql._states_order(query)


def test_a_query_without_an_order_is_refused_when_the_order_counts(tmp_path: Path) -> None:
    with pytest.raises(OptionError, match="does not state one"):
        run(tmp_path, "SELECT id FROM orders", row_order=True)
    table = run(tmp_path, "SELECT id FROM orders ORDER BY id DESC", row_order=True)
    assert table.to_pydict() == {"id": [2, 1]}


# --- Types --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "arrow", "kept"),
    [
        (True, pa.bool_(), True),
        (-(2**63), pa.int64(), -(2**63)),
        (float("inf"), pa.float64(), float("inf")),
        ("é", pa.string(), "é"),
        (b"\x00", pa.binary(), b"\x00"),
        (bytearray(b"\x00"), pa.binary(), b"\x00"),
        (memoryview(b"\x00"), pa.binary(), b"\x00"),
        (Decimal("1.50"), pa.decimal128(38, 2), Decimal("1.50")),
        (Decimal("-1E+3"), pa.decimal128(38, 0), Decimal(-1000)),
        (Decimal("1E-40"), pa.decimal256(76, 40), Decimal("1E-40")),
        (Decimal(10**60), pa.decimal256(76, 0), Decimal(10**60)),
        (NAIVE.date(), pa.date32(), NAIVE.date()),
        (NAIVE, pa.timestamp("us"), NAIVE),
        (NAIVE.replace(tzinfo=dt.UTC), pa.timestamp("us", "UTC"), NAIVE.replace(tzinfo=dt.UTC)),
        (NAIVE.replace(tzinfo=EAST), pa.timestamp("us", "UTC"), NAIVE.replace(tzinfo=EAST)),
        (NAIVE.time(), pa.time64("us"), NAIVE.time()),
        (dt.timedelta(-1, 5, 7), pa.duration("us"), dt.timedelta(-1, 5, 7)),
        (uuid.UUID(int=10), pa.string(), "00000000-0000-0000-0000-00000000000a"),
    ],
)
def test_a_value_is_kept_exactly(value: object, arrow: pa.DataType, kept: object) -> None:
    result = column(None, value)
    assert result.type == arrow
    assert result.to_pylist() == [None, kept]


def test_a_nan_is_not_a_missing_value() -> None:
    assert column(float("nan"), None).null_count == 1


def test_decimals_of_different_scales_share_a_type() -> None:
    values = [Decimal("1.5"), None, Decimal("0.0001"), Decimal(10**30)]
    assert column(*values).type == pa.decimal128(38, 4)
    assert column(*values).to_pylist() == values
    wide = [*values, Decimal(10**40)]
    assert column(*wide).type == pa.decimal256(76, 4)
    assert column(*wide).to_pylist() == wide


@pytest.mark.parametrize(
    ("values", "words"),
    [
        ([1, 1.5], "float, int"),
        ([True, 1], "bool, int"),
        ([1, None, "1"], "int, str"),
        ([NAIVE, NAIVE.date()], "date, datetime"),
        ([NAIVE, NAIVE.replace(tzinfo=dt.UTC)], "datetime, datetime with a time zone"),
        ([{HIDDEN: 1}], "dict"),
        ([[HIDDEN]], "list"),
        ([NAIVE.time().replace(tzinfo=dt.UTC)], "time with a time zone"),
        ([2**63], "int that is beyond the range of the Arrow type int64"),
        ([dt.timedelta.max], "timedelta that is beyond the range"),
        ([dt.datetime.min.replace(tzinfo=EAST)], "datetime with a time zone that is beyond"),
        ([Decimal("NaN")], "NaN or infinite"),
        ([Decimal("-Infinity")], "NaN or infinite"),
        ([Decimal(10**50), Decimal("1E-50")], "76 digits"),
    ],
)
def test_a_value_that_arrow_cannot_hold_is_refused(values: list[Any], words: str) -> None:
    in_batches = [[(value,)] for value in values]
    in_one_batch = [[(value,) for value in values]]
    for batches in (in_batches, in_one_batch):
        with pytest.raises(UnsupportedDataError, match='Column "x"') as caught:
            _sql._to_table(["x"], batches)
        assert words in str(caught.value)
        assert "Cast the column" in str(caught.value)
        assert_hidden(caught.value)


def test_a_mixed_column_of_a_database_is_refused(tmp_path: Path) -> None:
    with pytest.raises(UnsupportedDataError, match="int, str"):
        run(tmp_path, "SELECT 1 AS x UNION ALL SELECT 'hidden'")


# --- The URL ------------------------------------------------------------------------------------


def test_another_variable_can_hold_the_url(database: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ICECROWN_DB_URL", "sqlite://")
    monkeypatch.setenv("WAREHOUSE_URL", f"sqlite:///{database}")
    assert read("sql:orders", url_env="WAREHOUSE_URL").num_rows == 2
    with pytest.raises(SourceError, match="no table"):
        read("sql:orders")


@pytest.mark.parametrize("url", [None, ""])
def test_a_variable_that_is_not_set_is_named(
    monkeypatch: pytest.MonkeyPatch, url: str | None
) -> None:
    monkeypatch.delenv("ICECROWN_DB_URL")
    if url is not None:
        monkeypatch.setenv("ICECROWN_DB_URL", url)
    with pytest.raises(ConfigError, match="ICECROWN_DB_URL is not set"):
        read("sql:orders")


def test_a_missing_extra_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delitem(sys.modules, "icecrown._sources._sql")
    monkeypatch.setitem(sys.modules, "sqlalchemy", None)
    with pytest.raises(ConfigError, match=r'pip install "icecrown\[sql\]"'):
        read("sql:orders")


@pytest.mark.parametrize(
    ("url", "error", "reported"),
    [
        (HIDDEN, ConfigError, "ArgumentError"),
        (f"{HIDDEN}://host/db", ConfigError, "NoSuchModuleError"),
        (f"sqlite:///x.db?timeout={HIDDEN}", ConfigError, "ValueError"),
        (f"sqlite://ann@host:{HIDDEN}/x.db", ConfigError, "Error"),
        (f"sqlite:////missing/{HIDDEN}/x.db", SourceError, "OperationalError"),
    ],
)
def test_a_url_that_does_not_work_is_not_shown(
    monkeypatch: pytest.MonkeyPatch, url: str, error: type[IcecrownError], reported: str
) -> None:
    monkeypatch.setenv("ICECROWN_DB_URL", url)
    with pytest.raises(error, match=reported) as caught:
        read("sql:orders")
    assert "ICECROWN_DB_URL" in str(caught.value)
    assert_hidden(caught.value)


def test_a_driver_that_is_not_installed_is_not_shown_with_its_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "psycopg2", None)
    monkeypatch.setenv("ICECROWN_DB_URL", f"postgresql+psycopg2://ann:{HIDDEN}@host/db")
    with pytest.raises(ConfigError, match="ModuleNotFoundError") as caught:
        read("sql:orders")
    assert_hidden(caught.value)


def test_an_error_of_the_driver_shows_its_class_and_code_only(tmp_path: Path) -> None:
    with pytest.raises(SourceError, match=r"\(OperationalError, SQLITE_ERROR\)") as caught:
        run(tmp_path, f"SELECT {HIDDEN}")
    assert str(tmp_path / "query.sql") in str(caught.value)
    assert_hidden(caught.value)


def test_an_error_between_the_rows_is_not_shown(tmp_path: Path) -> None:
    # The driver quotes the text that it cannot decode.
    query = "SELECT 'a' AS x UNION ALL SELECT CAST(x'ff' || 'hidden' AS TEXT)"
    with pytest.raises(SourceError, match="OperationalError") as caught:
        run(tmp_path, query)
    assert_hidden(caught.value)


# --- The gate -----------------------------------------------------------------------------------


def test_the_baseline_does_not_hold_the_url(database: Path, tmp_path: Path) -> None:
    store = tmp_path / "store"
    freeze("sql:orders", "orders", directory=store)
    assert verify("sql:orders", "orders", directory=store)
    written = [path.read_text() for path in store.rglob("*") if path.is_file()]
    assert written
    for text in written:
        assert database.name not in text
        assert "sqlite" not in text
        assert "ICECROWN_DB_URL" not in text


def test_a_database_and_an_arrow_table_have_the_same_fingerprints(tmp_path: Path) -> None:
    schema = pa.schema({"gone": pa.string()})
    table = pa.table(
        {
            "gone": pa.array([None, None], pa.string()),
            "receipt": pa.array([None, b"\x00\xff"], pa.large_binary()),
            "note": pa.array(["", "a"]).dictionary_encode(),
            "amount": pa.array([None, 19.5]),
            "id": pa.array([2, 1], pa.int8()),
        }
    )
    store = tmp_path / "store"
    freeze("sql:orders", "orders", schema=schema, directory=store)
    result = verify(table, "orders", directory=store)
    assert result, str(result)


def test_every_type_has_the_fingerprints_of_its_arrow_type(tmp_path: Path) -> None:
    aware = NAIVE.replace(tzinfo=EAST)
    span = dt.timedelta(1, 2, 3)
    values = {
        "decimal": (Decimal("1.5"), pa.array([Decimal("1.500"), None], pa.decimal256(50, 3))),
        "date": (NAIVE.date(), pa.array([NAIVE.date(), None], pa.date64())),
        "time": (NAIVE.time(), pa.array([NAIVE.time(), None], pa.time64("ns"))),
        "naive": (NAIVE, pa.array([NAIVE, None], pa.timestamp("ns"))),
        "aware": (aware, pa.array([aware, None], pa.timestamp("us", "+02:00"))),
        "span": (span, pa.array([span, None], pa.duration("ns"))),
        "flag": (True, pa.array([True, None])),
    }
    row = tuple(value for value, _ in values.values())
    result_set = _sql._to_table(list(values), [[row], [(None,) * len(row)]])
    freeze(result_set, "types", directory=tmp_path)
    result = verify(
        pa.table({name: array for name, (_, array) in values.items()}), "types", directory=tmp_path
    )
    assert result, str(result)
