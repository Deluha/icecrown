"""The SQL source against a real PostgreSQL, which shows what its driver returns.

Opt-in, and the one exception to the rule that no test reaches a network or a live database: every
test is skipped unless the environment variable ICECROWN_TEST_POSTGRES_URL is set.
"""

from __future__ import annotations

import datetime as dt
import os
import traceback
from decimal import Decimal
from typing import TYPE_CHECKING

import pyarrow as pa
import pytest
import sqlalchemy as sa

from icecrown import SourceError, UnsupportedDataError, freeze, verify
from icecrown._sources import Request, read_table

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

URL_ENV = "ICECROWN_TEST_POSTGRES_URL"
HIDDEN = "hidden"
# The names need quotes. The schema is dropped before and after the tests.
SETUP = """
DROP SCHEMA IF EXISTS "Icecrown test" CASCADE;
CREATE SCHEMA "Icecrown test";
CREATE TABLE "Icecrown test"."100% :types" (
    id bigint, price numeric(12, 2), ratio numeric, day date, local timestamp,
    instant timestamptz, key uuid, raw bytea, flag boolean, note text, gone text
);
INSERT INTO "Icecrown test"."100% :types" VALUES
    (1, 19.90, 0.125, '2026-03-01', '2026-03-01 08:30:00.000005', '2026-03-01 08:30:00+02',
     '00000000-0000-0000-0000-00000000000a', '\\x00ff', true, 'é', NULL),
    (2, NULL, 1e30, NULL, NULL, NULL, NULL, NULL, NULL, '', NULL);
"""
LOCAL = dt.datetime(2026, 3, 1, 8, 30, 0, 5)  # noqa: DTZ001  # the column has no time zone
INSTANT = dt.datetime(2026, 3, 1, 6, 30, tzinfo=dt.UTC)
EXPECTED = pa.table(
    {
        "id": pa.array([1, 2]),
        "price": pa.array([Decimal("19.90"), None], pa.decimal128(38, 2)),
        "ratio": pa.array([Decimal("0.125"), Decimal(10**30)], pa.decimal128(38, 3)),
        "day": pa.array([LOCAL.date(), None]),
        "local": pa.array([LOCAL, None], pa.timestamp("us")),
        "instant": pa.array([INSTANT, None], pa.timestamp("us", "UTC")),
        "key": pa.array(["00000000-0000-0000-0000-00000000000a", None]),
        "raw": pa.array([b"\x00\xff", None]),
        "flag": pa.array([True, None]),
        "note": pa.array(["é", ""]),
        "gone": pa.nulls(2),
    }
)

pytestmark = [
    pytest.mark.skipif(not os.environ.get(URL_ENV), reason=f"{URL_ENV} is not set"),
    pytest.mark.enable_socket,
]


@pytest.fixture(scope="module", autouse=True)
def schema() -> Iterator[None]:
    """Make the schema and its table, and drop them after the tests."""
    engine = sa.create_engine(
        os.environ[URL_ENV], isolation_level="AUTOCOMMIT", poolclass=sa.NullPool
    )
    with engine.connect() as connection:
        connection.exec_driver_sql(SETUP, execution_options={"no_parameters": True})
        yield
        connection.exec_driver_sql('DROP SCHEMA "Icecrown test" CASCADE')


def run(folder: Path, query: str) -> pa.Table:
    path = folder / "query.sql"
    path.write_text(query, encoding="utf-8")
    request = Request(schema=None, row_order=False, url_env=URL_ENV)
    return read_table(path, index=None, request=request)


def test_a_table_is_read_with_the_types_of_its_values(tmp_path: Path) -> None:
    reference = "sql:Icecrown test.100% :types"
    freeze(reference, "types", url_env=URL_ENV, directory=tmp_path)
    result = verify(EXPECTED, "types", directory=tmp_path)
    assert result, str(result)
    # By value too, because a fingerprint does not say what the driver returned.
    query = 'SELECT * FROM "Icecrown test"."100% :types" ORDER BY id'
    assert run(tmp_path, query).equals(EXPECTED)


def test_an_instant_does_not_depend_on_the_time_zone_of_the_session(tmp_path: Path) -> None:
    query = (
        "SELECT set_config('TimeZone', 'Asia/Tokyo', true), timestamptz '2026-03-01 06:30Z' AS x"
    )
    assert run(tmp_path, query).column("x").to_pylist() == [INSTANT]


def test_a_query_runs_as_it_is_written(tmp_path: Path) -> None:
    query = "SELECT '%s 100%' AS text, 7 % 4 AS rest, '5'::int AS five WHERE 'abc' LIKE 'a%'"
    assert run(tmp_path, query).to_pylist() == [{"text": "%s 100%", "rest": 3, "five": 5}]


@pytest.mark.parametrize(
    ("value", "words"),
    [
        ("""'{"a": "hidden"}'::jsonb""", "dict"),
        ("ARRAY[1, 2]", "list"),
        ("'NaN'::numeric", "NaN or infinite"),
        ("'08:30+02'::timetz", "time with a time zone"),
    ],
)
def test_a_value_that_arrow_cannot_hold_is_refused(tmp_path: Path, value: str, words: str) -> None:
    with pytest.raises(UnsupportedDataError, match='Column "x"') as caught:
        run(tmp_path, f"SELECT {value} AS x")
    assert words in str(caught.value)
    assert HIDDEN not in str(caught.value)


def test_a_change_is_rolled_back(tmp_path: Path) -> None:
    changed = run(tmp_path, 'DELETE FROM "Icecrown test"."100% :types" RETURNING id')
    assert changed.num_rows == 2
    with pytest.raises(SourceError, match="no result"):
        run(tmp_path, 'CREATE TABLE "Icecrown test".made (x int)')
    left = run(
        tmp_path,
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'Icecrown test'",
    )
    assert left.to_pydict() == {"table_name": ["100% :types"]}
    assert run(tmp_path, 'SELECT * FROM "Icecrown test"."100% :types"').num_rows == 2


def test_an_error_shows_its_class_and_code_only(tmp_path: Path) -> None:
    with pytest.raises(SourceError, match=r"\(InvalidTextRepresentation, 22P02\)") as caught:
        run(tmp_path, "SELECT 'hidden'::int")
    assert HIDDEN not in str(caught.value)
    # So a traceback does not show the text of the driver either.
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None


def test_a_connection_that_fails_does_not_show_the_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = sa.make_url(os.environ[URL_ENV]).set(database=HIDDEN)
    monkeypatch.setenv(URL_ENV, url.render_as_string(hide_password=False))
    with pytest.raises(SourceError, match="OperationalError") as caught:
        run(tmp_path, "SELECT 1")
    assert HIDDEN not in "".join(traceback.format_exception(caught.value))
