"""The report model, the text of a value, and the console report."""

from __future__ import annotations

import subprocess
import sys
from dataclasses import FrozenInstanceError
from decimal import Decimal
from typing import TYPE_CHECKING, Any

import pyarrow as pa
import pytest
from hypothesis import given

import strategies
from icecrown import Tolerance, diff, diff_schema, freeze, verify
from icecrown._reports import as_console, as_json, as_markdown, report_of
from icecrown._reports._model import RowCounts
from icecrown._reports._values import shown, value_text

if TYPE_CHECKING:
    from pathlib import Path

    from icecrown import SchemaDiff, TableDiff, VerifyResult

BEFORE = pa.table({"id": [17, 42, 5], "amount": pa.array([10.0, 3.0, 1.0], pa.float32())})
AFTER = pa.table(
    {
        "id": [17, 42, 5, 1001],
        "amount": [14.5, 3.5, 1.0, 2.0],
        "discount": [1, 2, 3, 4],
        "region": ["a", "b", "c", "d"],
    }
)


@pytest.fixture(autouse=True)
def orders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Freeze the orders, in a folder of the test's own."""
    monkeypatch.chdir(tmp_path)
    freeze(BEFORE, "orders", frozen_copy=True)


def verified(after: pa.Table = AFTER, *, rows: bool = True) -> VerifyResult:
    """Return the result of a verification of the orders, with or without a comparison of rows."""
    options: dict[str, Any] = {"key": "id", "tolerances": {"amount": Tolerance(absolute=0.1)}}
    return verify(after, "orders", **(options if rows else {}))


def console(result: VerifyResult | TableDiff | SchemaDiff, *, values: bool = True) -> str:
    return as_console([report_of(result, "orders", passed=False)], values=values)


# --- The model ----------------------------------------------------------------------------------


def test_the_report_of_a_verification_with_rows() -> None:
    result = verified()
    assert result.diff is not None
    report = report_of(result, "orders", passed=False)
    assert (report.check, report.snapshot, report.outcome) == ("verify", "orders", "drift")
    assert report.counts == ("1 row added, 2 rows changed", "3 rows before, 4 rows after")
    assert report.rows == RowCounts(
        before=3, after=4, added=1, removed=0, changed=2, within_tolerance=0
    )
    assert (report.key, report.columns) == (("id",), result.diff.columns)
    assert report.added is result.diff.added
    assert report.removed is result.diff.removed
    assert report.changed is result.diff.changed
    assert report.findings == result.findings


def test_without_a_comparison_of_rows_only_their_number_is_known() -> None:
    report = report_of(verified(rows=False), "orders", passed=False)
    assert report.rows == RowCounts(before=3, after=4)
    assert (report.key, report.columns, report.added) == ((), (), None)
    assert report.counts == ("4 rows, 3 in the baseline",)


def test_the_report_of_a_match() -> None:
    report = report_of(verified(BEFORE), "orders", passed=True)
    assert (report.outcome, report.passed, report.counts) == ("match", True, ("3 rows",))


def test_the_report_of_a_diff() -> None:
    report = report_of(diff(BEFORE, AFTER, key="id"), None, passed=False)
    assert (report.check, report.snapshot, report.outcome) == ("diff", None, "different")
    assert report_of(diff(BEFORE, BEFORE), None, passed=True).outcome == "equal"


def test_the_report_of_a_schema_has_no_rows() -> None:
    report = report_of(diff_schema(BEFORE, AFTER), None, passed=True)
    assert (report.check, report.outcome, report.rows) == ("schema", "compatible", None)
    assert report.counts == ("2 warnings, 1 note",)
    equal = report_of(diff_schema(BEFORE, BEFORE), None, passed=True)
    assert (equal.outcome, equal.counts) == ("equal", ())
    assert report_of(diff_schema(AFTER, BEFORE), None, passed=False).outcome == "breaking"


def test_a_warning_fails_a_report_only_if_the_caller_says_so() -> None:
    found = diff_schema(BEFORE, AFTER)
    assert found
    assert not report_of(found, None, passed=False).passed


def test_the_repr_holds_no_value_and_no_key() -> None:
    before = pa.table({"id": ["secret-1", "secret-2"], "x": [98765, 1]})
    after = pa.table({"id": ["secret-1", "secret-3"], "x": [98764, 1]})
    text = repr(report_of(diff(before, after, key="id"), None, passed=False))
    assert "secret" not in text
    assert "9876" not in text


def test_a_report_cannot_be_changed() -> None:
    report: Any = report_of(diff(BEFORE, BEFORE), None, passed=True)
    with pytest.raises(FrozenInstanceError):
        report.passed = False


# --- The text of a value ------------------------------------------------------------------------


def counted_as(count: int, arrow: pa.DataType) -> pa.Scalar:
    """Return the value of a temporal type with this stored count."""
    narrow = pa.types.is_date32(arrow) or pa.types.is_time32(arrow)
    return pa.array([count], pa.int32() if narrow else pa.int64()).view(arrow)[0]


def not_utf8() -> pa.Scalar:
    return pa.array([b"a\xff"], pa.binary()).view(pa.string())[0]


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (pa.scalar(2**64 - 1, pa.uint64()), "18446744073709551615"),
        (pa.scalar(-5, pa.int8()), "-5"),
        (pa.scalar(value=True), "true"),
        (pa.scalar(10.0), "10.0"),
        (pa.scalar(0.1), "0.1"),
        (pa.scalar(0.1, pa.float32()), "0.10000000149011612"),
        (pa.scalar(2.0).cast(pa.float32()).cast(pa.float16()), "2.0"),
        (pa.scalar(float("nan")), "nan"),
        (pa.scalar(float("-inf")), "-inf"),
        (pa.scalar(Decimal("12.50"), pa.decimal128(5, 2)), "12.50"),
        (pa.scalar(Decimal(1200), pa.decimal128(5, -2)), "1.2E+3"),
        (pa.scalar(Decimal(12), pa.decimal256(50, 1)), "12.0"),
        (pa.scalar(b"\x00\xff", pa.binary()), "0x00ff"),
        (pa.scalar(b"", pa.large_binary()), "0x"),
        (pa.array([b"ab"], pa.binary_view())[0], "0x6162"),
        (pa.scalar(b"ab", pa.binary(2)), "0x6162"),
        (counted_as(20_000, pa.date32()), "2024-10-04"),
        (counted_as(86_400_000, pa.date64()), "1970-01-02"),
        (counted_as(3_000_000, pa.date32()), "10183-09-21"),
        (counted_as(1, pa.time32("ms")), "00:00:00.001"),
        (counted_as(1, pa.time64("ns")), "00:00:00.000000001"),
        (counted_as(-1, pa.timestamp("ns")), "1969-12-31 23:59:59.999999999"),
        (counted_as(0, pa.timestamp("s")), "1970-01-01 00:00:00"),
        (counted_as(1, pa.timestamp("ns", "Europe/Paris")), "1970-01-01 00:00:00.000000001Z"),
        (counted_as(0, pa.timestamp("s", "+05:30")), "1970-01-01 00:00:00Z"),
        # No database of time zones knows this one, so none was asked.
        (counted_as(0, pa.timestamp("us", "No/Where")), "1970-01-01 00:00:00.000000Z"),
        (counted_as(86_400, pa.time32("s")), "<value out of range: 86400>"),
        (counted_as(2**62, pa.timestamp("s")), f"<value out of range: {2**62}>"),
        (counted_as(2**62, pa.timestamp("s", "UTC")), f"<value out of range: {2**62}>"),
        (counted_as(-1500, pa.duration("ms")), "-1500 ms"),
    ],
    ids=lambda value: str(value.type) if isinstance(value, pa.Scalar) else value,
)
def test_the_text_of_a_value(value: pa.Scalar, text: str) -> None:
    assert value_text(value) == text
    assert shown(value) == text


@pytest.mark.parametrize(
    ("value", "text", "in_quotes"),
    [
        (pa.scalar(""), "", '""'),
        (pa.scalar("null"), "null", '"null"'),
        (pa.scalar("a", pa.large_string()), "a", '"a"'),
        (pa.array(["a"], pa.string_view())[0], "a", '"a"'),
        (pa.scalar('a"\n\x1b\u202e\u00e9'), 'a"\n\x1b\u202e\u00e9', r'"a\"\n\u001b\u202eé"'),
        (not_utf8(), r"a\xff", r'"a\\xff"'),
    ],
    ids=["empty", "null", "large", "view", "unprintable", "not UTF-8"],
)
def test_the_text_of_a_string(value: pa.Scalar, text: str, in_quotes: str) -> None:
    assert value_text(value) == text
    assert shown(value) == in_quotes


@pytest.mark.parametrize("arrow", [pa.int64(), pa.string(), pa.timestamp("ns", "UTC"), pa.null()])
def test_the_text_of_a_null(arrow: pa.DataType) -> None:
    null = pa.nulls(1, arrow)[0]
    assert value_text(null) is None
    assert shown(null) == "null"


def test_a_long_value_loses_its_middle() -> None:
    for value in (pa.scalar("a" * 1000 + "z"), pa.scalar(b"a" * 1000), pa.scalar("\x00" * 290)):
        text = shown(value)
        assert len(text) <= 300
        assert text.count("[...]") == 1
    assert shown(pa.scalar("a" * 1000 + "z")).endswith('az"')


WITHOUT_NUMPY = """
import sys

sys.modules["numpy"] = None
import pyarrow as pa

from icecrown._reports._values import value_text

print(value_text(pa.array([1.5]).cast(pa.float32()).cast(pa.float16())[0]))
"""


def test_a_half_float_needs_no_numpy() -> None:
    done = subprocess.run(
        [sys.executable, "-c", WITHOUT_NUMPY], capture_output=True, text=True, check=False
    )
    assert (done.returncode, done.stdout) == (0, "1.5\n"), done.stderr


@given(sample=strategies.samples())
def test_every_supported_value_has_a_text(sample: strategies.Sample) -> None:
    for column in sample.table.columns:
        for value in column:
            assert (value_text(value) is None) is not value.is_valid
            assert shown(value).isprintable()


# --- The console report -------------------------------------------------------------------------


def test_the_console_report_shows_the_largest_moves_and_the_keys() -> None:
    assert console(verified()) == (
        "orders: drift. 1 row added, 2 rows changed. 3 rows before, 4 rows after.\n"
        "  changed amount: 2 rows, largest move 4.5\n"
        "    id=17: 10.0 -> 14.5\n"
        "    id=42: 3.0 -> 3.5\n"
        "  rows added: id=1001\n"
        "  added: discount, region"
    )


def test_without_values_the_console_report_is_the_text_of_the_result() -> None:
    results: list[VerifyResult | TableDiff | SchemaDiff] = [
        verified(),
        verified(rows=False),
        verified(BEFORE),
        verified(AFTER.select(["id", "amount"])[:3]),
        diff(BEFORE, AFTER, key="id"),
        diff(BEFORE, AFTER),
        diff(BEFORE, BEFORE),
        diff_schema(BEFORE, AFTER),
        diff_schema(AFTER, BEFORE),
        diff_schema(BEFORE, BEFORE),
    ]
    for result in results:
        assert console(result, values=False) == str(result)


@given(before=strategies.samples(), after=strategies.samples())
def test_without_values_the_console_report_of_any_diff_is_its_text(
    before: strategies.Sample, after: strategies.Sample
) -> None:
    found = diff(before.table, after.table)
    assert console(found, values=False) == str(found)
    schema = diff_schema(before.table, after.table)
    assert console(schema, values=False) == str(schema)


def test_the_keys_of_several_columns() -> None:
    before = pa.table({"region": ["n", "n", "s"], "id": [1, 2, 1], "x": ["a", "z", "c"]})
    after = pa.table({"region": ["n", "w", "w"], "id": [1, 1, 2], "x": ["b", "", "c"]})
    assert console(diff(before, after, key=["region", "id"])) == (
        "diff: different. 2 rows added, 2 rows removed, 1 row changed. 3 rows before, 3 rows after."
        "\n  changed x: 1 row"
        '\n    region="n", id=1: "a" -> "b"'
        '\n  rows added: region="w", id=1; region="w", id=2'
        '\n  rows removed: region="n", id=2; region="s", id=1'
    )


def test_without_values_no_report_makes_a_text_of_one(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_: object) -> str:
        pytest.fail("a value was turned into text")

    for name in ("_json.value_text", "_values.value_text"):  # The text forms go through the second.
        monkeypatch.setattr(f"icecrown._reports.{name}", fail)
    report = report_of(verified(), "orders", passed=False)
    for form in (as_json, as_markdown):
        assert form([report], values=False)
    assert as_console([report], values=False)


def test_an_encoded_column_shows_its_values() -> None:
    before = pa.table({"id": [1], "x": pa.array(["a"]).dictionary_encode()})
    after = pa.table({"id": [1], "x": pa.RunEndEncodedArray.from_arrays([1], ["b"])})
    assert '    id=1: "a" -> "b"' in console(diff(before, after, key="id")).split("\n")


def test_the_console_report_is_bounded() -> None:
    names = [f"c{place}" for place in range(12)]
    before = pa.table({"id": range(40), **dict.fromkeys(names, [0] * 40)})
    after = pa.table({"id": range(20, 60), **dict.fromkeys(names, [1] * 40)})
    lines = console(diff(before, after, key="id")).split("\n")
    assert lines[1:5] == [
        "  changed c0: 20 rows, largest move 1",
        "    id=20: 0 -> 1",
        "    id=21: 0 -> 1",
        "    id=22: 0 -> 1",
    ]
    assert lines[41:] == [
        "  and 2 more",
        f"  rows added: {', '.join(f'id={place}' for place in range(40, 50))}, and 10 more",
        f"  rows removed: {', '.join(f'id={place}' for place in range(10))}, and 10 more",
    ]


def test_without_a_key_there_is_nothing_more_to_show() -> None:
    found = diff(BEFORE, AFTER)
    assert console(found) == str(found)


def test_a_hostile_value_stays_on_its_line() -> None:
    before = pa.table({"i\nd": ["a\nb"], "x": ["\x1b[31m"]})
    after = pa.table({"i\nd": ["a\nb"], "x": ["\u2028\r"]})
    lines = console(diff(before, after, key="i\nd")).split("\n")
    assert lines[2:] == [r'    i\nd="a\nb": "\u001b[31m" -> "\u2028\r"']


def test_a_long_key_loses_its_middle() -> None:
    names = [f"k{place}" for place in range(5)]
    before = pa.table({name: ["a" * 100] for name in names} | {"x": [1]})
    line = console(diff(before, before[:0], key=names)).split("\n")[-1]
    assert line.startswith('  rows removed: k0="aaa')
    assert line.count("[...]") == 1
    assert len(line) <= len("  rows removed: ") + 300
