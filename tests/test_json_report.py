"""The JSON report: its fields, its bounds, and that it is the published one."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pyarrow as pa
import pytest
from hypothesis import given

import strategies
from icecrown import Tolerance, __version__, diff, diff_schema, freeze, verify
from icecrown._reports import as_json, report_of

if TYPE_CHECKING:
    from icecrown import SchemaDiff, TableDiff, VerifyResult

PAGE = Path(__file__).parents[1] / "docs" / "reference" / "json-report.md"

BEFORE = pa.table({"id": [17, 42, 5], "amount": [10.0, 3.0, 1.0]})
AFTER = pa.table(
    {"id": [17, 42, 5, 1001], "amount": [14.5, 3.5, 1.0, 2.0], "discount": [0, 0, 5, 0]}
)


def verified(monkeypatch: pytest.MonkeyPatch, folder: Path) -> VerifyResult:
    monkeypatch.chdir(folder)
    freeze(BEFORE, "orders", frozen_copy=True)
    return verify(AFTER, "orders", key="id", tolerances={"amount": Tolerance(absolute=0.01)})


def parsed(result: VerifyResult | TableDiff | SchemaDiff, *, values: bool = True) -> dict[str, Any]:
    """Return the one result of the JSON report of a result."""
    text = as_json([report_of(result, None, passed=False)], values=values)
    (found,) = json.loads(text)["results"]
    assert isinstance(found, dict)
    return found


def test_the_example_of_the_page_is_the_real_report(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    report = report_of(verified(monkeypatch, tmp_path), "orders", passed=False)
    example = re.search(r"```json\n(.*?)\n```", PAGE.read_text(encoding="utf-8"), re.DOTALL)
    assert example is not None
    shown = re.sub(r'(?<="icecrown_version": )"[^"]*"', f'"{__version__}"', example[1])
    assert shown == as_json([report], values=True)


def test_without_values_there_are_no_moves_and_no_keys(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = verified(monkeypatch, tmp_path)
    with_values, without = parsed(result), parsed(result, values=False)
    assert without["keys"] is None
    assert [column["moves"] for column in without["columns"]] == [None]
    assert without["columns"][0]["largest_move"] == 4.5
    # Every field is there all the same, and no other one differs.
    assert with_values.keys() == without.keys()
    del with_values["keys"], without["keys"]
    del with_values["columns"][0]["moves"], without["columns"][0]["moves"]
    assert with_values == without


def test_what_is_unknown_is_null() -> None:
    schema = parsed(diff_schema(BEFORE, AFTER))
    assert (schema["rows"], schema["keys"], schema["key"]) == (None, None, [])
    without_key = parsed(diff(BEFORE, AFTER[1:]))
    assert without_key["keys"] is None
    assert without_key["rows"] == {
        "before": 3,
        "after": 3,
        "added": 2,
        "removed": 2,
        "changed": None,
        "within_tolerance": None,
    }


def test_the_report_passes_when_every_result_does() -> None:
    found = diff(BEFORE, BEFORE)
    for outcomes in ([], [True], [True, False], [True, True]):
        reports = [report_of(found, "orders", passed=passed) for passed in outcomes]
        report = json.loads(as_json(reports, values=False))
        assert report["passed"] is all(outcomes)
        assert [result["passed"] for result in report["results"]] == outcomes
        assert report["values_shown"] is False


def test_sizes_and_units() -> None:
    def seconds(*counts: int | None) -> pa.Array:
        return pa.array(counts, pa.timestamp("s", "UTC"))

    before = pa.table({"id": [1, 2], "x": [1.0, 2.0], "t": seconds(0, 0), "s": ["a", "b"]})
    after = pa.table(
        {"id": [1, 2], "x": [3.0, -float("inf")], "t": seconds(90, None), "s": ["a", ""]}
    )
    x, t, s = parsed(diff(before, after, key="id"))["columns"]
    assert (x["name"], x["rows_changed"], x["largest_move"], x["unit"]) == (
        "x",
        2,
        "Infinity",
        None,
    )
    assert [(move["after"], move["size"]) for move in x["moves"]] == [
        ("-inf", "Infinity"),
        ("3.0", 2),
    ]
    assert (t["largest_move"], t["unit"]) == (90.0, "s")
    assert [move["after"] for move in t["moves"]] == ["1970-01-01 00:01:30Z", None]
    assert (s["largest_move"], s["unit"]) == (None, None)
    assert s["moves"] == [{"key": {"id": "2"}, "before": "b", "after": "", "size": None}]


def test_the_values_are_bounded_and_the_findings_are_not() -> None:
    names = [f"c{place}" for place in range(12)]
    before = pa.table({"id": range(150), **dict.fromkeys(names, ["a" * 400] * 150)})
    after = pa.table({"id": range(150), **{f"new {name}": [0] * 150 for name in names}})
    after = after.append_column(names[0], [["b"] * 150])
    found = parsed(diff(before, after, key="id"))
    assert len(found["findings"]) == 23
    (column,) = found["columns"]
    assert (column["rows_changed"], len(column["moves"])) == (150, 10)
    assert len(column["moves"][0]["before"]) <= 300
    assert found["rows"]["changed"] == 150
    assert found["keys"]["changed"] == [{"id": str(place)} for place in range(100)]


def test_a_finding_has_its_sentence_or_none() -> None:
    before, after = pa.table({"a": [1], "b": [1]}), pa.table({"b": ["1"], "c": [1.5]})
    assert parsed(diff_schema(before, after))["findings"] == [
        {
            "kind": "removed",
            "severity": "breaking",
            "column": "a",
            "before": "integer",
            "after": None,
            "message": None,
        },
        {
            "kind": "retyped",
            "severity": "breaking",
            "column": "b",
            "before": "integer",
            "after": "string",
            "message": None,
        },
        {
            "kind": "added",
            "severity": "warning",
            "column": "c",
            "before": None,
            "after": "float",
            "message": None,
        },
    ]
    empty = pa.table({"a": [1], "b": pa.nulls(1, pa.int64())})
    (note,) = parsed(diff_schema(before, empty))["findings"]
    assert note["message"] == "b holds nulls now, and held none"


def test_a_changed_column_is_also_a_finding(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    found = parsed(verified(monkeypatch, tmp_path))
    assert ["changed", "amount"] in [[one["kind"], one["column"]] for one in found["findings"]]


@given(before=strategies.samples(), after=strategies.samples())
def test_the_report_is_always_ascii_and_strict_json(
    before: strategies.Sample, after: strategies.Sample
) -> None:
    def refuse(constant: str) -> None:
        pytest.fail(f"{constant} is not JSON")

    sides = [
        side.table.append_column("\u00e9\nkey", [range(side.table.num_rows)])
        for side in (before, after)
    ]
    report = report_of(diff(*sides, key="\u00e9\nkey"), "orders", passed=False)
    for values in (False, True):
        text = as_json([report, report], values=values)
        assert text.isascii()
        assert len(json.loads(text, parse_constant=refuse)["results"]) == 2
