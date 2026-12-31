"""Reading what a caller hands over: an Arrow table as it is, a DataFrame exactly or not at all.

And reading what a caller refers to: the reference, the registry and the adapters for files.
"""

from __future__ import annotations

import base64
import datetime as dt
import os
import struct
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from hypothesis import given
from hypothesis import strategies as st

from icecrown import (
    ConfigError,
    IcecrownError,
    OptionError,
    SourceError,
    UnsupportedDataError,
    _sources,
    freeze,
    verify,
)
from icecrown._sources import ADAPTERS, Request, parse_reference
from icecrown._types import LogicalType

NAIVE = dt.datetime(2026, 3, 1, 8, 30)  # noqa: DTZ001  # a datetime without a zone is the case
AWARE = NAIVE.replace(tzinfo=dt.UTC)
HIDDEN = "hidden"


class NoOffset(dt.tzinfo):
    """A time zone that does not know its offset."""

    def utcoffset(self, _: dt.datetime | None) -> None:
        return None

    def dst(self, _: dt.datetime | None) -> None:
        return None

    def tzname(self, _: dt.datetime | None) -> str:
        return "UTC"


class LocalZone(dt.tzinfo):
    """A time zone that needs a date to know its offset, like the `tzlocal` of dateutil."""

    def utcoffset(self, moment: Any) -> dt.timedelta:
        return dt.timedelta(hours=1 if moment.month < 4 else 2)

    def dst(self, _: dt.datetime | None) -> None:
        return None

    def tzname(self, _: dt.datetime | None) -> None:
        return None


class PlaceType(pd.api.extensions.ExtensionDtype):  # type: ignore[misc]  # pandas is untyped
    """A pandas type that has its parameter in its name."""

    name = f"geo({HIDDEN})"
    type = object


class Places(pd.api.extensions.ExtensionArray):  # type: ignore[misc]  # pandas is untyped
    """A column without rows, of a type that Arrow lacks."""

    dtype = PlaceType()

    def __len__(self) -> int:
        return 0

    def __arrow_array__(self, type: Any = None) -> None:  # noqa: A002  # the name pyarrow gives it
        raise TypeError

    def copy(self) -> Places:
        return self


def read_table(table: object, *, index: bool | None) -> pa.Table:
    request = Request(schema=None, row_order=False, url_env=None)
    return _sources.read_table(table, index=index, request=request)


def read(values: Any, dtype: Any = object) -> pa.ChunkedArray:
    """Return what a DataFrame of one column becomes."""
    table = read_table(pd.DataFrame({"x": pd.Series(values, dtype=dtype)}), index=None)
    assert table.column_names == ["x"]
    return table.column("x")


def refusal(frame: pd.DataFrame, *, index: bool | None = None) -> str:
    with pytest.raises(UnsupportedDataError) as caught:
        read_table(frame, index=index)
    assert HIDDEN not in str(caught.value)
    assert caught.value.__cause__ is None
    return str(caught.value)


# --- Detection ----------------------------------------------------------------------------------


@pytest.mark.parametrize("index", [None, True, False])
def test_an_arrow_table_comes_back_as_it_is(index: bool | None) -> None:
    table = pa.table({"x": [1]})
    assert read_table(table, index=index) is table


@pytest.mark.parametrize(
    ("given", "kind"),
    [([1], "builtins.list"), (pd.Series([1]), "Series"), (None, "builtins.NoneType")],
)
def test_anything_else_is_refused_by_its_type(given: Any, kind: str) -> None:
    with pytest.raises(UnsupportedDataError) as caught:
        read_table(given, index=None)
    message = str(caught.value)
    assert kind in message
    assert "pyarrow.Table" in message
    assert "pandas.DataFrame" in message


def test_anything_else_is_refused_when_pandas_is_not_loaded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delitem(sys.modules, "pandas")
    with pytest.raises(UnsupportedDataError):
        read_table([1], index=None)


# --- Values -------------------------------------------------------------------------------------


def test_a_frame_a_file_and_an_arrow_table_have_the_same_fingerprints(tmp_path: Path) -> None:
    table = pa.table(
        {
            "whole": pa.array([1, 2, 3], pa.int64()),
            "real": pa.array([1.5, None, -0.0], pa.float64()),
            "flag": pa.array([True, False, None], pa.bool_()),
            "text": pa.array(["a", None, "c"], pa.string()),
            "bytes": pa.array([b"a", None, b"c"], pa.binary()),
            "day": pa.array([dt.date(2026, 3, 1), None, dt.date(1960, 1, 1)], pa.date32()),
            "clock": pa.array([dt.time(1, 2, 3), None, dt.time(4)], pa.time64("us")),
            "naive": pa.array([NAIVE, None, NAIVE], pa.timestamp("us")),
            "aware": pa.array([AWARE, None, AWARE], pa.timestamp("us", "UTC")),
            "span": pa.array([dt.timedelta(1), None, dt.timedelta(0, 5)], pa.duration("us")),
            "price": pa.array([Decimal("1.50"), None, Decimal("2.25")], pa.decimal128(5, 2)),
            "kind": pa.array(["a", None, "a"]).dictionary_encode(),
        }
    )
    frame = table.to_pandas()
    assert frame["kind"].dtype == "category"
    by_arrow = freeze(table, "arrow", directory=tmp_path / "store")
    by_pandas = freeze(frame, "pandas", directory=tmp_path / "store")
    assert by_pandas.schema_fingerprint == by_arrow.schema_fingerprint
    assert by_pandas.content_fingerprint == by_arrow.content_fingerprint
    pq.write_table(table, tmp_path / "data.parquet")
    by_file = freeze(tmp_path / "data.parquet", "file", directory=tmp_path / "store")
    assert by_file.schema_fingerprint == by_arrow.schema_fingerprint
    assert by_file.content_fingerprint == by_arrow.content_fingerprint


def test_a_nan_in_a_float_column_stays_one() -> None:
    column = read([1.0, float("nan")], "float64")
    assert column.null_count == 0
    assert np.isnan(column[1].as_py())


def test_every_missing_object_is_a_null() -> None:
    assert read(["a", None, float("nan"), pd.NaT, pd.NA]).to_pylist() == ["a", *[None] * 4]
    assert read([None, None]).type == pa.null()


@pytest.mark.parametrize(
    ("values", "dtype", "arrow"),
    [
        ([1, None], "Int64", pa.int64()),
        ([True, None], "boolean", pa.bool_()),
        ([1, None], pd.ArrowDtype(pa.int32()), pa.int32()),
        ([NAIVE, None], "datetime64[ns]", pa.timestamp("ns")),
        ([AWARE, None], "datetime64[ns, Europe/Paris]", pa.timestamp("ns", "Europe/Paris")),
    ],
)
def test_a_missing_value_of_a_typed_column_is_a_null(
    values: list[Any], dtype: Any, arrow: pa.DataType
) -> None:
    column = read(values, dtype)
    assert column.type == arrow
    assert column.null_count == 1


def test_an_aware_datetime_keeps_its_instant() -> None:
    paris = AWARE.astimezone(ZoneInfo("Europe/Paris"))
    assert read([paris, AWARE]).cast(pa.timestamp("us", "UTC")).to_pylist() == [AWARE, AWARE]


DAYS = [dt.timedelta(1), None, dt.timedelta(60), dt.timedelta(seconds=-90)]


def days(unit: str) -> list[Any]:
    return [day if day is None else pd.Timedelta(day).as_unit(unit) for day in DAYS]


@pytest.mark.parametrize("unit", ["s", "ms", "us", "ns"])
def test_timedelta_objects_of_any_unit_are_kept(unit: str) -> None:
    objects = pd.Series(days(unit), dtype=object)
    arrow = pa.array(DAYS, pa.duration("us"))
    assert read(objects).combine_chunks().equals(arrow)
    present = pd.Index([day for day in days(unit) if day is not None], dtype=object)
    values = pd.Categorical.from_codes([0, -1, 1, 2], categories=present)
    assert read(values, values.dtype).to_pylist() == DAYS
    frame = pd.DataFrame({"x": range(4)}).set_axis(pd.Index(objects, dtype=object, name="key"))
    assert read_table(frame, index=True).column("key").to_pylist() == DAYS


@pytest.mark.parametrize("unit", ["s", "ms", "us", "ns"])
def test_another_timedelta_object_is_drift(tmp_path: Path, unit: str) -> None:
    def frame(count: int) -> pd.DataFrame:
        return pd.DataFrame(
            {"x": pd.Series([pd.Timedelta(count, "D").as_unit(unit)], dtype=object)}
        )

    table = pa.table({"x": pa.array([dt.timedelta(1)], pa.duration("us"))})
    freeze(table, "spans", directory=tmp_path / "store")
    assert verify(frame(1), "spans", directory=tmp_path / "store")
    assert not verify(frame(60), "spans", directory=tmp_path / "store")


def test_a_long_timedelta_object_keeps_its_microseconds() -> None:
    # More microseconds than a float can count.
    spans = [pd.Timedelta((2**53 + extra) * 1000, "ns") for extra in range(3)]
    assert read(spans).cast(pa.int64()).to_pylist() == [2**53, 2**53 + 1, 2**53 + 2]


@pytest.mark.parametrize("unit", ["s", "ms", "us", "ns"])
@pytest.mark.parametrize("zone", [None, "Europe/Paris"])
def test_timestamp_objects_of_any_unit_are_kept(unit: str, zone: str | None) -> None:
    value = pd.Timestamp("2026-03-01 08:30:01", tz=zone).as_unit(unit)
    assert read([value, None]).to_pylist() == [value.to_pydatetime(), None]


def test_numpy_objects_are_kept() -> None:
    moment, span = np.datetime64("2026-03-01T08:30", "s"), np.timedelta64(86_400, "s")
    assert read([moment, np.datetime64("NaT", "s")]).to_pylist() == [NAIVE, None]
    assert read([span, np.timedelta64("NaT", "s")]).to_pylist() == [dt.timedelta(1), None]


@pytest.mark.parametrize("kind", [np.float16, np.float32])
def test_a_narrow_numpy_nan_among_objects_stays_one(kind: Any) -> None:
    column = read([kind("nan"), None, float("nan"), kind(1.5)])
    assert column.null_count == 2
    assert np.isnan(column[0].as_py())


@pytest.mark.parametrize("seconds", [3600, 5400, 3607])
def test_an_offset_of_whole_seconds_is_exact_or_refused(seconds: int) -> None:
    value = NAIVE.replace(tzinfo=dt.timezone(dt.timedelta(seconds=seconds)))
    assert read([AWARE, value]).cast(pa.timestamp("us", "UTC")).to_pylist() == [AWARE, value]
    if seconds % 60:
        # pyarrow names the zone of the column by the first value, in hours and minutes.
        assert "supported type" in refusal(pd.DataFrame({"x": pd.Series([value], dtype=object)}))


def test_data_that_pandas_has_no_type_for_needs_a_schema(tmp_path: Path) -> None:
    schema = pa.schema({"id": pa.int64(), "note": pa.string()})
    table = pa.table({"id": [1, None], "note": [None, None]}, schema=schema)
    frame = pd.DataFrame({"id": [1, None], "note": pd.Series([None, None], dtype=object)})
    typed = frame.astype({"id": "Int64", "note": "string"})
    freeze(table, "plain", directory=tmp_path / "store")
    freeze(table, "declared", schema=schema, directory=tmp_path / "store")
    result = verify(frame, "plain", directory=tmp_path / "store")
    assert result.retyped_columns == ("id", "note")
    assert verify(frame, "declared", directory=tmp_path / "store")
    assert verify(typed, "plain", directory=tmp_path / "store")


@pytest.mark.parametrize(
    ("arrow", "values", "arrives_as"),
    [
        (pa.int64(), [1, None], "float"),
        *(
            (arrow, values, "null")
            for arrow in (pa.date32(), pa.time64("us"), pa.decimal128(5, 2), pa.binary())
            for values in ([], [None, None])
        ),
    ],
    ids=str,
)
def test_without_a_schema_numpy_loses_the_type(
    tmp_path: Path, arrow: pa.DataType, values: list[Any], arrives_as: str
) -> None:
    table = pa.table({"x": pa.array(values, arrow)})
    freeze(table, "plain", directory=tmp_path / "store")
    result = verify(table.to_pandas(), "plain", directory=tmp_path / "store")
    assert not result
    assert result.retyped_columns == ("x",)
    assert result.actual.columns[0].type == arrives_as


@pytest.mark.parametrize("values", [[1, None], [], [None, None]], ids=str)
def test_without_a_schema_nullable_integers_keep_their_type(
    tmp_path: Path, values: list[Any]
) -> None:
    freeze(pa.table({"x": pa.array(values, pa.int64())}), "plain", directory=tmp_path / "store")
    frame = pd.DataFrame({"x": pd.Series(values, dtype="Int64")})
    assert verify(frame, "plain", directory=tmp_path / "store")


def test_pandas_objects_without_nanoseconds_are_kept() -> None:
    assert read([pd.Timestamp(NAIVE)]).to_pylist() == [NAIVE]
    assert read([pd.Timedelta(5, "us")]).to_pylist() == [dt.timedelta(microseconds=5)]
    assert read([dt.time(1)]).to_pylist() == [dt.time(1)]


@pytest.mark.parametrize(
    "categories",
    [
        pd.Index(["b", "a"], dtype=object),
        pd.Index([1.5, 2.5]),
        pd.DatetimeIndex(["2026-03-01", "2026-03-02"], tz="Europe/Paris"),
        pd.Index(["b", "a"], dtype=pd.ArrowDtype(pa.string())),
        pd.Index(pd.arrays.ArrowExtensionArray(pa.chunked_array([["b"], ["a"]]))),
    ],
)
def test_a_categorical_keeps_its_categories(categories: pd.Index) -> None:
    values = pd.Categorical.from_codes([1, -1, 0], categories=categories)
    column = read(values, values.dtype)
    assert pa.types.is_dictionary(column.type)
    assert column.to_pylist() == [categories[1], None, categories[0]]
    zone = getattr(categories, "tz", None)
    assert getattr(column.type.value_type, "tz", None) == (str(zone) if zone else None)


@pytest.mark.parametrize("chunks", [[], [[], []]])
def test_a_categorical_without_categories_keeps_their_type(chunks: list[list[str]]) -> None:
    words = pd.arrays.ArrowExtensionArray(pa.chunked_array(chunks, pa.string()))
    values = pd.Categorical.from_codes([], categories=pd.Index(words))
    assert read(values, values.dtype).type.value_type == pa.string()


# --- The same data from every source ------------------------------------------------------------

# pandas 2 counts nanoseconds in 64 bits, which reach 292 years to either side of 1970.
FIRST, LAST = dt.datetime(1700, 1, 1), dt.datetime(2200, 1, 1)  # noqa: DTZ001  # naive is the case
LONGEST = dt.timedelta(days=100_000)
# Integers that a float does not hold, or that a type of 64 bits only just holds.
LARGE = [-(2**63), -(2**53) - 1, 2**53 + 1, 2**63 - 1]
# Of each logical type: the Arrow type, the nullable type of pandas if it has its own, and values.
# Not of `null`: a column declared as null has no values that a source could store differently.
KINDS: dict[LogicalType, tuple[pa.DataType, str | None, st.SearchStrategy[Any]]] = {
    LogicalType.INTEGER: (
        pa.int64(),
        "Int64",
        st.integers(-(2**63), 2**63 - 1) | st.sampled_from(LARGE),
    ),
    LogicalType.FLOAT: (pa.float64(), "Float64", st.floats()),
    LogicalType.BOOLEAN: (pa.bool_(), "boolean", st.booleans()),
    LogicalType.STRING: (pa.string(), "string", st.text(max_size=3)),
    LogicalType.BINARY: (pa.binary(), None, st.binary(max_size=3)),
    LogicalType.DATE: (pa.date32(), None, st.dates()),
    LogicalType.TIME: (pa.time64("us"), None, st.times()),
    LogicalType.TIMESTAMP: (pa.timestamp("us"), None, st.datetimes(FIRST, LAST)),
    LogicalType.TIMESTAMP_AWARE: (
        pa.timestamp("us", "UTC"),
        None,
        st.datetimes(FIRST, LAST, timezones=st.just(dt.UTC)),
    ),
    LogicalType.DURATION: (pa.duration("us"), None, st.timedeltas(-LONGEST, LONGEST)),
    LogicalType.DECIMAL: (pa.decimal128(12, 2), None, st.decimals(-(10**9), 10**9, places=2)),
}


@st.composite
def columns(draw: st.DrawFn) -> dict[LogicalType, list[Any]]:
    """Draw a column of each type: whole, with missing values, or with nothing else."""
    rows = draw(st.integers(0, 5))
    drawn = {}
    for logical, (_, _, value) in KINDS.items():
        # NumPy has no missing integer, so pandas makes the column one of floats, which hold every
        # integer only up to 2^53. Beyond it pandas has changed the values before we see them.
        exact = st.integers(-(2**53), 2**53) if logical is LogicalType.INTEGER else value
        cell = draw(st.sampled_from([value, st.none() | exact, st.none()]))
        drawn[logical] = draw(st.lists(cell, min_size=rows, max_size=rows))
    return drawn


@given(drawn=columns())
def test_with_a_schema_every_source_has_the_same_fingerprints(
    tmp_path_factory: pytest.TempPathFactory, drawn: dict[LogicalType, list[Any]]
) -> None:
    arrow, numpy, nullable = {}, {}, {}
    for logical, values in drawn.items():
        arrow_type, dtype, _ = KINDS[logical]
        arrow[logical.value] = pa.array(values, arrow_type)
        # pandas picks the type: NumPy's, or its own for aware timestamps and, from pandas 3 on, for
        # strings (`str`, backed by Arrow where pyarrow is installed), or else object.
        numpy[logical.value] = pd.Series(values)
        nullable[logical.value] = pd.Series(values, dtype=dtype or pd.ArrowDtype(arrow_type))
    table = pa.table(arrow)
    store = tmp_path_factory.mktemp("store")
    freeze(table, "orders", schema=table.schema, directory=store)
    for series in (numpy, nullable):
        result = verify(pd.DataFrame(series), "orders", directory=store)
        assert result.matches, str(result)
        assert result.changed_columns == ()


# --- Refused values -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("values", "words"),
    [
        ([1, HIDDEN], ["int, str", "one type"]),
        ([1, 2.5], ["float, int"]),
        ([True, 1], ["bool, int"]),
        ([HIDDEN, b"x"], ["bytes, str"]),
        ([dt.date(2026, 3, 1), NAIVE], ["date, datetime"]),
        ([NAIVE, pd.Timestamp(NAIVE)], ["Timestamp, datetime"]),
        ([NAIVE, None, AWARE], ["with a time zone and without one"]),
        ([dt.time(1), dt.time(1, tzinfo=dt.UTC)], ["times with a time zone"]),
        ([pd.Timestamp("2026-03-01 00:00:00.000000001")], ["nanoseconds", "pandas.to_datetime"]),
        ([pd.Timedelta(1, "ns")], ["nanoseconds", "pandas.to_timedelta"]),
        ([2**53 + 1, np.float32("nan")], ["float32, int"]),
        ([np.int64(2**53 + 1), np.float32("nan")], ["float32, int64"]),
        ([np.datetime64("NaT", "s"), np.float32(1.5)], ["datetime64, float32"]),
        ([pd.Timedelta(1, "D"), complex("nan")], ["Timedelta, complex"]),
        # Within the range of timedelta, and too long for the 64 bits of Arrow.
        ([pd.Timedelta(np.timedelta64(110_000_000 * 86_400, "s"))], ["object", "supported type"]),
        (
            [AWARE.replace(tzinfo=dt.timezone(dt.timedelta(microseconds=7)))],
            ["UTC offset", "to UTC"],
        ),
        ([AWARE.replace(tzinfo=NoOffset())], ["UTC offset", "to UTC"]),
        ([AWARE.replace(tzinfo=LocalZone())], ["object", "supported type"]),
        ([Decimal("sNaN")], ["object", "supported type"]),
        ([Decimal("Infinity")], ["object", "supported type"]),
        (["\ud800"], ["object", "supported type"]),
        ([2**70], ["object", "supported type"]),
        ([object()], ["object", "supported type"]),
        ([1j], ["object", "supported type"]),
    ],
)
def test_objects_that_arrow_would_change_are_refused(values: list[Any], words: list[str]) -> None:
    message = refusal(pd.DataFrame({"x": pd.Series(values, dtype=object)}))
    assert message.startswith('Column "x" ')
    assert all(word in message for word in words)


@pytest.mark.parametrize(
    ("categories", "words"),
    [
        ([1, HIDDEN], ["int, str"]),
        ([dt.time(1, tzinfo=dt.UTC)], ["times with a time zone"]),
        ([2**70], ["object", "supported type"]),
    ],
)
def test_the_objects_of_a_categorical_are_checked_too(
    categories: list[Any], words: list[str]
) -> None:
    index = pd.Index(categories, dtype=object)
    values = pd.Categorical.from_codes(range(len(index)), categories=index)
    message = refusal(pd.DataFrame({"x": values}))
    assert all(word in message for word in words)


def test_pandas_objects_outside_the_range_of_datetime_are_refused() -> None:
    far = pd.Timestamp(np.datetime64("20000-01-01", "s"))
    long = pd.Timedelta(np.timedelta64(10**9 * 86_400, "s"))
    assert "years 1 to 9999" in refusal(pd.DataFrame({"x": pd.Series([far], dtype=object)}))
    assert "billion days" in refusal(pd.DataFrame({"x": pd.Series([long], dtype=object)}))


def test_a_type_that_arrow_lacks_is_refused() -> None:
    assert "complex128" in refusal(pd.DataFrame({"x": [1j]}))


@pytest.mark.parametrize(
    ("values", "kind"),
    [
        (pd.arrays.SparseArray(["a", HIDDEN], fill_value=HIDDEN, dtype=object), "Sparse"),
        (Places(), "geo"),
    ],
    ids=["sparse", "custom"],
)
def test_the_parameters_of_a_pandas_type_are_not_shown(values: Any, kind: str) -> None:
    assert f"the pandas type {kind} and" in refusal(pd.DataFrame({"x": values}))


# --- Column names -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("columns", "named"),
    [
        ([1], "1 is a int"),
        ([("a", "b")], "('a', 'b') is a tuple"),
        (pd.MultiIndex.from_tuples([("a", "b")]), "('a', 'b') is a tuple"),
        ([None], "is a "),
    ],
)
def test_a_column_name_that_is_not_a_string_is_refused(columns: Any, named: str) -> None:
    message = refusal(pd.DataFrame([[1]], columns=columns))
    assert named in message
    assert "Rename" in message


def test_a_column_name_that_is_not_utf_8_is_refused() -> None:
    message = refusal(pd.DataFrame([[1]], columns=pd.Index(["\ud800"], dtype=object)))
    assert r"'\ud800'" in message
    message.encode()


def test_no_message_holds_a_name_that_is_not_utf_8() -> None:
    names = pd.Index(["bad\ud800"], dtype=object)
    refused = pd.DataFrame([[2**70]], columns=names, dtype=object)
    messages = [refusal(refused)]
    for level in (
        pd.Index([0], name="bad\ud800"),
        pd.Index([2**70], dtype=object, name="bad\ud800"),
    ):
        frame = pd.DataFrame({"x": [1]}).set_axis(level)
        messages.append(refusal(frame, index=True))
        assert read_table(frame, index=False).column_names == ["x"]
    for message in messages:
        message.encode()
        assert r"'bad\ud800' cannot be written as UTF-8" in message


def test_duplicate_names_keep_their_own_values(tmp_path: Path) -> None:
    frame = pd.DataFrame([[1, "a"]], columns=["x", "x"])
    table = read_table(frame, index=None)
    assert [column.to_pylist() for column in table.columns] == [[1], ["a"]]
    with pytest.raises(UnsupportedDataError, match="More than one column"):
        freeze(frame, "orders", directory=tmp_path / "store")


# --- The index ----------------------------------------------------------------------------------

FRAME = pd.DataFrame({"x": [1.5, 2.5]})


@pytest.mark.parametrize("labels", [pd.RangeIndex(2), pd.Index([0, 1])])
@pytest.mark.parametrize("index", [None, False])
def test_a_default_index_is_dropped(labels: pd.Index, index: bool | None) -> None:
    assert read_table(FRAME.set_axis(labels), index=index).column_names == ["x"]


@pytest.mark.parametrize(
    "labels",
    [
        pd.Index([1, 2]),
        pd.Index(["a", "b"]),
        pd.RangeIndex(2, name="key"),
        pd.MultiIndex.from_tuples([(0, 0), (1, 1)]),
        pd.Index([False, True]),
        pd.Index([0.0, 1.0]),
        pd.CategoricalIndex([0, 1]),
        pd.Index([0, 1], dtype=object),
    ],
)
def test_any_other_index_needs_the_option(labels: pd.Index) -> None:
    frame = FRAME.set_axis(labels)
    with pytest.raises(OptionError) as caught:
        read_table(frame, index=None)
    assert "index=True" in str(caught.value)
    assert "index=False" in str(caught.value)
    assert read_table(frame, index=False).column_names == ["x"]


@pytest.mark.parametrize(
    "labels", [pd.Index([], dtype=object), pd.Index([], dtype="float64"), pd.CategoricalIndex([])]
)
def test_an_empty_index_of_another_type_needs_the_option(labels: pd.Index) -> None:
    with pytest.raises(OptionError, match="index=True"):
        read_table(FRAME.iloc[:0].set_axis(labels), index=None)


@pytest.mark.parametrize(
    "frame",
    [pd.DataFrame(), pd.DataFrame({"x": []}), FRAME[FRAME["x"] > 9], FRAME.query("x > 9")],
)
def test_a_frame_without_rows_needs_no_option(frame: pd.DataFrame) -> None:
    assert read_table(frame, index=None).num_rows == 0


def test_an_index_that_is_data_becomes_leading_columns() -> None:
    labels = pd.MultiIndex.from_tuples([("a", 1), ("b", 2)], names=["letter", "number"])
    table = read_table(FRAME.set_axis(labels), index=True)
    assert table.to_pydict() == {"letter": ["a", "b"], "number": [1, 2], "x": [1.5, 2.5]}


def test_a_default_index_is_kept_when_it_is_data() -> None:
    table = read_table(FRAME.rename_axis("key"), index=True)
    assert table.to_pydict() == {"key": [0, 1], "x": [1.5, 2.5]}
    assert "rename_axis" in refusal(FRAME, index=True)


@pytest.mark.parametrize("name", [None, 1, ("a", "b")])
def test_an_index_level_without_a_string_name_is_refused(name: Any) -> None:
    labels = pd.MultiIndex.from_tuples([(1, 1), (2, 2)], names=["key", name])
    message = refusal(FRAME.set_axis(labels), index=True)
    assert repr(name) in message
    assert "rename_axis" in message


@pytest.mark.parametrize("names", [["key", "x"], ["key", "key"]])
def test_an_index_level_with_a_name_that_is_taken_is_refused(names: list[str]) -> None:
    labels = pd.MultiIndex.from_tuples([(1, 1), (2, 2)], names=names)
    message = refusal(FRAME.set_axis(labels), index=True)
    assert f'"{names[1]}"' in message


def test_the_objects_of_an_index_are_checked_too() -> None:
    labels = pd.Index([1, 2.5], dtype=object, name="key")
    message = refusal(FRAME.set_axis(labels), index=True)
    assert '"key"' in message
    assert "float, int" in message


def test_the_values_do_not_depend_on_the_labels_of_the_rows() -> None:
    labels = pd.Index(["b", "a"], name="key")
    frame = pd.DataFrame({"x": pd.Categorical(["q", None])}).set_axis(labels)
    assert read_table(frame, index=True).to_pydict() == {"key": ["b", "a"], "x": ["q", None]}


# --- Shapes -------------------------------------------------------------------------------------


def test_a_frame_without_columns_keeps_its_number_of_rows() -> None:
    table = read_table(pd.DataFrame(index=range(3)), index=None)
    assert (table.num_rows, table.num_columns) == (3, 0)


def test_a_frame_without_rows_keeps_its_columns() -> None:
    table = read_table(FRAME.iloc[:0], index=None)
    assert (table.num_rows, table.schema) == (0, pa.schema({"x": pa.float64()}))


# --- References ---------------------------------------------------------------------------------

DATA = Path("data")
SECRET = "hunter2"  # noqa: S105  # not a password, but what no message may show


@pytest.mark.parametrize(
    ("reference", "path"),
    [
        ("orders.parquet", "orders.parquet"),
        ("exports/ORDERS.PARQUET", "exports/ORDERS.PARQUET"),
        ("parquet:orders.dat", "orders.dat"),
        ("parquet:orders", "orders"),
        ("a:b.parquet", "a:b.parquet"),
        (Path("orders.parquet"), "orders.parquet"),
        # The name of a source counts in a string only, because a path is a path.
        (Path("parquet:orders.parquet"), "parquet:orders.parquet"),
        (r"C:\exports\orders.parquet", r"C:\exports\orders.parquet"),
        ("C:/exports/orders.parquet", "C:/exports/orders.parquet"),
        (r"parquet:C:\exports\orders", r"C:\exports\orders"),
    ],
)
def test_a_reference_names_an_adapter_and_a_path(reference: Any, path: str) -> None:
    assert parse_reference(reference, DATA) == (ADAPTERS["parquet"], DATA / path)


@pytest.mark.parametrize(
    ("reference", "target"),
    [
        ("sql:orders", "orders"),
        ("sql:sales.orders", "sales.orders"),
        ("sql:sales.Orders 2026", "sales.Orders 2026"),
        ("monthly.sql", DATA / "monthly.sql"),
        ("sql:queries/monthly.SQL", DATA / "queries/monthly.SQL"),
        (Path("monthly.sql"), DATA / "monthly.sql"),
    ],
)
def test_a_sql_reference_names_a_table_or_a_query_file(reference: Any, target: Any) -> None:
    assert parse_reference(reference, DATA) == (ADAPTERS["sql"], target)


@pytest.mark.parametrize("reference", ["sql:", "sql:.orders", "sql:sales.", "sql:a..b"])
def test_a_sql_reference_without_a_table_is_refused(reference: str) -> None:
    with pytest.raises(ConfigError, match="no name of a table"):
        parse_reference(reference, DATA)


@pytest.mark.parametrize("reference", ["{}/x.parquet", "parquet:{}/x.dat"])
def test_an_absolute_path_ignores_the_folder(tmp_path: Path, reference: str) -> None:
    _, path = parse_reference(reference.format(tmp_path), DATA)
    assert isinstance(path, Path)
    assert path.parent == tmp_path


@pytest.mark.parametrize(
    "reference",
    [
        f"s3://{SECRET}@bucket/orders.parquet",
        f"parquet:s3://{SECRET}@bucket/orders.parquet",
        f"parquet://{SECRET}/orders.parquet",
        f"file:///{SECRET}/orders.parquet",
        f"postgresql+psycopg://ann:{SECRET}@host/orders",
        f"sql:postgresql://ann:{SECRET}@host/orders",
        f"sql://ann:{SECRET}@host/orders",
        # A path object keeps one slash of the two.
        Path(f"https://ann:{SECRET}@host/orders.parquet"),
    ],
)
def test_a_uri_scheme_is_refused_and_not_shown(reference: Any) -> None:
    with pytest.raises(ConfigError, match="URI scheme") as caught:
        read_table(reference, index=None)
    assert SECRET not in str(caught.value)


@pytest.mark.parametrize("reference", ["", "orders", f"orders.{SECRET}", f"excel:{SECRET}.xls"])
def test_an_unknown_suffix_is_refused_with_the_known_sources(reference: str) -> None:
    with pytest.raises(ConfigError, match="suffix") as caught:
        read_table(reference, index=None)
    message = str(caught.value)
    assert SECRET not in message
    assert all(f"{name} ({adapter.suffix})" in message for name, adapter in ADAPTERS.items())


def test_a_source_name_cannot_be_taken_for_a_windows_drive() -> None:
    assert all(len(name) > 1 for name in ADAPTERS)


def test_an_adapter_is_imported_when_it_is_first_used() -> None:
    modules = [adapter.module for adapter in ADAPTERS.values()]
    code = f"import sys, icecrown; assert not set({modules}) & set(sys.modules)"
    subprocess.run([sys.executable, "-c", code], check=True)


# --- The name of the environment variable -------------------------------------------------------


@pytest.mark.parametrize(
    "given", [f"postgresql://ann:{SECRET}@host/db", SECRET + "-x", "1A", "", "A\n", 5]
)
def test_a_url_env_that_is_no_variable_name_is_refused_and_not_shown(
    tmp_path: Path, given: Any
) -> None:
    with pytest.raises(OptionError, match="url_env") as caught:
        freeze("orders.parquet", "orders", url_env=given, directory=tmp_path / "store")
    assert SECRET not in str(caught.value)


def test_a_url_env_needs_a_reference(tmp_path: Path) -> None:
    table = pa.table({"x": [1]})
    store = tmp_path / "store"
    freeze(table, "orders", directory=store)
    with pytest.raises(OptionError, match="url_env"):
        freeze(table, "others", url_env="WAREHOUSE_URL", directory=store)
    with pytest.raises(OptionError, match="url_env"):
        verify(table, "orders", url_env="WAREHOUSE_URL", directory=store)


def test_the_adapter_is_told_the_recorded_options(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = []

    def read_source(target: Path, request: Request) -> pa.Table:
        seen.append((target, request))
        return pa.table({"x": [1]})

    monkeypatch.setattr("icecrown._sources._parquet.read", read_source)
    options: Any = {"url_env": "WAREHOUSE_URL", "directory": tmp_path / "store"}
    schema = pa.schema({"x": pa.decimal128(12, 2)})
    freeze("x.parquet", "orders", schema=schema, row_order=True, **options)
    assert verify("x.parquet", "orders", **options)
    request = Request(schema={"x": pa.decimal128(12, 2)}, row_order=True, url_env="WAREHOUSE_URL")
    assert seen == [(Path("x.parquet"), request)] * 2


# --- Parquet ------------------------------------------------------------------------------------


def test_a_parquet_file_comes_back_as_it_was_written(tmp_path: Path) -> None:
    table = pa.table({"x": pa.array([1, None], pa.int16()), "kind": ["a", "b"]})
    pq.write_table(table, tmp_path / "data.bin")
    assert read_table(f"parquet:{tmp_path / 'data.bin'}", index=None).equals(table)


def test_a_relative_reference_starts_at_the_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    pq.write_table(pa.table({"x": [1, 2]}), "orders.parquet")
    freeze("orders.parquet", "orders")
    assert verify(tmp_path / "orders.parquet", "orders")
    pq.write_table(pa.table({"x": [1, 3]}), "orders.parquet")
    assert verify("orders.parquet", "orders").changed_columns == ("x",)


def source_error(path: Path) -> str:
    with pytest.raises(SourceError) as caught:
        read_table(path, index=None)
    message = str(caught.value)
    assert str(path) in message
    return message


def test_a_missing_file_is_a_source_error(tmp_path: Path) -> None:
    assert "There is no file" in source_error(tmp_path / "orders.parquet")
    assert issubclass(SourceError, IcecrownError)


def test_a_folder_is_a_source_error(tmp_path: Path) -> None:
    (tmp_path / "orders.parquet").mkdir()
    source_error(tmp_path / "orders.parquet")


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs a user without all permissions"
)
def test_an_unreadable_file_is_a_source_error(tmp_path: Path) -> None:
    path = tmp_path / "orders.parquet"
    pq.write_table(pa.table({"x": [1]}), path)
    path.chmod(0)
    source_error(path)


def test_a_path_that_no_file_can_have_is_a_source_error(tmp_path: Path) -> None:
    source_error(tmp_path / "a\0b.parquet")


@pytest.mark.parametrize("damage", ["empty", "text", "cut off", "name", "time zone"])
def test_a_damaged_file_is_a_source_error(tmp_path: Path, damage: str) -> None:
    path = tmp_path / "orders.parquet"
    pq.write_table(pa.table({"amount": pa.array([1], pa.timestamp("us", "Europe/Paris"))}), path)
    whole = path.read_bytes()
    damaged = {
        "empty": b"",
        "text": b"amount\n1\n",
        "cut off": whole[: len(whole) // 2],
        "name": whole.replace(b"amount", b"amoun\xff"),
    }
    if damage == "time zone":
        # In the Arrow schema, which the file holds as base64.
        encoded = pq.ParquetFile(path).metadata.metadata[b"ARROW:schema"]
        broken = base64.b64decode(encoded).replace(b"Europe/Paris", b"Europe/Pari\xff")
        damaged[damage] = whole.replace(encoded, base64.b64encode(broken))
    path.write_bytes(damaged[damage])
    source_error(path)


def write_int96(path: Path, moments: list[tuple[int, int]]) -> None:
    """Write a column of INT96 timestamps, each a day since 1970 and the nanoseconds in it.

    The bytes are set here, because the writer of pyarrow depends on its version.
    """
    epoch = 2_440_588  # as a Julian day
    known = range(1, len(moments) + 1)
    table = pa.table({"x": pa.array(known, pa.timestamp("ns"))})
    pq.write_table(
        table, path, use_deprecated_int96_timestamps=True, use_dictionary=False, compression="none"
    )
    content = path.read_bytes()
    for nanoseconds, (day, rest) in zip(known, moments, strict=True):
        old = struct.pack("<qI", nanoseconds, epoch)
        assert content.count(old) == 1
        content = content.replace(old, struct.pack("<qI", rest, epoch + day))
    path.write_bytes(content)


DAY = 86_400 * 10**9


def test_an_int96_timestamp_keeps_its_nanoseconds(tmp_path: Path) -> None:
    path = tmp_path / "x.parquet"
    moments = [-(2**63), -(2**63) + 1, -(10**9) - 1, -1, 0, 1, 10**18 + 1, 2**63 - 1]
    write_int96(path, [divmod(moment, DAY) for moment in moments])
    column = read_table(path, index=None).column("x")
    assert column.type == pa.timestamp("ns")
    assert column.cast(pa.int64()).to_pylist() == moments


@pytest.mark.parametrize(
    "moment",
    [
        divmod(2**63, DAY),
        divmod(-(2**63) - 1, DAY),
        (2_932_896, 0),  # 9999-12-31
        (-719_162, 0),  # 0001-01-01
        (2**31 - 1, 0),
        # A time before 1970 as pyarrow 22 writes it. Read as it is defined, it is in 2554.
        (0, -1),
    ],
)
def test_an_int96_timestamp_beyond_nanoseconds_is_refused(
    tmp_path: Path, moment: tuple[int, int]
) -> None:
    path = tmp_path / "x.parquet"
    write_int96(path, [(0, 0), moment, (1, 1)])
    with pytest.raises(SourceError, match=r'Column "x" .* INT96 that does not fit') as caught:
        read_table(path, index=None)
    assert str(path) in str(caught.value)


def test_int96_columns_are_found_by_position(tmp_path: Path) -> None:
    path = tmp_path / "x.parquet"
    fits, wraps = dt.datetime(2026, 3, 1), dt.datetime(9999, 12, 31)  # noqa: DTZ001  # INT96 has no zone
    unit = pa.timestamp("us")
    arrays = [pa.array([1]), pa.array(["a"]), pa.array([None], unit), pa.array([fits], unit)]
    for last in (fits, wraps):
        table = pa.table([*arrays, pa.array([last], unit)], names=["a", "x", "x", "a.b", "z"])
        pq.write_table(table, path, use_deprecated_int96_timestamps=True)
        if last is fits:
            assert read_table(path, index=None).column("a.b").to_pylist() == [pd.Timestamp(fits)]
        else:
            with pytest.raises(SourceError, match='"z"'):
                read_table(path, index=None)


def test_a_nested_int96_column_is_refused_by_its_type(tmp_path: Path) -> None:
    # Its values may have wrapped, so it must not reach a fingerprint.
    path, store = tmp_path / "x.parquet", tmp_path / "store"
    late = pa.array([[dt.datetime(9999, 12, 31)]], pa.list_(pa.timestamp("us")))  # noqa: DTZ001
    pq.write_table(pa.table({"x": late}), path, use_deprecated_int96_timestamps=True)
    with pytest.raises(UnsupportedDataError, match="nested"):
        freeze(path, "orders", directory=store)
    freeze(pa.table({"x": [1]}), "orders", directory=store)
    with pytest.raises(UnsupportedDataError, match="nested"):
        verify(path, "orders", directory=store)
