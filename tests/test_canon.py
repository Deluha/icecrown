"""The canonical bytes of a cell, against the published vectors and a scalar reference."""

from __future__ import annotations

import math
import re
import struct
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING

import pyarrow as pa  # type: ignore[import-untyped]  # pyarrow ships no type information
import pytest
from hypothesis import given
from hypothesis import strategies as st

from icecrown._canon import encode, settle
from icecrown._errors import UnsupportedDataError
from icecrown._types import LogicalType, logical_type

if TYPE_CHECKING:
    from collections.abc import Sequence
    from typing import Literal

    Case = tuple[Sequence[object], st.SearchStrategy[object]]

SPEC = Path(__file__).parents[1] / "docs" / "reference" / "fingerprint-spec.md"
DAY_MS = 86_400_000
NANOSECONDS = {"s": 10**9, "ms": 10**6, "us": 10**3, "ns": 1}
INF = float("inf")
NAN = float("nan")


# --- The reference: one value at a time, with the standard library only -------------------------


def reference_value(logical: LogicalType, value: object) -> bytes:
    """Return the value bytes; a date is a number of days, another temporal value nanoseconds."""
    match value:
        case bytes():
            content = value
        case str():
            content = value.encode()
        case bool():
            content = bytes([value])
        case Decimal():
            content = reference_decimal(value)
        case float():
            nan = bytes.fromhex("000000000000f87f")
            content = nan if math.isnan(value) else struct.pack("<d", value + 0.0)
        case int() if logical is LogicalType.INTEGER:
            content = value.to_bytes(8 if value < 2**63 else 9, "little", signed=True)
        case int() if logical in {LogicalType.DATE, LogicalType.TIME}:
            content = struct.pack("<q", value)
        case int():
            content = struct.pack("<qI", *divmod(value, 10**9))
        case _:
            raise AssertionError(value)
    return content


def reference_decimal(value: Decimal) -> bytes:
    sign, digits, exponent = value.as_tuple()
    assert isinstance(exponent, int)
    coefficient = int("".join(map(str, digits)))
    if coefficient == 0:
        return b"0E0"
    while coefficient % 10 == 0:
        coefficient //= 10
        exponent += 1
    return f"{'-' * sign}{coefficient}E{exponent}".encode()


def reference_cell(name: str, logical: LogicalType, value: object) -> bytes:
    head = struct.pack("<I", len(name.encode())) + name.encode()
    if value is None:
        return head + bytes(5)
    content = reference_value(logical, value)
    return head + struct.pack("<BI", logical.tag, len(content)) + content


def reference_round(value: float, places: int) -> float:
    product = value * 10.0**places
    return float(round(product)) / 10.0**places if math.isfinite(product) else value


# --- Arrow arrays of every storage type ---------------------------------------------------------


def make(stored: Sequence[object], arrow: pa.DataType) -> pa.Array:
    """Build an array; an integer for a temporal type is its stored count."""
    if pa.types.is_float16(arrow):  # pyarrow 18 cannot build one from Python floats
        return pa.array(stored, pa.float64()).cast(arrow)
    if pa.types.is_temporal(arrow):
        count = pa.int32() if arrow.bit_width == 32 else pa.int64()
        return pa.array(stored, count).view(arrow)
    if pa.types.is_decimal(arrow) and arrow.bit_width < 128:
        # pyarrow 26 builds no decimal64 of a negative scale with a coefficient beyond 2^63 / 100
        return pa.array(stored, pa.decimal128(arrow.precision, arrow.scale)).cast(arrow)
    return pa.array(stored, arrow)


def count_size(arrow: pa.DataType) -> tuple[int, int]:
    """Return what one stored count is worth to the reference, as a multiplier and a divisor."""
    if pa.types.is_date64(arrow):
        return 1, DAY_MS
    if pa.types.is_temporal(arrow) and not pa.types.is_date(arrow):
        return NANOSECONDS[arrow.unit], 1
    return 1, 1


def meaning(stored: object, arrow: pa.DataType) -> object:
    """Return the value that the reference takes for a stored one."""
    multiplier, divisor = count_size(arrow)
    return stored * multiplier // divisor if type(stored) is int else stored


def stored_as(value: object, arrow: pa.DataType) -> object:
    """Return what is stored for a value of the reference: the opposite of `meaning`."""
    multiplier, divisor = count_size(arrow)
    return value * divisor // multiplier if type(value) is int else value


def whole(low: int, high: int, step: int = 1) -> Case:
    """Return the edges of a range and a strategy for it, as multiples of a step."""
    near_zero = [n for n in (-1001, -1000, -999, -1, 0, 1, 999, 1000, 1001) if low <= n <= high]
    edges = [n * step for n in (low, low + 1, *near_zero, high - 1, high)]
    return edges, st.integers(low, high).map(lambda n: n * step)


def signed(bits: int) -> Case:
    return whole(-(2 ** (bits - 1)), 2 ** (bits - 1) - 1)


def floats(width: Literal[16, 32, 64], largest: float, smallest: float) -> Case:
    edges = [0.0, -0.0, 1.5, -1.5, largest, -largest, smallest, -smallest, INF, -INF, NAN]
    return edges, st.floats(width=width)


def decimals(arrow: pa.DataType) -> Case:
    def number(coefficient: int) -> Decimal:  # from text, which no context rounds
        return Decimal(f"{coefficient}E{-arrow.scale}")

    top = 10**arrow.precision - 1
    edges = [number(n) for n in (0, 1, -1, 10, -100, 101, (top + 1) // 10, top, -top)]
    return edges, st.integers(-top, top).map(number)


TEXTS = ["", "a", "\0", "\u00e9", "e\u0301", "\U0001f9ca", "long" * 2000]
UNITS = ("s", "ms", "us", "ns")

INTEGERS = [pa.int8(), pa.int16(), pa.int32(), pa.int64()]
UNSIGNED = [pa.uint8(), pa.uint16(), pa.uint32(), pa.uint64()]
FLOATS = [pa.float16(), pa.float32(), pa.float64()]
STRINGS = [pa.string(), pa.large_string(), pa.string_view()]
BINARIES = [pa.binary(), pa.large_binary(), pa.binary_view()]
DATES = [pa.date32(), pa.date64()]
TIMES = [pa.time32("s"), pa.time32("ms"), pa.time64("us"), pa.time64("ns")]
TIMESTAMPS = [pa.timestamp(unit) for unit in UNITS]
AWARE = [pa.timestamp(unit, zone) for unit in UNITS for zone in ("UTC", "Europe/Paris")]
DURATIONS = [pa.duration(unit) for unit in UNITS]
DECIMALS = [
    *(pa.decimal128(12, 2), pa.decimal128(38, 0), pa.decimal128(4, -2)),
    *(pa.decimal256(50, 2), pa.decimal256(76, 70)),
]
if hasattr(pa, "decimal32"):  # not in pyarrow 18
    DECIMALS += [pa.decimal32(9, 2), pa.decimal64(18, -2)]

EXTREME_DECIMALS = [pa.decimal128(38, 38), pa.decimal128(38, 60), pa.decimal256(76, 100)]

# Every storage type: the values to try in it, and a strategy for the values it stores.
CASES: dict[pa.DataType, Case] = {
    **{arrow: signed(arrow.bit_width) for arrow in INTEGERS},
    **{arrow: whole(0, 2**arrow.bit_width - 1) for arrow in UNSIGNED},
    pa.uint64(): ([0, 1, 2**63 - 1, 2**63, 2**64 - 1], st.integers(0, 2**64 - 1)),
    pa.float16(): floats(16, 65504.0, 2.0**-24),
    pa.float32(): floats(32, (2 - 2.0**-23) * 2.0**127, 2.0**-149),
    pa.float64(): floats(64, 1.7976931348623157e308, 5e-324),
    pa.bool_(): ([True, False], st.booleans()),
    **dict.fromkeys(STRINGS, (TEXTS, st.text())),
    **dict.fromkeys(BINARIES, ([b"", b"\x00", b"\x00\xff", b"long" * 2000], st.binary())),
    pa.binary(3): ([b"\x00\x00\x00", b"\xff\xff\xff"], st.binary(min_size=3, max_size=3)),
    pa.date32(): signed(32),
    pa.date64(): whole(-(2**33), 2**33, DAY_MS),  # more days than 32 bits hold
    pa.time32("s"): signed(32),
    pa.time32("ms"): signed(32),
    pa.time64("us"): whole(-(2**63 // 1000), 2**63 // 1000),  # all that fits as nanoseconds
    pa.time64("ns"): signed(64),
    **dict.fromkeys([*TIMESTAMPS, *AWARE, *DURATIONS], signed(64)),
    **{arrow: decimals(arrow) for arrow in [*DECIMALS, *EXTREME_DECIMALS]},
    pa.null(): ([None], st.none()),
}


# --- Published vectors --------------------------------------------------------------------------


def text_cast(text: str, arrow: pa.DataType) -> pa.Array:
    return pa.array([text]).cast(arrow)


SECOND = pa.timestamp("s")
VECTORS = {
    **{
        ("integer", str(value)): pa.array([value], pa.uint64() if value > 0 else pa.int64())
        for value in (0, 1, -1, 2**63 - 1, -(2**63), 2**63, 2**64 - 1)
    },
    **{
        ("float", str(value)): pa.array([value])
        for value in (0.0, -0.0, 1.5, 0.1, 5e-324, INF, -INF)
    },
    ("float", "0.1 stored as float32"): pa.array([0.1], pa.float32()),
    ("float", "NaN, kept distinct"): settle(pa.array([NAN]), places=None, nan_is_null=False),
    **{
        ("float", f"{value} rounded to {places} places"): settle(
            pa.array([float(value)]), places=places, nan_is_null=True
        )
        for value, places in (("2.675", 2), ("0.5", 0), ("-0.4", 0), ("1e300", 15))
    },
    ("boolean", "false"): pa.array([False]),
    ("boolean", "true"): pa.array([True]),
    ("string", "(empty)"): pa.array([""]),
    ("string", "\u00e9 (U+00E9)"): pa.array(["\u00e9"]),
    ("string", "\u00e9 (U+0065 U+0301)"): pa.array(["e\u0301"]),
    ("binary", "(empty)"): pa.array([b""]),
    ("binary", "bytes 00 ff"): pa.array([b"\x00\xff"]),
    **{
        ("date", text): text_cast(text, pa.date32())
        for text in ("1970-01-01", "1969-12-31", "9999-12-31")
    },
    ("time", "00:00:00"): make([0], pa.time32("s")),
    ("time", "23:59:59.999999999"): make([86_400 * 10**9 - 1], pa.time64("ns")),
    **{
        ("timestamp", text): text_cast(text, arrow)
        for text, arrow in (
            ("1970-01-01 00:00:00", SECOND),
            ("1969-12-31 23:59:59.999999999", pa.timestamp("ns")),
            ("2026-12-23 09:30:00.123456", pa.timestamp("us")),
            ("9999-12-31 23:59:59", SECOND),
        )
    },
    ("timestamp_aware", "2026-12-23 09:30:00 UTC"): text_cast(
        "2026-12-23 09:30:00Z", pa.timestamp("s", "UTC")
    ),
    ("timestamp_aware", "2026-12-23 10:30:00 Europe/Paris"): text_cast(
        "2026-12-23 10:30:00+01:00", pa.timestamp("s", "Europe/Paris")
    ),
    ("duration", "0"): make([0], pa.duration("s")),
    ("duration", "-1 millisecond"): make([-1], pa.duration("ms")),
    ("duration", "1 day"): make([86_400], pa.duration("s")),
    **{("decimal", text): pa.array([Decimal(text)]) for text in ("0.00", "1.10", "100", "-0.05")},
}


def published(heading: str) -> list[list[str]]:
    """Return the cells of the table rows under a heading, without the code marks."""
    section = SPEC.read_text(encoding="utf-8").split(f"\n### {heading}\n")[1].split("\n#")[0]
    rows = re.findall(r"^\| (.*) \|$", section, flags=re.MULTILINE)
    return [[part.strip().strip("`") for part in row.split("|")] for row in rows]


def test_the_value_bytes_are_the_published_vectors() -> None:
    rows = [row for row in published("Value bytes") if row[2].isdigit()]
    assert len(rows) == len(VECTORS)
    assert {(logical, value) for logical, value, *_ in rows} == set(VECTORS)
    for logical, value, tag, length, content in rows:
        head = struct.pack("<I", 1) + b"x" + struct.pack("<BI", int(tag), int(length))
        assert encode("x", VECTORS[logical, value]).to_pylist() == [head + bytes.fromhex(content)]


def test_the_cells_are_those_of_the_published_table() -> None:
    table = {
        "id": encode("id", pa.array([1, 2, 2])),
        "name": encode("name", pa.array(["ann", "bob", None])),
    }
    cells = re.findall(
        r"Cell `(\w+)` of row (\d)`? \| (\w+)", "\n".join(map(" | ".join, published("A table")))
    )
    assert len(cells) == 3
    for name, row, content in cells:
        assert table[name][int(row) - 1].as_py() == bytes.fromhex(content)


# --- Against the reference ----------------------------------------------------------------------


def check(array: pa.Array, stored: Sequence[object]) -> None:
    logical = logical_type("prix \u20ac", array.type)
    cells = encode("prix \u20ac", array)
    assert cells.type == pa.large_binary()
    assert cells.null_count == 0
    assert cells.to_pylist() == [
        reference_cell("prix \u20ac", logical, meaning(value, array.type)) for value in stored
    ]


def test_every_logical_type_is_tried() -> None:
    assert {logical_type("x", arrow) for arrow in CASES} == set(LogicalType)


@pytest.mark.parametrize("arrow", CASES, ids=str)
def test_the_edge_values_are_encoded_as_the_reference_does(arrow: pa.DataType) -> None:
    edges, _ = CASES[arrow]
    stored = [None, *edges, None, *edges]
    array = make(stored, arrow)
    # Whole, empty, and slices with and without a null, at offsets within and beyond a byte.
    for part in (slice(None), slice(0), slice(3, 3), slice(1, len(edges) + 1), slice(2, -1)):
        check(array[part], stored[part])
    check(make([None, None], arrow), [None, None])
    check(make([], arrow), [])


@pytest.mark.parametrize("arrow", CASES, ids=str)
@given(data=st.data())
def test_any_value_is_encoded_as_the_reference_does(
    arrow: pa.DataType, data: st.DataObject
) -> None:
    _, strategy = CASES[arrow]
    stored = data.draw(st.lists(st.none() | strategy, max_size=20))
    start = data.draw(st.integers(0, len(stored)))
    check(make(stored, arrow)[start:], stored[start:])


@pytest.mark.parametrize(
    ("value", "types"),
    [
        *((value, [*INTEGERS, *UNSIGNED]) for value in (0, 100, 127)),
        *((value, INTEGERS) for value in (-1, -128)),
        *((value, FLOATS) for value in (0.0, -0.0, 1.5, -65504.0, 2.0**-24, INF, -INF, NAN)),
        ("\u00e9t\u00e9", STRINGS),
        (b"\x00\x01\xff", [*BINARIES, pa.binary(3)]),
        (-3, DATES),
        (7 * 10**9, TIMES),
        *((-7 * 10**9, types) for types in (TIMESTAMPS, AWARE, DURATIONS)),
        (Decimal(1100), DECIMALS),
    ],
)
def test_the_storage_type_makes_no_difference(value: object, types: list[pa.DataType]) -> None:
    arrays = [make([stored_as(value, arrow)], arrow) for arrow in types]
    assert len({encode("x", array)[0].as_py() for array in arrays}) == 1


# --- Floats -------------------------------------------------------------------------------------


@pytest.mark.parametrize("arrow", [pa.float16(), pa.float32(), pa.float64()], ids=str)
@pytest.mark.parametrize("nan_is_null", [True, False])
def test_a_nan_is_missing_only_when_asked(arrow: pa.DataType, *, nan_is_null: bool) -> None:
    for places in (None, 2):
        settled = settle(make([1.5, NAN, None], arrow), places=places, nan_is_null=nan_is_null)
        assert settled.type == pa.float64()
        assert settled.null_count == (2 if nan_is_null else 1)
        check(settled, [1.5, None if nan_is_null else NAN, None])


@pytest.mark.parametrize("nan_is_null", [True, False])
def test_an_array_of_another_type_is_settled_as_it_is(*, nan_is_null: bool) -> None:
    for array in (pa.array([1, None]), pa.array([Decimal("2.675")]), pa.array(["NaN"])):
        assert settle(array, places=2, nan_is_null=nan_is_null) is array


@pytest.mark.parametrize(
    ("counts", "stored", "arrow"),
    [
        ([0x7E00, 0xFE00, 0x7C01, 0x7FFF], pa.uint16(), pa.float16()),
        ([0x7FC00000, 0xFFC00000, 0x7F800001, 0x7FFFFFFF], pa.uint32(), pa.float32()),
        ([0x7FF8 << 48, 0xFFF8 << 48, (0x7FF0 << 48) + 1, 2**63 - 1], pa.uint64(), pa.float64()),
    ],
    ids=str,
)
def test_every_nan_is_one_value(counts: list[int], stored: pa.DataType, arrow: pa.DataType) -> None:
    array = pa.array(counts, stored).view(arrow)
    check(array, [NAN] * len(counts))
    for places in (None, 3):
        check(settle(array, places=places, nan_is_null=False), [NAN] * len(counts))
        assert settle(array, places=places, nan_is_null=True).null_count == len(counts)


ROUNDED = [
    *(0.5, 1.5, 2.5, -0.5, -0.4, 0.49999999999999994, 2.675, 1.005, 123456789.125, 5e-324),
    *(4503599627370497.5, 9007199254740993.0, 1e22, 1e293, 1e300, 1.7e308, 0.0, -0.0, INF, NAN),
]


def check_rounding(values: list[float], places: int) -> None:
    settled = settle(pa.array([*values, None], pa.float64()), places=places, nan_is_null=False)
    check(settled, [*(reference_round(value, places) for value in values), None])


@pytest.mark.parametrize("places", range(16))
def test_rounding_is_that_of_the_reference(places: int) -> None:
    check_rounding([*ROUNDED, *(-value for value in ROUNDED)], places)


@given(st.lists(st.floats() | st.floats(-1e6, 1e6), max_size=20), st.integers(0, 15))
def test_any_float_is_rounded_as_the_reference_does(values: list[float], places: int) -> None:
    check_rounding(values, places)


# --- Cells never collide ------------------------------------------------------------------------


def test_different_cells_never_share_their_bytes() -> None:
    cells = [
        *(("a", make([1], arrow)) for arrow in (pa.int64(), pa.date32(), pa.time64("ns"))),
        *(("a", make([1], arrow)) for arrow in (SECOND, pa.timestamp("s", "UTC"))),
        *(("a", array) for array in (make([1], pa.duration("s")), pa.array([Decimal(1)]))),
        *(("a", pa.array([value])) for value in (1.0, True, "1", b"1", "", b"", None, "bc", "1E0")),
        *((name, pa.array([value])) for name, value in (("ab", "c"), ("abc", ""), ("", "abc"))),
        *((name, pa.array([None])) for name in ("", "ab", "\0")),
    ]
    assert len({encode(name, array)[0].as_py() for name, array in cells}) == len(cells)


@given(st.tuples(st.text(), st.none() | st.text()), st.tuples(st.text(), st.none() | st.text()))
def test_two_cells_are_equal_only_with_the_same_name_and_value(
    one: tuple[str, str | None], other: tuple[str, str | None]
) -> None:
    first, second = (encode(name, pa.array([value], pa.string())) for name, value in (one, other))
    assert first.equals(second) == (one == other)


# --- Refusals -----------------------------------------------------------------------------------


def huge(arrow: pa.DataType, validity: bytes | None) -> pa.Array:
    """Return one value of 4 GiB by its offsets alone: there is a single byte behind it."""
    offsets = pa.py_buffer(struct.pack("<3q", 0, 2**32, 1))
    buffers = [validity and pa.py_buffer(validity), offsets, pa.py_buffer(b"x")]
    # pyarrow compares the last offset with the size of the data, so the value cannot be the last.
    return pa.Array.from_buffers(arrow, 2, buffers)[:1]


@pytest.mark.parametrize("arrow", [pa.large_string(), pa.large_binary()], ids=str)
def test_a_value_of_4_gib_is_refused_before_it_is_read(arrow: pa.DataType) -> None:
    with pytest.raises(UnsupportedDataError, match=r'"notes".* 4 GiB'):
        encode("notes", huge(arrow, None))


@pytest.mark.parametrize("count", [2**63 // 1000 + 1, -(2**63 // 1000) - 1, 2**63 - 1])
def test_a_time_too_large_for_nanoseconds_is_refused_and_not_shown(count: int) -> None:
    with pytest.raises(UnsupportedDataError) as caught:
        encode("opens", make([0, count], pa.time64("us")))
    assert '"opens"' in str(caught.value)
    assert "time64[us]" in str(caught.value)
    assert str(abs(count)) not in str(caught.value)
    # pyarrow's own error must not be printed with ours.
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__


def test_what_is_stored_under_a_null_does_not_matter() -> None:
    missing = [reference_cell("x", LogicalType.NULL, None)]
    for arrow in (pa.large_string(), pa.large_binary()):
        assert encode("x", huge(arrow, b"\x02")).to_pylist() == missing
    counts = pa.py_buffer(struct.pack("<q", 2**63 - 1))
    for arrow in CASES:
        if pa.types.is_temporal(arrow) or pa.types.is_integer(arrow):
            array = pa.Array.from_buffers(arrow, 1, [pa.py_buffer(b"\x00"), counts])
            assert encode("x", array).to_pylist() == missing


def test_an_unsupported_type_is_refused() -> None:
    with pytest.raises(UnsupportedDataError, match='"tags"'):
        encode("tags", pa.array([[1]]))
