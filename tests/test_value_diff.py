"""The value diff: which values changed, what a tolerance lets pass, and the largest moves."""

from __future__ import annotations

import math
from dataclasses import FrozenInstanceError
from datetime import UTC, datetime
from decimal import Decimal
from fractions import Fraction
from typing import TYPE_CHECKING, Any, NamedTuple

import pyarrow as pa
import pytest
from hypothesis import given
from hypothesis import strategies as st

import strategies
from icecrown import (
    ColumnChange,
    FindingKind,
    Move,
    OptionError,
    TableDiff,
    Tolerance,
    diff,
    freeze,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

NAN, INF = float("nan"), float("inf")
MAX_UINT64 = 2**64 - 1


@pytest.fixture(autouse=True)
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    return tmp_path


def table(values: Sequence[object] | pa.Array, arrow: pa.DataType | None = None) -> pa.Table:
    """Return a table with a key and one column `x`."""
    return pa.table({"id": range(len(values)), "x": pa.array(values, arrow)})


def compare(before: pa.Table, after: pa.Table, **limits: Any) -> TableDiff:
    """Return the diff of two such tables, with a tolerance for `x` if one is given."""
    return diff(before, after, key="id", tolerances={"x": Tolerance(**limits)} if limits else None)


def changed_ids(found: TableDiff) -> list[int]:
    assert found.changed is not None
    ids: list[int] = found.changed["id"].to_pylist()
    return ids


def sizes(found: TableDiff) -> list[float | None]:
    (change,) = found.columns
    return [move.size for move in change.moves]


# --- What a diff says of values -----------------------------------------------------------------


def test_what_changed_in_each_column() -> None:
    before = pa.table(
        {
            "status": ["new", "paid", "new"],
            "same": [1, 2, 3],
            "region": ["a", "a", "b"],
            "id": [1, 2, 1],
            "amount": [1.0, 2.0, 3.0],
        }
    )
    after = pa.table(
        {
            "region": ["b", "a", "a"],
            "id": [1, 2, 1],
            "amount": [7.5, 2.25, 1.0],
            "status": ["lost", "paid", "new"],
            "same": [3, 2, 1],
        }
    )
    found = diff(before, after, key=["region", "id"])
    assert not found
    assert (found.rows_changed, found.rows_within_tolerance) == (2, 0)
    status, amount = found.columns
    assert (status.column, status.count) == ("status", 1)
    assert (amount.column, amount.count) == ("amount", 2)
    largest, smallest = amount.moves
    assert [scalar.as_py() for scalar in largest.key] == ["b", 1]
    assert (largest.before.as_py(), largest.after.as_py(), largest.size) == (3.0, 7.5, 4.5)
    assert [scalar.as_py() for scalar in smallest.key] == ["a", 2]
    assert (smallest.before.as_py(), smallest.after.as_py(), smallest.size) == (2.0, 2.25, 0.25)
    (move,) = status.moves
    assert (move.before.as_py(), move.after.as_py(), move.size) == ("new", "lost", None)
    assert str(found) == (
        "diff: different. 2 rows changed. 3 rows before, 3 rows after.\n"
        "  changed amount: 2 rows, largest move 4.5\n"
        "  changed status: 1 row\n"
        "  warning: the columns are in another order"
    )


def test_without_a_changed_value_there_is_no_column() -> None:
    same = table([1.0, 2.0])
    for found in (compare(same, same), compare(same, same[:1]), compare(same[:0], same)):
        assert found.columns == ()
        assert found.rows_within_tolerance == 0
    without_key = diff(same, table([1.0, 3.0]))
    assert (without_key.columns, without_key.rows_within_tolerance) == ((), None)
    uncompared = diff(same, same.drop_columns(["id"]), key="id")
    assert (uncompared.columns, uncompared.rows_within_tolerance) == ((), None)


def test_the_largest_moves_come_first() -> None:
    steps = [1, 5, None, 2, 5, 3, 4, 6, 7, 8, 9, 10]
    after = [None if step is None else step + 100 for step in steps]
    (change,) = compare(table([100] * 12), table(after)).columns
    assert change.count == 12
    assert [move.size for move in change.moves] == [10, 9, 8, 7, 6, 5, 5, 4, 3, 2]
    # Of one size, in the order of the rows; without a size, last.
    assert [move.key[0].as_py() for move in change.moves][5:7] == [1, 4]
    few = compare(table([100] * 4), table([None, 101, None, 102])).columns[0].moves
    assert [move.key[0].as_py() for move in few] == [3, 1, 0, 2]


def test_the_report_names_the_columns_that_changed_most() -> None:
    names = [f"c{place:02}" for place in range(12)]
    before = pa.table({"id": [0, 1, 2]} | {name: ["a", "a", "a"] for name in names})
    after = pa.table(
        {"id": [0, 1, 2]}
        | {name: ["b", "b" if name > "c08" else "a", "a"] for name in names}
        | {"c11": ["b", "b", "b"]}
    )
    found = diff(before, after, key="id")
    assert [change.column for change in found.columns] == names
    assert str(found).split("\n")[1:] == [
        "  changed c11: 3 rows",
        "  changed c09: 2 rows",
        "  changed c10: 2 rows",
        *(f"  changed c0{place}: 1 row" for place in range(7)),
        "  and 2 more",
    ]


def test_the_unit_of_a_move_between_timestamps() -> None:
    before = table([0, 0], pa.timestamp("s"))
    found = compare(before, table([1_500, 0], pa.timestamp("ms")))
    assert sizes(found) == [1.5]
    assert "  changed x: 1 row, largest move 1.5 s" in str(found).split("\n")
    found = compare(table([0.0]), table([1234567.0]))
    assert "largest move 1.23457e+06" in str(found)


def test_a_hostile_column_name_stays_on_its_line() -> None:
    name = "a\ndiff: equal.\x1b[31m{0.kind}" + "x" * 1000
    before, after = (pa.table({"id": [1], name: [value]}) for value in (1, 2))
    text = str(diff(before, after, key="id"))
    assert len(text.split("\n")) == 2
    assert "\x1b" not in text
    assert text.endswith("1 row, largest move 1")
    assert len(text) < 500


def test_neither_the_text_nor_a_repr_holds_a_value() -> None:
    before = pa.table({"id": ["secret-1"], "s": ["secret-2"], "n": [98765]})
    after = pa.table({"id": ["secret-1"], "s": ["secret-3"], "n": [98767]})
    found = diff(before, after, key="id")
    texts = [str(found), repr(found), repr(found.columns)]
    texts += [repr(move) for change in found.columns for move in change.moves]
    assert len(texts) == 5
    for text in texts:
        assert "secret" not in text
        assert "9876" not in text


def test_a_change_cannot_be_changed() -> None:
    change: Any = compare(table([1]), table([2])).columns[0]
    assert isinstance(change, ColumnChange)
    assert isinstance(change.moves[0], Move)
    for one, field in ((change, "count"), (change.moves[0], "size"), (Tolerance(), "absolute")):
        with pytest.raises(FrozenInstanceError):
            setattr(one, field, 5)


@pytest.mark.parametrize("arrow", [one for one in strategies.VALUES if one != pa.null()], ids=str)
def test_a_changed_value_of_each_type(arrow: pa.DataType) -> None:
    first, last = strategies.VALUES[arrow][0], strategies.VALUES[arrow][-1]
    before = table([first, first, None, None], arrow)
    after = table([first, last, first, None], arrow)
    found = diff(before, after, key="id", nan_is_null=False)
    assert changed_ids(found) == [1, 2]
    for move, values in zip(found.columns[0].moves, ((first, last), (None, first)), strict=True):
        cells = pa.array(values, arrow)
        assert (str(move.before), str(move.after)) == (str(cells[0]), str(cells[1]))


@pytest.mark.parametrize("arrow", [pa.string(), pa.string_view(), pa.binary_view()], ids=str)
def test_values_with_small_offsets_and_in_an_encoding(arrow: pa.DataType) -> None:
    before = pa.table({"id": [1, 2], "x": pa.array([b"a", b"b"], pa.binary()).cast(arrow)})
    after = before[1:].set_column(1, "x", pa.array([b"c"], pa.binary()).cast(arrow))
    (change,) = diff(before, after, key="id").columns
    assert (change.count, str(change.moves[0].after)) == (1, str(after["x"][0]))
    plain = table(["a", "b"])
    encoded = plain.set_column(1, "x", pa.array(["a", "c"]).dictionary_encode())
    assert changed_ids(compare(plain, encoded)) == [1]


# --- Tolerances ---------------------------------------------------------------------------------


def test_a_row_within_the_tolerance_is_not_changed() -> None:
    before, after = table([1.0, 2.0, 3.0]), table([1.0, 2.005, 3.5])
    found = compare(before, after, absolute=0.01)
    assert not found
    assert (found.rows_changed, found.rows_within_tolerance) == (1, 1)
    assert changed_ids(found) == [2]
    assert (found.columns[0].count, sizes(found)) == (1, [0.5])
    assert str(found) == (
        "diff: different. 1 row changed. 3 rows before, 3 rows after.\n"
        "  changed x: 1 row, largest move 0.5\n"
        "  within tolerance: 1 row"
    )


def test_a_diff_within_the_tolerances_is_equal() -> None:
    found = compare(table([1.0, 2.0]), table([1.005, 2.005]), absolute=0.01)
    assert found
    assert found.columns == ()
    assert str(found) == "diff: equal. 2 rows.\n  within tolerance: 2 rows"


def test_a_row_changes_when_any_of_its_columns_does() -> None:
    before = pa.table({"id": [1, 2, 3], "a": [1.0, 1.0, 1.0], "b": [1, 1, 1], "c": ["x"] * 3})
    after = pa.table({"id": [1, 2, 3], "a": [1.1, 1.1, 1.1], "b": [1, 9, 2], "c": ["x", "x", "y"]})
    limits = {"a": Tolerance(absolute=0.5), "b": Tolerance(absolute=1)}
    found = diff(before, after, key="id", tolerances=limits)
    assert (changed_ids(found), found.rows_within_tolerance) == ([2, 3], 1)
    assert [(one.column, one.count) for one in found.columns] == [("b", 1), ("c", 1)]


def test_either_tolerance_is_enough() -> None:
    before, after = table([100, 100, 100, 1]), table([104, 110, 111, 6])
    assert changed_ids(compare(before, after, absolute=5)) == [1, 2]
    assert changed_ids(compare(before, after, relative=0.1)) == [2, 3]
    assert changed_ids(compare(before, after, absolute=5, relative=0.1)) == [2]


@pytest.mark.parametrize("arrow", [pa.float64(), pa.int64(), pa.decimal128(21, 2)], ids=str)
def test_the_relative_tolerance_is_one_of_the_value_before(arrow: pa.DataType) -> None:
    small, large = (table(pa.array(values).cast(arrow)) for values in ([-100, 0, 0], [-150, 0, 1]))
    assert changed_ids(compare(small, large, relative=0.4)) == [0, 2]
    assert changed_ids(compare(large, small, relative=0.4)) == [2]
    assert changed_ids(compare(large, small, relative=1)) == []


def test_integers_are_compared_exactly() -> None:
    big = 2**53
    before = table([big, MAX_UINT64, 0, 0], pa.uint64())
    after = table([big + 2, MAX_UINT64 - 1, MAX_UINT64, 1], pa.uint64())
    assert changed_ids(compare(before, after, absolute=1)) == [0, 2]
    assert sizes(compare(before, after)) == [float(MAX_UINT64), 2, 1, 1]
    signed = table([-(2**63)], pa.int64())
    assert compare(signed, table([MAX_UINT64], pa.uint64()), absolute=MAX_UINT64 + 2**63)
    assert not compare(signed, table([MAX_UINT64], pa.uint64()), absolute=MAX_UINT64 + 2**63 - 1)


def test_decimals_are_compared_exactly() -> None:
    before = table([Decimal("0.10"), Decimal("1.00")], pa.decimal128(5, 2))
    after = table([Decimal("0.20001"), Decimal("1.10000")], pa.decimal256(70, 5))
    # A float is the number that it is written as, so 0.1 lets a tenth pass.
    for tenth in (0.1, Decimal("0.1")):
        assert changed_ids(compare(before, after, absolute=tenth)) == [0]
        assert changed_ids(compare(before, after, relative=tenth)) == [0]
    # The float 0.3 is a little less than three tenths, and the float 0.1 a little more than one
    # tenth.
    assert compare(table([Decimal("1.0")]), table([Decimal("1.3")]), absolute=0.3)
    wide = 10**75
    before = table([Decimal(wide)], pa.decimal256(76, 0))
    after = table([Decimal(wide + 1)], pa.decimal256(76, 0))
    assert compare(before, after, absolute=1)
    assert not compare(before, after, absolute=Decimal("0.9999999999999999999999999999999999999"))
    assert compare(before, after, relative=Decimal("1e-75"))
    assert not compare(before, after, relative=Decimal("9.99999999e-76"))


def test_the_tolerance_of_a_timestamp_is_in_seconds() -> None:
    far = 2**62
    before = table([0, far, -1], pa.timestamp("ns"))
    after = table([1_500_000_000, far + 1, 0], pa.timestamp("ns"))
    assert changed_ids(compare(before, after, absolute=1.5)) == []
    assert changed_ids(compare(before, after, absolute=Decimal("1e-9"))) == [0]
    assert changed_ids(compare(before, after, absolute=Decimal("0.9e-9"))) == [0, 1, 2]
    assert sizes(compare(before, after)) == [1.5, 1e-9, 1e-9]
    # Too far from 1970 to count in nanoseconds.
    years = table([2**60], pa.timestamp("s", "UTC"))
    assert compare(years, table([2**60 + 5], pa.timestamp("s", "Asia/Tokyo")), absolute=5)
    assert not compare(years, table([2**60 + 5], pa.timestamp("s", "UTC")), absolute=4.999)


def test_what_never_passes_a_tolerance() -> None:
    everything: dict[str, Any] = {"absolute": Decimal("1e999"), "relative": 10**400}
    values = [1.0, None, 1.0, NAN, 1.0, INF, INF, -INF]
    others = [None, 1.0, NAN, 1.0, INF, 1.0, -INF, INF]
    tolerances = {"x": Tolerance(**everything)}
    before, after = table(values), table(others)
    for nan_is_null in (True, False):
        found = diff(before, after, key="id", tolerances=tolerances, nan_is_null=nan_is_null)
        assert changed_ids(found) == list(range(8))
        assert sizes(found) == [INF] * 4 + [None] * 4
    same = table([None, NAN, INF, -INF, 0.0])
    assert compare(same, table([None, NAN, INF, -INF, -0.0]))
    found = diff(
        table([NAN]),
        table([None], pa.float64()),
        key="id",
        tolerances=tolerances,
        nan_is_null=False,
    )
    assert changed_ids(found) == [0]
    assert compare(table([NAN]), table([None], pa.float64()))
    for arrow in (pa.int64(), pa.decimal128(5, 2)):
        found = compare(table([1, None], arrow), table([None, 1], arrow), **everything)
        assert (changed_ids(found), sizes(found)) == ([0, 1], [None, None])
        assert compare(table([1, -99], arrow), table([99, 99], arrow), **everything)


def test_limits_beyond_every_number() -> None:
    huge, tiny = Decimal("9e999999999999999999"), Decimal("1e-999999999999999999")
    before = table([Decimal(10)], pa.decimal128(5, 2))
    after = table([Decimal(11)], pa.decimal128(5, 2))
    assert compare(before, after, relative=huge)
    assert compare(before, after, absolute=huge)
    assert not compare(before, after, relative=tiny, absolute=tiny)
    assert compare(table([1.0]), table([2.0]), relative=huge)
    assert not compare(table([0.0]), table([2.0]), relative=huge)


def test_a_value_matches_when_it_is_rounded_or_within_the_tolerance() -> None:
    before = table([1.04, 1.04, 1.04, 1.04])
    after = table([0.96, 1.06, 1.20, 1.30])
    options: dict[str, Any] = {"key": "id", "rounding": {"x": 1}}
    # Rounding makes 0.96 a 1.0, and takes 1.06 away from it, to 1.1.
    assert changed_ids(diff(before, after, **options)) == [1, 2, 3]
    found = diff(before, after, tolerances={"x": Tolerance(absolute=0.03)}, **options)
    assert (changed_ids(found), found.rows_within_tolerance) == ([2, 3], 1)
    # The unrounded values count: 1.0 and 1.2 are further apart than 1.04 and 1.20.
    found = diff(before, after, tolerances={"x": Tolerance(absolute=0.17)}, **options)
    assert changed_ids(found) == [3]
    assert sizes(found) == [pytest.approx(0.26)]
    soul = freeze(before, "rounded", rounding={"x": 1}, frozen_copy=True)
    assert found == diff(soul, after, key="id", tolerances={"x": Tolerance(absolute=0.17)})


# --- The option ---------------------------------------------------------------------------------


@pytest.mark.parametrize("option", ["absolute", "relative"])
@pytest.mark.parametrize(
    ("given_limit", "said"),
    [
        (-1, "is negative"),
        (-0.5, "is negative"),
        (Decimal("-0.1"), "is negative"),
        (NAN, "is not finite"),
        (INF, "is not finite"),
        (Decimal("sNaN"), "is not finite"),
        (True, "is a bool,"),
        ("0.1", "is a str,"),
        (None, "is a NoneType,"),
    ],
    ids=str,
)
def test_an_invalid_tolerance(option: str, given_limit: Any, said: str) -> None:
    with pytest.raises(OptionError, match=f"The {option} tolerance {said}"):
        Tolerance(**{option: given_limit})


@pytest.mark.parametrize(
    ("given_option", "key", "said"),
    [
        ([("x", Tolerance())], "id", "is a list, which is not a mapping"),
        ({"x": 0.1}, "id", "'x' is a float, which is not a Tolerance"),
        ({"x": Tolerance()}, None, "without a key"),
        ({"id": Tolerance()}, "id", "names the key column 'id'"),
        ({"b": Tolerance()}, ["a", "b"], "names the key column 'b'"),
    ],
    ids=["list", "number", "keyless", "key", "composite"],
)
def test_invalid_tolerances_are_refused_before_a_source_is_read(
    given_option: Any, key: Any, said: str
) -> None:
    with pytest.raises(OptionError, match=said):
        diff("gone.parquet", "gone.parquet", key=key, tolerances=given_option)


def test_no_tolerances_need_no_key() -> None:
    assert diff(table([1]), table([1]), tolerances={})


def test_a_tolerance_for_a_column_that_neither_side_has() -> None:
    with pytest.raises(OptionError, match="tolerances names the column 'gone', which neither"):
        diff(table([1]), table([1]), key="id", tolerances={"gone": Tolerance()})


@pytest.mark.parametrize(
    "arrow",
    [pa.string(), pa.bool_(), pa.date32(), pa.time32("s"), pa.duration("s")],
    ids=str,
)
def test_a_type_that_can_have_no_tolerance(arrow: pa.DataType) -> None:
    side = table([None], arrow)
    with pytest.raises(OptionError, match="and only an integer, a float, a decimal or a timestamp"):
        compare(side, side, absolute=1)


@pytest.mark.parametrize("zone", [None, "UTC"])
def test_a_timestamp_has_no_relative_tolerance(zone: str | None) -> None:
    side = table([datetime(2026, 12, 31, tzinfo=UTC if zone else None)], pa.timestamp("s", zone))
    with pytest.raises(OptionError, match="'x' a relative tolerance"):
        compare(side, side, relative=0.1)
    assert compare(side, side, absolute=1, relative=0)


def test_a_column_without_a_value_may_have_a_tolerance() -> None:
    empty = pa.table({"id": [1, 2], "x": pa.nulls(2)})
    assert compare(empty, empty, absolute=1, relative=0.1)


def test_a_tolerant_column_that_differs_is_a_finding() -> None:
    number, text = table([1, 2]), table(["1", "2"])
    tolerances = {"x": Tolerance(relative=0.5)}
    retyped = [FindingKind.RETYPED]
    for before, after, kinds in (
        (number, text, retyped),
        (text, number, retyped),
        (number, table([1, 2], pa.timestamp("s")), retyped),
        (number, number.drop_columns(["x"]), [FindingKind.REMOVED]),
        (number.drop_columns(["x"]), number, [FindingKind.ADDED]),
    ):
        found = diff(before, after, key="id", tolerances=tolerances)
        assert [one.kind for one in found.findings] == kinds
        assert (found.rows_changed, found.columns) == (0, ())
    schema = pa.schema([("x", pa.int64())])
    unfit = table(["1", "b"])
    for sides in ((number, unfit), (unfit, unfit)):
        found = diff(*sides, key="id", tolerances=tolerances, schema=schema)
        assert [one.kind for one in found.findings] == [FindingKind.UNFIT]


# --- Properties ---------------------------------------------------------------------------------


class Kind(NamedTuple):
    """A type of a column: its values, its Arrow types, and the limits of a tolerance to try."""

    values: st.SearchStrategy[Any]
    types: tuple[pa.DataType, ...]
    limits: st.SearchStrategy[Any]
    relative: bool = True


def scaled(places: int) -> st.SearchStrategy[Decimal]:
    return st.integers(-300, 300).map(lambda count: Decimal(count).scaleb(-places))


# The distance of two eighths is exact as a float, and none of these limits is a multiple of an
# eighth or makes one of such a value, so no move lies on a limit.
KINDS = {
    "float": Kind(
        st.integers(-40, 40).map(lambda count: count / 8) | st.sampled_from([NAN, INF, -INF]),
        (pa.float64(), pa.float32()),
        st.sampled_from([0, 0.3001, 1.1001, Decimal("2.7001")]),
    ),
    "integer": Kind(
        st.integers(0, 40) | st.integers(2**62, 2**62 + 40),
        (pa.int64(), pa.uint64()),
        st.sampled_from([0, 1, 7, 0.5, Decimal("0.1"), 2**62]),
    ),
    "decimal": Kind(
        scaled(2) | scaled(0),
        (pa.decimal128(9, 2), pa.decimal256(60, 5)),
        st.sampled_from([0, 0.1, 1, Decimal("0.05"), Decimal("0.333")]),
    ),
    "timestamp": Kind(
        st.integers(-90, 90).map(lambda tenths: tenths * 100),
        (pa.timestamp("ms"), pa.timestamp("us")),
        st.sampled_from([0, 0.1, 0.25, 3]),
        relative=False,
    ),
}


def naive(before: object, after: object, tolerance: Tolerance, *, nan_is_null: bool) -> bool:
    """Return whether one value changed into another."""
    old, new = (
        None if nan_is_null and isinstance(value, float) and math.isnan(value) else value
        for value in (before, after)
    )
    if old is None or new is None:
        return old is not new
    assert isinstance(old, (int, float, Decimal))
    assert isinstance(new, (int, float, Decimal))
    if not (math.isfinite(old) and math.isfinite(new)):
        return str(old) != str(new)
    move = abs(Fraction(new) - Fraction(old))
    absolute, relative = (
        Fraction(str(limit)) for limit in (tolerance.absolute, tolerance.relative)
    )
    return not (move <= absolute or move <= relative * abs(Fraction(old)))


@pytest.mark.parametrize("name", KINDS)
@given(data=st.data())
def test_the_changed_values_agree_with_a_loop_over_the_cells(
    name: str, data: st.DataObject
) -> None:
    kind = KINDS[name]
    cells = st.lists(st.tuples(*[st.none() | kind.values] * 2), max_size=16)
    pairs = data.draw(cells)
    limits = Tolerance(
        absolute=data.draw(kind.limits),
        relative=data.draw(kind.limits) if kind.relative else 0,
    )
    nan_is_null = data.draw(st.booleans())
    sides = []
    for place in range(2):
        arrow = data.draw(st.sampled_from(kind.types))
        values = [pair[place] for pair in pairs]
        if pa.types.is_timestamp(arrow) and arrow.unit == "us":
            values = [None if value is None else value * 1000 for value in values]
        cuts = data.draw(st.lists(st.integers(0, len(pairs)), max_size=3))
        column = strategies.chunked(values, arrow, cuts)
        sides.append(pa.table({"id": pa.array(range(len(pairs)), pa.int64()), "x": column}))
    order = data.draw(st.permutations(range(len(pairs))))
    after = sides[1].take(pa.array(order, pa.int64()))

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("icecrown._value_diff._BATCH_ROWS", data.draw(st.integers(1, 6)))
        found = diff(sides[0], after, key="id", tolerances={"x": limits}, nan_is_null=nan_is_null)

    if name == "timestamp":
        pairs = [
            tuple(None if one is None else Decimal(one).scaleb(-3) for one in pair)
            for pair in pairs
        ]
    expected = [
        row
        for row, (old, new) in enumerate(pairs)
        if naive(old, new, limits, nan_is_null=nan_is_null)
    ]
    assert changed_ids(found) == expected
    assert bool(found) is (not expected)
    if not expected:
        assert found.columns == ()
        return
    (change,) = found.columns
    assert change.count == len(expected)

    def size(row: int) -> float | None:
        old, new = pairs[row]
        if old is None or new is None or math.isnan(old) or math.isnan(new):
            return None
        if math.isinf(old) or math.isinf(new):
            return INF
        return float(abs(Fraction(new) - Fraction(old)))

    ranked = sorted(expected, key=lambda row: 1 if (far := size(row)) is None else -far)[:10]
    assert [(move.key[0].as_py(), move.size) for move in change.moves] == [
        (row, size(row)) for row in ranked
    ]
