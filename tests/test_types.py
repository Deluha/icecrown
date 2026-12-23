"""The logical-type registry: Arrow types, decoding, and conversion to a declared type."""

from __future__ import annotations

import re
from decimal import Decimal
from itertools import product
from pathlib import Path
from typing import TYPE_CHECKING

import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pytest
from hypothesis import given
from hypothesis import strategies as st

import reference
from icecrown import CaptureOptions
from icecrown._errors import DeclaredSchemaError, UnsupportedDataError
from icecrown._types import (
    LogicalType,
    convert,
    logical_type,
    plain_type,
    prepare,
    storage_name,
    type_named,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

SPEC = Path(__file__).parents[1] / "docs" / "reference" / "fingerprint-spec.md"
DAY = 86_400
INF = float("inf")
NAN = float("nan")

ARROW_TYPES = {
    LogicalType.INTEGER: [
        *(pa.int8(), pa.int16(), pa.int32(), pa.int64()),
        *(pa.uint8(), pa.uint16(), pa.uint32(), pa.uint64()),
    ],
    LogicalType.FLOAT: [pa.float16(), pa.float32(), pa.float64()],
    LogicalType.BOOLEAN: [pa.bool_()],
    LogicalType.STRING: [pa.string(), pa.large_string(), pa.string_view()],
    LogicalType.BINARY: [pa.binary(), pa.large_binary(), pa.binary_view(), pa.binary(3)],
    LogicalType.DATE: [pa.date32(), pa.date64()],
    LogicalType.TIME: [pa.time32("s"), pa.time32("ms"), pa.time64("us"), pa.time64("ns")],
    LogicalType.TIMESTAMP: [pa.timestamp(unit) for unit in ("s", "ms", "us", "ns")],
    LogicalType.TIMESTAMP_AWARE: [pa.timestamp("s", "UTC"), pa.timestamp("ns", "Europe/Paris")],
    LogicalType.DURATION: [pa.duration(unit) for unit in ("s", "ms", "us", "ns")],
    LogicalType.DECIMAL: [pa.decimal128(12, 2), pa.decimal256(50, 2)],
    LogicalType.NULL: [pa.null()],
}
TYPE_PAIRS = [(logical, arrow) for logical, types in ARROW_TYPES.items() for arrow in types]


class Point(pa.ExtensionType):  # type: ignore[misc]  # pyarrow is untyped
    """An extension type that has its parameter in its name."""

    def __init__(self) -> None:
        super().__init__(pa.int64(), "geo.point[ann@example.org]")

    def __arrow_ext_serialize__(self) -> bytes:
        return b""


# Each with the kind that a message names.
UNSUPPORTED = [
    (pa.list_(pa.int64()), "list"),
    (pa.large_list(pa.int64()), "large_list"),
    (pa.list_(pa.int64(), 2), "fixed_size_list"),
    (pa.list_view(pa.int64()), "list_view"),
    (pa.struct([("ann@example.org", pa.int64())]), "struct"),
    (pa.map_(pa.string(), pa.int64()), "map"),
    (pa.dense_union([pa.field("a", pa.int64())]), "dense_union"),
    (pa.sparse_union([pa.field("a", pa.int64())]), "sparse_union"),
    (pa.month_day_nano_interval(), "month_day_nano_interval"),
    (pa.uuid(), "extension<arrow.uuid>"),
    (pa.opaque(pa.int64(), "ann@example.org", "vendor"), "extension<arrow.opaque>"),
    (Point(), "extension<geo.point>"),
    (pa.dictionary(pa.int8(), pa.list_(pa.struct([("ann@example.org", pa.int64())]))), "list"),
    (
        pa.run_end_encoded(pa.int32(), pa.opaque(pa.int64(), "kind", "vendor")),
        "extension<arrow.opaque>",
    ),
]

PATH_ZONES = [
    *("/x", "/home/ann/tz", "//x", "\\x", "C:\\x", "c:/Users/ann/tz"),
    *("\\\\server\\share\\x", "\\\\server"),
]

# The conversions of the specification between two different logical types.
CROSSINGS = {
    (LogicalType.INTEGER, LogicalType.FLOAT),
    (LogicalType.FLOAT, LogicalType.INTEGER),
    (LogicalType.INTEGER, LogicalType.DECIMAL),
    (LogicalType.DATE, LogicalType.TIMESTAMP),
    (LogicalType.TIMESTAMP, LogicalType.DATE),
}


def make(values: Sequence[object], arrow: pa.DataType) -> pa.ChunkedArray:
    """Build a column of one chunk; an integer for a temporal type is its stored count."""
    if pa.types.is_float16(arrow):  # pyarrow 18 cannot build one from Python floats
        return pa.chunked_array([pa.array(values, pa.float64()).cast(arrow)])
    if pa.types.is_temporal(arrow):
        count = pa.int32() if arrow.bit_width == 32 else pa.int64()
        return pa.chunked_array([pa.array(values, count).cast(arrow)])
    return pa.chunked_array([pa.array(values, arrow)])


def sample(logical: LogicalType, arrow: pa.DataType) -> pa.ChunkedArray:
    """Build a column with a value and a null that every type of its logical type can hold."""
    special: dict[LogicalType, object] = {
        LogicalType.BOOLEAN: True,
        LogicalType.STRING: "abc",
        LogicalType.BINARY: b"abc",
        LogicalType.DECIMAL: Decimal(1),
        LogicalType.NULL: None,
    }
    return make([special.get(logical, 0), None], arrow)


def unchecked_runs(run_ends: list[int], values: pa.Array) -> pa.Array:
    """Build a run-end encoded array as a reader does, without the check of its values."""
    arrow = pa.run_end_encoded(pa.int32(), values.type)
    children = [pa.array(run_ends, pa.int32()), values]
    return pa.Array.from_buffers(arrow, run_ends[-1], [None], children=children)


# --- The registry ------------------------------------------------------------------------------


def test_names_and_tags_are_those_of_the_specification() -> None:
    section = SPEC.read_text(encoding="utf-8").split("## Logical types")[1].split("\n## ")[0]
    rows = re.findall(r"^\| (\d+) \| `(\w+)` \|", section, flags=re.MULTILINE)
    assert len(rows) == 12
    assert [(str(member.tag), member.value) for member in LogicalType] == rows


def test_a_logical_type_is_found_by_its_name() -> None:
    assert LogicalType("timestamp_aware") is LogicalType.TIMESTAMP_AWARE


@pytest.mark.parametrize(("expected", "arrow"), TYPE_PAIRS, ids=str)
def test_every_arrow_type_has_its_logical_type(expected: LogicalType, arrow: pa.DataType) -> None:
    dictionary = pa.dictionary(pa.int8(), arrow)
    assert logical_type("x", arrow) is expected
    assert logical_type("x", dictionary) is expected
    assert logical_type("x", pa.dictionary(pa.int8(), dictionary)) is expected
    assert logical_type("x", pa.run_end_encoded(pa.int32(), dictionary)) is expected


@pytest.mark.parametrize(("arrow", "kind"), UNSUPPORTED, ids=str)
def test_an_unsupported_type_is_refused_by_kind(arrow: pa.DataType, kind: str) -> None:
    with pytest.raises(UnsupportedDataError) as caught:
        logical_type("amount", arrow)
    assert f'"amount" has the type {kind}, which' in str(caught.value)
    # A parameter, such as the field names of a struct, can be a cell value.
    assert "ann@example.org" not in str(caught.value)


def test_a_pandas_extension_type_is_named_by_its_extension_name() -> None:
    periods = pa.array(pd.period_range("2026-01-01", periods=2, freq="D"))
    with pytest.raises(UnsupportedDataError, match=r"extension<pandas\.period>, which"):
        logical_type("month", periods.type)


@pytest.mark.parametrize("zone", PATH_ZONES)
def test_a_time_zone_that_is_a_file_path_is_refused_and_not_shown(zone: str) -> None:
    arrow = pa.timestamp("us", zone)
    dictionary = pa.dictionary(pa.int8(), arrow)
    for one in (arrow, dictionary, pa.run_end_encoded(pa.int32(), dictionary)):
        with pytest.raises(UnsupportedDataError) as caught:
            prepare(pa.table({"paid": pa.chunked_array([], type=one)}))
        with pytest.raises(DeclaredSchemaError) as declared:
            CaptureOptions(schema={"paid": one})
        refusal = "timestamp with a file path as its time zone, which"
        assert f'"paid" has the type {refusal}' in str(caught.value)
        assert f'"paid" is declared as {refusal}' in str(declared.value)
        for message in (str(caught.value), str(declared.value)):
            assert "by name, such as Europe/Paris." in message
            assert "extension" not in message
            assert zone not in message
    with pytest.raises(ValueError, match="No supported Arrow type"):
        type_named(str(arrow))


@pytest.mark.parametrize(
    "zone",
    [
        *("UTC", "+02:00", "-05:30", "Europe/Paris", "America/Argentina/Buenos_Aires"),
        *("Etc/GMT+5", "C:x", "CC:/x"),
    ],
)
def test_any_other_time_zone_is_accepted(zone: str) -> None:
    arrow = pa.timestamp("us", zone)
    assert logical_type("x", arrow) is LogicalType.TIMESTAMP_AWARE
    assert type_named(str(arrow)) == arrow
    assert CaptureOptions(schema={"x": arrow}).schema == {"x": arrow}


# --- Type names --------------------------------------------------------------------------------


def names_on_the_page() -> set[str]:
    """Return the type names in the published list, without the words that explain them."""
    page = reference.SPEC.with_name("store-format.md").read_text(encoding="utf-8")
    section = page.split("\n### Type names\n")[1].split("\n## ")[0]
    quoted = re.findall(r"`([^`]+)`", section)
    return {*quoted} - {"float16", "float32", "float64", "s", "ms", "us", "ns"}


def test_the_published_names_are_those_of_the_supported_types() -> None:
    def kind(name: str) -> str:
        return re.split(r"[\[(]", name)[0]

    narrow = {"decimal32", "decimal64"}
    published = names_on_the_page()
    assert {kind(name) for name in published} - narrow == {kind(str(one)) for _, one in TYPE_PAIRS}
    for name in published:
        if kind(name) not in narrow or hasattr(pa, kind(name)):
            assert str(type_named(name)) == name


@pytest.mark.parametrize(
    "arrow",
    [
        *(arrow for _, arrow in TYPE_PAIRS),
        pa.binary(0),
        pa.timestamp("us", "+05:30"),
        pa.timestamp("ms", "America/Argentina/Buenos_Aires"),
        pa.decimal128(38, -3),
        pa.decimal256(1, 0),
    ],
    ids=str,
)
def test_a_type_is_found_by_its_name(arrow: pa.DataType) -> None:
    found = type_named(str(arrow))
    assert found == arrow
    assert str(found) == str(arrow)


@pytest.mark.parametrize("name", ["decimal32", "decimal64"])
def test_a_narrow_decimal_is_found_where_pyarrow_has_it(name: str) -> None:
    if hasattr(pa, name):
        assert type_named(f"{name}(9, 2)") == getattr(pa, name)(9, 2)
        assert storage_name(getattr(pa, name)(9, 2)) == name
    else:
        with pytest.raises(ValueError, match=name):
            type_named(f"{name}(9, 2)")


@pytest.mark.parametrize(
    "name",
    [
        # other spellings, most of them known to pyarrow
        *("float64", "float16", "f8", "INT64", "int64 ", "str", "utf8", "boolean", "date32"),
        *("timestamp[US]", "timestamp[us,tz=UTC]", "timestamp[us, tz=]", "timestamp[us, tz=UTC"),
        *("decimal128(12,2)", "decimal128(012, 2)", "decimal128(12, -0)", "decimal(12, 2)"),
        *("fixed_size_binary[03]", "fixed_size_binary[-1]", "fixed_size_binary"),
        # impossible or unknown
        *("decimal128(99, 2)", "decimal128(0, 0)", "decimal128(5, 99999999999)", "decimal99(5, 2)"),
        *("fixed_size_binary[99999999999]", "timestamp[h, tz=UTC]", "timestamp[us, tz=\ud800]"),
        *("", "None", "money"),
        # not fingerprinted, or written as the type of its values
        *("month_day_nano_interval", "list<item: int64>", "dictionary<string>"),
        str(pa.dictionary(pa.int8(), pa.string())),
    ],
    ids=ascii,
)
def test_any_other_spelling_of_a_type_is_refused(name: str) -> None:
    with pytest.raises(ValueError, match="No supported Arrow type"):
        type_named(name)


@pytest.mark.parametrize(("logical", "arrow"), TYPE_PAIRS, ids=str)
def test_a_storage_name_leaves_out_the_time_zone_and_the_scale(
    logical: LogicalType, arrow: pa.DataType
) -> None:
    expected = {
        LogicalType.TIMESTAMP_AWARE: re.sub(r", tz=.*\]", "]", str(arrow)),
        LogicalType.DECIMAL: re.sub(r"\(.*\)", "", str(arrow)),
    }.get(logical, str(arrow))
    dictionary = pa.dictionary(pa.int8(), arrow)
    assert storage_name(arrow) == expected
    assert storage_name(dictionary) == f"dictionary<{expected}>"
    assert (
        storage_name(pa.run_end_encoded(pa.int32(), dictionary))
        == f"run_end_encoded<dictionary<{expected}>>"
    )
    assert plain_type(pa.run_end_encoded(pa.int32(), dictionary)) == arrow


# --- Preparing a table -------------------------------------------------------------------------


def test_prepare_keeps_plain_columns_names_and_order() -> None:
    table = pa.table({"b": [1, None], "a": ["x", "y"]})
    assert prepare(table).equals(table)


def test_prepare_keeps_the_row_count_of_a_table_without_columns() -> None:
    assert prepare(pa.table({"a": [1, 2]}).select([])).num_rows == 2


def test_prepare_refuses_a_duplicate_name() -> None:
    table = pa.table([pa.array([1]), pa.array([2]), pa.array([3])], names=["a", "id", "id"])
    with pytest.raises(UnsupportedDataError, match='"id"'):
        prepare(table)


def test_prepare_refuses_an_unsupported_column() -> None:
    with pytest.raises(UnsupportedDataError, match='"tags"'):
        prepare(pa.table({"id": [1], "tags": [[1, 2]]}))


def named_as_extension(values: pa.Array, extension: str | bytes) -> pa.Table:
    """Build the table that a pyarrow gives which does not know the extension type of a column."""
    field = pa.field("key", values.type, metadata={"ARROW:extension:name": extension})
    return pa.table([values], schema=pa.schema([field]))


@pytest.mark.parametrize(
    "values",
    [
        pa.array([b"k" * 16, None], pa.binary(16)),
        pa.array([], pa.binary(16)),
        pa.nulls(2, pa.binary(16)),
        pa.nulls(2),
        pa.array(["a", "a"]).dictionary_encode(),
        pa.RunEndEncodedArray.from_arrays(pa.array([2], pa.int32()), ["a"]),
    ],
    ids=["values", "empty", "all-null", "null", "dictionary", "runs"],
)
def test_a_stripped_extension_type_is_refused_as_a_known_one_is(values: pa.Array) -> None:
    with pytest.raises(UnsupportedDataError) as known:
        logical_type("key", pa.uuid())
    with pytest.raises(UnsupportedDataError) as stripped:
        prepare(named_as_extension(values, "arrow.uuid"))
    assert str(stripped.value) == str(known.value)


@pytest.mark.parametrize(
    ("extension", "kind"),
    [
        ("geo.point[ann@example.org]", "extension<geo.point>"),
        ("geo.point<ann@example.org>", "extension<geo.point>"),
        ("geo.point(ann@example.org)", "extension<geo.point>"),
        (b"\xffgeo[ann@example.org]", "extension<\ufffdgeo>"),
        ("", "extension<>"),
    ],
    ids=ascii,
)
def test_the_name_of_a_stripped_extension_type_is_not_trusted(
    extension: str | bytes, kind: str
) -> None:
    with pytest.raises(UnsupportedDataError) as caught:
        prepare(named_as_extension(pa.array([1]), extension))
    assert f'"key" has the type {kind}, which' in str(caught.value)
    assert "ann@example.org" not in str(caught.value)


def test_other_metadata_of_a_field_does_not_matter() -> None:
    field = pa.field("id", pa.int64(), metadata={"ARROW:extension:metadata": "", "unit": "m"})
    table = pa.table([pa.array([1])], schema=pa.schema([field]))
    assert prepare(table).equals(table)


@pytest.mark.parametrize(("logical", "arrow"), TYPE_PAIRS, ids=str)
def test_prepare_decodes_every_value_type(logical: LogicalType, arrow: pa.DataType) -> None:
    values = sample(logical, arrow).chunk(0)
    dictionary = pa.DictionaryArray.from_arrays(pa.array([0, 1, None, 0], pa.int8()), values)
    runs = pa.RunEndEncodedArray.from_arrays(pa.array([1, 3, 4], pa.int32()), dictionary[1:])
    decoded = prepare(pa.table({"d": dictionary, "r": runs}))

    # The storage type may differ from that of the values, so compare as the type they have.
    plain = values.cast(decoded.schema.field("d").type)
    expected_dictionary = pa.concat_arrays([plain, pa.nulls(1, plain.type), plain[:1]])
    expected_runs = pa.concat_arrays([pa.nulls(3, plain.type), plain[:1]])
    assert logical_type("d", plain.type) is logical
    assert decoded.column("d").equals(pa.chunked_array([expected_dictionary]))
    assert decoded.column("r").equals(pa.chunked_array([expected_runs]))
    # An index that points at a null value is a missing value too.
    assert decoded.column("d").null_count == (4 if logical is LogicalType.NULL else 2)


def test_prepare_decodes_slices_and_chunks_with_their_own_dictionaries() -> None:
    first = pa.array(["a", "b", "c"]).dictionary_encode().slice(1, 2)
    second = pa.array(["z", "a"]).dictionary_encode()
    column = prepare(pa.table({"x": pa.chunked_array([first, second])})).column("x")
    assert column.to_pylist() == ["b", "c", "z", "a"]


def test_prepare_decodes_sliced_runs() -> None:
    runs = pa.RunEndEncodedArray.from_arrays(pa.array([2, 5, 6], pa.int32()), ["a", None, "c"])
    column = pa.chunked_array([runs.slice(1, 2), runs.slice(4)])
    assert prepare(pa.table({"x": column})).column("x").to_pylist() == ["a", None, None, "c"]


def test_prepare_decodes_an_empty_chunk() -> None:
    dictionary = pa.array(["a"]).dictionary_encode()
    runs = pa.RunEndEncodedArray.from_arrays(pa.array([2], pa.int32()), dictionary)
    decoded = prepare(pa.table({"d": dictionary[:0], "r": runs[:0]}))
    assert decoded.equals(pa.table({"d": [], "r": []}, schema=decoded.schema))
    assert decoded.schema.types == [pa.large_string(), pa.large_string()]


def test_prepare_decodes_a_dictionary_of_runs_of_a_dictionary() -> None:
    inner = pa.array(["a", "b"], pa.string_view())
    dictionary = pa.DictionaryArray.from_arrays(pa.array([1, 0], pa.int8()), inner)
    runs = pa.RunEndEncodedArray.from_arrays(pa.array([2, 3], pa.int32()), dictionary)
    outer = pa.DictionaryArray.from_arrays(pa.array([2, 0, None], pa.int8()), runs)
    assert prepare(pa.table({"x": outer})).column("x").to_pylist() == ["a", "b", None]


@pytest.mark.parametrize(
    "arrow",
    [
        pa.dictionary(pa.int8(), pa.string_view()),
        pa.run_end_encoded(pa.int32(), pa.dictionary(pa.int8(), pa.float16())),
    ],
    ids=str,
)
def test_prepare_decodes_a_column_without_chunks(arrow: pa.DataType) -> None:
    decoded = prepare(pa.table({"x": pa.chunked_array([], type=arrow)})).column("x")
    assert len(decoded) == 0
    assert not pa.types.is_dictionary(decoded.type)
    assert not pa.types.is_run_end_encoded(decoded.type)


@pytest.mark.parametrize("day", [0, -1, 2**31, (2**63 - 1) // (DAY * 1000)])
def test_prepare_accepts_a_date64_of_whole_days(day: int) -> None:
    table = pa.table({"x": make([day * DAY * 1000, None], pa.date64())})
    assert prepare(table).equals(table)


@pytest.mark.parametrize("milliseconds", [1, -1, DAY * 1000 + 1, 2**63 - 1, -(2**63)])
@pytest.mark.parametrize("encoding", [None, "dictionary", "runs"])
def test_prepare_refuses_a_date64_within_a_day(milliseconds: int, encoding: str | None) -> None:
    column = make([0, milliseconds], pa.date64())
    if encoding == "dictionary":
        indices = pa.array([1, 0], pa.int8())
        column = pa.DictionaryArray.from_arrays(indices, column.chunk(0))
    elif encoding == "runs":
        column = unchecked_runs([1, 2], column.chunk(0))
    with pytest.raises(UnsupportedDataError, match='"when"') as caught:
        prepare(pa.table({"when": column}))
    assert not re.search(r"\d{3}", str(caught.value))


@pytest.mark.parametrize("run_ends", [[-3, 0, 5], [4, 2, 5]], ids=["not-positive", "falling"])
def test_prepare_refuses_run_ends_that_are_not_positive_and_increasing(run_ends: list[int]) -> None:
    runs = unchecked_runs(run_ends, pa.array([7, 8, 9]))
    with pytest.raises(pa.ArrowInvalid, match="run end"):
        prepare(pa.table({"x": runs}))


# --- Conversions that keep every value ---------------------------------------------------------


@pytest.mark.parametrize(
    ("source", "declared"),
    [
        pytest.param(sample(logical, source), declared, id=f"{source}-{declared}")
        for logical, types in ARROW_TYPES.items()
        for source, declared in product(types, types)
    ],
)
def test_any_storage_type_converts_to_another(
    source: pa.ChunkedArray, declared: pa.DataType
) -> None:
    converted = convert("x", source, declared, nan_is_null=True)
    assert converted.type == declared
    assert converted.null_count == source.null_count
    assert converted.cast(source.type).equals(source)


@pytest.mark.parametrize(
    ("values", "source", "declared", "expected"),
    [
        # integer to integer
        ([127, -128], pa.int64(), pa.int8(), [127, -128]),
        ([2**63 - 1, 0], pa.uint64(), pa.int64(), [2**63 - 1, 0]),
        # integer to float
        ([2**53, -(2**53), 2**60], pa.int64(), pa.float64(), [2.0**53, -(2.0**53), 2.0**60]),
        ([-(2**63), 2**63 - 1024], pa.int64(), pa.float64(), [-(2.0**63), 2.0**63 - 1024]),
        ([2**63, 2**64 - 2048], pa.uint64(), pa.float64(), [2.0**63, 2.0**64 - 2048]),
        ([2**24, 2**60], pa.int64(), pa.float32(), [2.0**24, 2.0**60]),
        ([2048, -65504], pa.int64(), pa.float16(), [2048.0, -65504.0]),
        ([255], pa.uint8(), pa.float32(), [255.0]),
        # float to integer
        ([2.0**60, -(2.0**63)], pa.float64(), pa.int64(), [2**60, -(2**63)]),
        ([2.0**63, 2.0**64 - 2048], pa.float64(), pa.uint64(), [2**63, 2**64 - 2048]),
        ([127.0, -128.0, -0.0], pa.float64(), pa.int8(), [127, -128, 0]),
        ([65504.0], pa.float16(), pa.int32(), [65504]),
        # float to float
        ([1.5, INF, -INF, 2.0**-149], pa.float64(), pa.float32(), [1.5, INF, -INF, 2.0**-149]),
        ([65504.0, INF], pa.float64(), pa.float16(), [65504.0, INF]),
        # decimals
        (
            [2**64 - 1],
            pa.uint64(),
            pa.decimal128(38, 18),
            [Decimal("18446744073709551615.000000000000000000")],
        ),
        ([-(2**63)], pa.int64(), pa.decimal128(19, 0), [Decimal(-(2**63))]),
        ([1200], pa.int64(), pa.decimal128(2, -2), [Decimal("1.2E3")]),
        ([Decimal("1.10")], pa.decimal128(3, 2), pa.decimal128(2, 1), [Decimal("1.1")]),
        ([Decimal(1)], pa.decimal128(1, 0), pa.decimal256(76, 75), [Decimal(1)]),
        # pyarrow's own cast refuses this one, although it only takes zeros off
        (
            [Decimal("18446744073709551615.000000000000000000")],
            pa.decimal128(38, 18),
            pa.decimal128(20, 0),
            [Decimal(2**64 - 1)],
        ),
        # date and timestamp
        ([0, -1, 19_000], pa.date32(), pa.timestamp("ns"), [0, -DAY * 10**9, 1_641_600 * 10**12]),
        (
            [2**31 - 1, -(2**31)],
            pa.date32(),
            pa.timestamp("s"),
            [(2**31 - 1) * DAY, -(2**31) * DAY],
        ),
        ([-DAY * 1000], pa.date64(), pa.timestamp("us"), [-DAY * 10**6]),
        ([0, -DAY, 19_000 * DAY], pa.timestamp("s"), pa.date32(), [0, -1, 19_000]),
        ([-DAY * 10**9], pa.timestamp("ns"), pa.date64(), [-DAY * 1000]),
        ([2**32 * DAY], pa.timestamp("s"), pa.date64(), [2**32 * DAY * 1000]),
        # units before 1970 and in a negative duration
        ([-1], pa.timestamp("s"), pa.timestamp("ns"), [-(10**9)]),
        ([-(10**9)], pa.timestamp("ns", "UTC"), pa.timestamp("s", "Europe/Paris"), [-1]),
        ([-1000], pa.duration("ms"), pa.duration("s"), [-1]),
    ],
)
def test_a_value_at_the_edge_is_kept(
    values: list[object], source: pa.DataType, declared: pa.DataType, expected: list[object]
) -> None:
    converted = convert("x", make([*values, None], source), declared, nan_is_null=False)
    assert converted.equals(make([*expected, None], declared))


def test_a_decimal_zero_is_kept_at_any_scale() -> None:
    column = make([0, None], pa.decimal128(5, 0))
    converted = convert("x", column, pa.decimal128(38, 60), nan_is_null=True)
    assert converted.type == pa.decimal128(38, 60)
    assert convert("x", converted, column.type, nan_is_null=True).equals(column)


@pytest.mark.parametrize("name", ["decimal32", "decimal64"])
def test_narrow_decimals(name: str) -> None:
    if not hasattr(pa, name):
        pytest.skip(f"this pyarrow has no {name}")
    declared = getattr(pa, name)(5, 2)
    assert logical_type("x", declared) is LogicalType.DECIMAL
    converted = convert("x", make([12, None], pa.int64()), declared, nan_is_null=True)
    assert converted.type == declared
    assert converted.to_pylist() == [Decimal("12.00"), None]
    back = convert("x", converted, pa.decimal256(76, 70), nan_is_null=True)
    assert back.to_pylist() == [Decimal(12), None]
    with pytest.raises(DeclaredSchemaError):
        convert("x", make([1000], pa.int64()), declared, nan_is_null=True)


@pytest.mark.parametrize(
    "declared",
    [pa.dictionary(pa.int8(), pa.float32()), pa.run_end_encoded(pa.int32(), pa.float32())],
    ids=str,
)
def test_a_declared_encoding_means_the_type_of_its_values(declared: pa.DataType) -> None:
    converted = convert("x", make([1], pa.int64()), declared, nan_is_null=True)
    assert converted.equals(make([1.0], pa.float32()))


def test_every_chunk_is_converted() -> None:
    column = pa.chunked_array([pa.array([1, None]), pa.array([], pa.int64()), pa.array([2])])
    converted = convert("x", column, pa.float64(), nan_is_null=True)
    assert converted.to_pylist() == [1.0, None, 2.0]


@given(
    st.integers(-(2**63), 2**64 - 1)
    | st.builds(lambda n, shift: n << shift, st.integers(0, 2**54 - 1), st.integers(0, 10))
)
def test_an_integer_becomes_a_float_exactly_when_the_float_equals_it(value: int) -> None:
    column = make([value], pa.uint64() if value >= 2**63 else pa.int64())
    if int(float(value)) == value:
        converted = convert("x", column, pa.float64(), nan_is_null=True)
        assert converted.to_pylist() == [float(value)]
        assert convert("x", converted, column.type, nan_is_null=True).equals(column)
    else:
        with pytest.raises(DeclaredSchemaError):
            convert("x", column, pa.float64(), nan_is_null=True)


# --- Missing values ----------------------------------------------------------------------------


@pytest.mark.parametrize("arrow", ARROW_TYPES[LogicalType.FLOAT], ids=str)
def test_a_nan_becomes_a_missing_integer_only_when_it_counts_as_missing(arrow: pa.DataType) -> None:
    column = make([1.0, NAN, None], arrow)
    converted = convert("x", column, pa.int64(), nan_is_null=True)
    assert converted.equals(make([1, None, None], pa.int64()))
    with pytest.raises(DeclaredSchemaError):
        convert("x", column, pa.int64(), nan_is_null=False)


@pytest.mark.parametrize("nan_is_null", [True, False])
@pytest.mark.parametrize("declared", ARROW_TYPES[LogicalType.FLOAT], ids=str)
def test_a_nan_stays_a_nan_in_another_float(declared: pa.DataType, nan_is_null: bool) -> None:
    column = make([1.0, NAN, None], pa.float64())
    converted = convert("x", column, declared, nan_is_null=nan_is_null)
    assert converted.type == declared
    assert pc.is_nan(converted.cast(pa.float64())).to_pylist() == [False, True, None]


@pytest.mark.parametrize("declared", [arrow for _, arrow in TYPE_PAIRS], ids=str)
@pytest.mark.parametrize(
    "column",
    [
        pa.chunked_array([], pa.string()),
        make([], pa.int64()),
        make([None, None], pa.string()),
        make([None], pa.binary(5)),
        make([None], pa.null()),
        make([NAN, None], pa.float64()),
        make([NAN], pa.float16()),
    ],
    ids=["no-chunk", "no-row", "string", "fixed-size", "null", "nan", "nan16"],
)
def test_a_column_of_missing_values_becomes_any_type(
    column: pa.ChunkedArray, declared: pa.DataType
) -> None:
    converted = convert("x", column, declared, nan_is_null=True)
    assert converted.type == declared
    assert len(converted) == converted.null_count == len(column)


def test_a_nan_that_is_a_value_does_not_make_a_column_missing() -> None:
    with pytest.raises(DeclaredSchemaError):
        convert("x", make([NAN], pa.float64()), pa.string(), nan_is_null=False)


# --- Refusals ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("source", "target"),
    [
        (source, target)
        for source, target in product(LogicalType, LogicalType)
        # A null column has only missing values, so it converts to anything.
        if source not in {target, LogicalType.NULL} and (source, target) not in CROSSINGS
    ],
    ids=lambda logical: logical.value,
)
def test_every_other_pair_of_logical_types_is_refused(
    source: LogicalType, target: LogicalType
) -> None:
    column = sample(source, ARROW_TYPES[source][0])
    with pytest.raises(DeclaredSchemaError) as caught:
        convert("amount", column, ARROW_TYPES[target][0], nan_is_null=True)
    assert '"amount"' in str(caught.value)
    assert f"from {source.value} to {target.value}" in str(caught.value)


@pytest.mark.parametrize(("arrow", "kind"), UNSUPPORTED, ids=str)
def test_an_unsupported_declared_type_is_refused_by_kind(arrow: pa.DataType, kind: str) -> None:
    with pytest.raises(DeclaredSchemaError) as caught:
        CaptureOptions(schema={"id": pa.int64(), "amount": arrow})
    assert f'"amount" is declared as {kind}, which' in str(caught.value)
    assert "Declare a supported type" in str(caught.value)
    assert "ann@example.org" not in str(caught.value)


@pytest.mark.parametrize(
    ("value", "source", "declared"),
    [
        # integer to integer
        (12345, pa.int64(), pa.int8()),
        (-12345, pa.int64(), pa.uint64()),
        (2**63, pa.uint64(), pa.int64()),
        # integer to float
        (2**53 + 1, pa.int64(), pa.float64()),
        (-(2**53) - 1, pa.int64(), pa.float64()),
        (2**63 - 1, pa.int64(), pa.float64()),
        (2**64 - 1, pa.uint64(), pa.float64()),
        (2**24 + 1, pa.int64(), pa.float32()),
        (65536, pa.int64(), pa.float16()),
        # float to integer
        (1234.5, pa.float64(), pa.int64()),
        (127.5, pa.float64(), pa.int8()),
        (-0.125, pa.float64(), pa.uint8()),
        (-1234.0, pa.float64(), pa.uint64()),
        (2.0**63, pa.float64(), pa.int64()),
        (-(2.0**63) - 2048, pa.float64(), pa.int64()),
        (2.0**64, pa.float64(), pa.uint64()),
        (INF, pa.float64(), pa.int64()),
        (-INF, pa.float32(), pa.int64()),
        # float to float
        (0.1234, pa.float64(), pa.float32()),
        (1e300, pa.float64(), pa.float32()),
        (65536.0, pa.float32(), pa.float16()),
        # decimals; pyarrow returns another number for 150 instead of refusing it
        (150, pa.int64(), pa.decimal128(38, 38)),
        (12345, pa.int64(), pa.decimal128(4, 0)),
        (12345, pa.int64(), pa.decimal128(5, -1)),
        (Decimal("123.45"), pa.decimal128(5, 2), pa.decimal256(5, 1)),
        # a step between scales beyond the end of pyarrow's tables
        (123, pa.decimal128(5, 0), pa.decimal128(38, 60)),
        (123, pa.decimal256(5, 0), pa.decimal256(76, 100)),
        # date and timestamp
        (2**31 - 1, pa.date32(), pa.timestamp("ns")),
        (DAY + 1, pa.timestamp("s"), pa.date32()),
        (-(DAY // 2), pa.timestamp("s"), pa.date32()),
        (DAY * 10**9 + 1, pa.timestamp("ns"), pa.date32()),
        (2**32 * DAY, pa.timestamp("s"), pa.date32()),
        (2**62 // DAY * DAY, pa.timestamp("s"), pa.date64()),
        # units; pyarrow wraps the time instead of refusing it
        (2**31 - 1, pa.time32("s"), pa.time32("ms")),
        (1234, pa.time64("ns"), pa.time64("us")),
        (2**62, pa.timestamp("s"), pa.timestamp("ns")),
        (-1234, pa.timestamp("ns", "UTC"), pa.timestamp("us", "UTC")),
        (1234, pa.duration("ms"), pa.duration("s")),
        # width
        (b"\x31\x32\x33\x34", pa.binary(), pa.binary(3)),
        (b"\x31\x32\x33\x34", pa.binary(4), pa.binary(5)),
    ],
)
def test_a_value_that_would_change_is_refused_and_not_shown(
    value: object, source: pa.DataType, declared: pa.DataType
) -> None:
    with pytest.raises(DeclaredSchemaError) as caught:
        convert("amount", make([value, None], source), declared, nan_is_null=True)
    message = str(caught.value)
    for part in ('"amount"', str(source), str(declared)):
        assert part in message

    # pyarrow's own error, which quotes the value, must not be printed with ours.
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__
    text = value.decode() if isinstance(value, bytes) else str(value).lstrip("-")
    assert text not in message.replace(str(source), "").replace(str(declared), "")


def test_one_inexact_value_refuses_the_whole_column() -> None:
    column = pa.chunked_array([pa.array([1, 2]), pa.array([None, 2**53 + 1])])
    with pytest.raises(DeclaredSchemaError):
        convert("x", column, pa.float64(), nan_is_null=True)
