"""The Markdown report: its layout, its bounds, and that no data in it is markup."""

from __future__ import annotations

import re
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pyarrow as pa
import pytest
from hypothesis import given
from hypothesis import strategies as st

from icecrown import Tolerance, diff, diff_schema, freeze, verify
from icecrown._reports import Report, as_markdown, error_report, report_of
from icecrown._reports._markdown import _CUT, _SNAPSHOTS_HEAD, _cut
from icecrown._reports._values import readable

if TYPE_CHECKING:
    from collections.abc import Sequence

BEFORE = pa.table({"id": [17, 42, 5], "amount": [10.0, 3.0, 1.0]})
AFTER = pa.table(
    {
        "id": [17, 42, 5, 1001],
        "amount": [14.5, 3.5, 1.05, 2.0],
        "discount": [1, 2, 3, 4],
        "region": ["a", "b", "c", "d"],
    }
)

# A code span as CommonMark defines it: it ends at the next run of as many backticks.
CODE_SPAN = re.compile(r"(?<!`)(`+)(?!`)(.*?)(?<!`)\1(?!`)", re.DOTALL)

# What a name needs for an attack on the markup, more often than chance has it.
HOSTILE = st.text(
    st.sampled_from("`|\\ *_<>&@#[]()!:-\n\r\u2028\u202ea") | st.characters(codec="utf-8")
)


@pytest.fixture(autouse=True)
def folder(tmp_path_factory: pytest.TempPathFactory) -> Any:
    with pytest.MonkeyPatch.context() as patch:
        patch.chdir(tmp_path_factory.mktemp("store"))
        yield


def compared(before: pa.Table, after: pa.Table, key: str | None = "id") -> Report:
    return report_of(diff(before, after, key=key), None, passed=False)


def spans(line: str) -> list[str]:
    """Return the text of each code span of a line, outside of a table."""
    texts = [found[2] for found in CODE_SPAN.finditer(line)]
    return [
        text[1:-1] if text[0] == text[-1] == " " and text.strip(" ") else text for text in texts
    ]


def cells(row: str) -> list[str]:
    """Return the text of each cell of a table row, as GitHub reads it: first the cells."""
    found = re.split(r"(?<!\\)\|", row)
    assert (found[0], found[-1]) == ("", "")
    return [cell.strip(" ").replace(r"\|", "|") for cell in found[1:-1]]


# --- The layout ---------------------------------------------------------------------------------


@pytest.mark.parametrize("values", [False, True])
def test_the_report_of_a_verification(values: bool) -> None:
    freeze(BEFORE, "orders", frozen_copy=True)
    result = verify(AFTER, "orders", key="id", tolerances={"amount": Tolerance(absolute=0.1)})
    moves = (
        "| Column | Key | Before | After |\n"
        "|---|---|---|---|\n"
        "| `amount` | `id=17` | `10.0` | `14.5` |\n"
        "| `amount` | `id=42` | `3.0` | `3.5` |\n"
        "\n"
    )
    assert as_markdown([report_of(result, "orders", passed=False)], values=values) == (
        "### `orders` verify: drift\n"
        "\n"
        "1 row added, 2 rows changed. 3 rows before, 4 rows after.\n"
        "\n"
        "| Column | Rows changed | Largest move |\n"
        "|---|---:|---:|\n"
        "| `amount` | 2 | 4.5 |\n"
        "\n"
        f"{moves if values else ''}"
        "- within tolerance: 1 row\n"
        f"{'- rows added: `id=1001`' if values else ''}"
        f"{chr(10) if values else ''}"
        "- added: `discount`, `region`"
    )


def test_the_report_of_a_schema() -> None:
    before = pa.table({"id": [1], "a": ["x"], "b": [1]})
    after = pa.table({"b": pa.array([1], pa.int32()), "id": ["1"], "c": [1]})
    report = report_of(diff_schema(before, after), None, passed=False)
    assert as_markdown([report], values=False) == (
        "### schema: breaking\n"
        "\n"
        "2 breaking changes, 2 warnings, 1 note.\n"
        "\n"
        "- added (warning): `c`\n"
        "- removed: `a`\n"
        "- retyped: `id (was integer, now string)`\n"
        "- warning: `the columns are in another order`\n"
        "- note: `b storage was int64, now int32`"
    )


def test_a_part_without_content_is_left_out() -> None:
    equal = report_of(diff_schema(BEFORE, BEFORE), "orders", passed=True)
    assert as_markdown([equal], values=False) == "### `orders` schema: equal"
    same = compared(BEFORE, BEFORE)
    assert as_markdown([same], values=True) == "### diff: equal\n\n3 rows."


def test_a_move_without_a_size_and_one_of_a_time() -> None:
    def days(*counts: int) -> pa.Array:
        return pa.array(counts, pa.int64()).view(pa.timestamp("s"))

    before = pa.table({"id": [1, 2], "x": ["a", "b"], "t": days(0, 0)})
    after = pa.table({"id": [1, 2], "x": ["a", "c"], "t": days(90, 5)})
    lines = as_markdown([compared(before, after)], values=False).split("\n")
    assert lines[6:] == ["| `t` | 2 | 90 s |", "| `x` | 1 |  |"]


def test_reports_follow_each_other() -> None:
    freeze(BEFORE, "orders")
    match, drift = (
        report_of(verify(table, "orders"), name, passed=table is BEFORE)
        for name, table in (("a", BEFORE), ("b", AFTER))
    )
    error = error_report("c", 3, "No baseline\n@someone `x`")
    sections = [as_markdown([one], values=True) for one in (drift, error, match, error)]
    assert sections[1] == ("### `c` verify: error\n\nExit code 3: `` No baseline\\n@someone `x` ``")
    head = (
        "### 4 snapshots: 1 match, 1 drift, 2 error\n"
        "\n"
        "| Snapshot | Outcome |\n"
        "|---|---|\n"
        "| `b` | drift |\n"
        "| `c` | error |\n"
        "| `a` | match |\n"
        "| `c` | error |"
    )
    text = as_markdown([drift, error, match, error], values=True)
    assert text == "\n\n".join([head, *sections])
    assert as_markdown([], values=True) == ""


# --- The bounds ---------------------------------------------------------------------------------


def many(rows: int, name: str = "c", value: str = "") -> Report:
    """Return the report of twelve changed columns, twelve new ones and some new rows."""
    names = [f"{name}{place}" for place in range(12)]
    before = {"id": range(rows), **{one: [f"{value}a"] * rows for one in names}}
    after = {"id": range(5, rows + 5), **{one: [f"{value}b"] * rows for one in names}}
    after |= {f"new {one}": [0] * rows for one in names}
    return compared(pa.table(before), pa.table(after))


def test_ten_of_each_are_named_and_the_rest_counted() -> None:
    lines = as_markdown([many(20)], values=True).split("\n")
    assert lines[6:18] == [
        *(f"| `c{place}` | 15 |  |" for place in range(10)),
        "| and 2 more | | |",
        "",
    ]
    # Three moves of each of the ten columns.
    assert lines[20:50] == [
        f'| `c{place}` | `id={row}` | `"a"` | `"b"` |' for place in range(10) for row in (5, 6, 7)
    ]
    names = ", ".join(f"`new c{place}`" for place in range(10))
    assert lines[50:] == [
        "",
        "- rows added: `id=20`, `id=21`, `id=22`, `id=23`, `id=24`",
        "- rows removed: `id=0`, `id=1`, `id=2`, `id=3`, `id=4`",
        f"- added (warning): {names}, and 2 more",
    ]


def test_the_rest_of_the_keys_and_of_the_sentences_is_counted() -> None:
    before = pa.table({"id": range(3), **{f"c{place}": [1] * 3 for place in range(12)}})
    after = pa.table(
        {
            name: column.cast(pa.int32())
            for name, column in zip(before.column_names, before.columns, strict=True)
        }
    )
    lines = as_markdown([report_of(diff_schema(before, after), None, passed=True)], values=False)
    assert lines.count("- note: `") == 10
    assert lines.endswith("\n- note: and 3 more")
    grown = pa.table({"id": range(12)})
    text = as_markdown([compared(grown[:0], grown)], values=True)
    assert "`id=9`, and 2 more" in text


def test_a_long_text_loses_its_middle_after_it_is_escaped() -> None:
    report = compared(pa.table({"\n" * 400: [1]}), pa.table({"id": [1]}), key=None)
    (name,) = spans(as_markdown([report], values=False).split("\n")[-2])
    assert name == readable("\n" * 400)
    assert len(name) <= 300


@pytest.mark.parametrize("values", [False, True])
def test_a_report_beyond_the_limit_ends_with_whole_lines(values: bool) -> None:
    report = many(20, "|`" * 200, "x|" * 300)
    whole = as_markdown([report], values=values)
    reports = [report] * (60_000 // len(whole) + 1)
    equal = diff_schema(BEFORE, BEFORE)
    # Each name moves the cut, so that it also comes inside a table head and at the end of a line.
    for size in range(0, 300, 7):
        first = report_of(equal, "x" * size, passed=True)
        text = as_markdown([first, *reports], values=values)
        assert len(text) <= 60_000
        kept, _, last = text.rpartition("\n\n")
        assert last == "The report ends here, because it is longer than 60,000 characters."
        assert kept.split("\n")[-1] in whole.split("\n")
        assert not kept.endswith(("\n", "---|", "---:|", " After |", " Largest move |"))


@pytest.mark.parametrize("beyond", range(1, 70))
def test_a_table_without_a_row_goes_with_the_cut(beyond: int) -> None:
    report = compared(BEFORE, AFTER)
    whole = as_markdown([report], values=False)
    head = whole.index("| Column")
    # What is left of the report ends so many characters after the start of its table.
    end = len("\n\nThe report ends here, because it is longer than 60,000 characters.")
    filler = "#" * (60_000 - end - head - beyond)
    kept = _cut(f"{filler}{whole}{'x' * 100}").removeprefix(filler)
    counts = whole[:head].rstrip("\n")
    assert kept[:-end] in {counts, whole[: whole.index("\n\n- ")]}


@pytest.mark.parametrize("beyond", range(1, 50))
def test_a_summary_without_a_row_loses_its_table(beyond: int) -> None:
    heading, row = "### 2 snapshots: 2 drift", "| `a` | drift |"
    table = "\n".join([*_SNAPSHOTS_HEAD, row])
    filler = "#" * (60_000 - len(f"{heading}\n\n\n\n{_CUT}") - beyond)
    kept = _cut(f"{filler}{heading}\n\n{table}\n{'x' * 100}").removesuffix(f"\n\n{_CUT}")
    assert kept.removeprefix(filler) == (
        f"{heading}\n\n{table}" if beyond >= len(table) else heading
    )


def test_a_report_at_the_limit_is_whole() -> None:
    def text(last: int) -> str:
        messages = ["x" * 300] * 168 + ["x" * last]
        return as_markdown([error_report("a", 3, one) for one in messages], values=False)

    fits = 1 + 60_000 - len(text(1))
    assert 1 < fits < 300
    assert len(text(fits)) == 60_000
    assert "ends here" not in text(fits)
    assert "ends here" in text(fits + 1)


@pytest.mark.parametrize(("count", "whole"), [(100, True), (1500, False)])
def test_the_cut_keeps_the_summary(count: int, whole: bool) -> None:
    drift = compared(BEFORE, AFTER)
    names = [f"{'n' * 90}{place}" for place in range(count)]
    reports = [replace(drift, check="verify", snapshot=name, outcome="drift") for name in names]
    text = as_markdown(
        [*reports, *[error_report(name, 3, "x" * 300) for name in names]], values=True
    )
    lines = text.split("\n")
    assert len(text) <= 60_000
    assert lines[:4] == [
        f"### {2 * count} snapshots: {count} drift, {count} error",
        "",
        "| Snapshot | Outcome |",
        "|---|---|",
    ]
    rows = [f"| `{name}` | {word} |" for word in ("drift", "error") for name in names]
    kept = lines[4 : lines.index("", 4)]
    assert kept == rows[: len(kept)]
    assert (len(kept) == len(rows)) is whole
    assert lines[-2:] == ["", _CUT]


# --- No data is markup --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "span"),
    [
        ("a", "`a`"),
        ("a`b", "``a`b``"),
        ("a``b", "`a``b`"),
        ("a`b``c", "```a`b``c```"),
        ("`", "`` ` ``"),
        (" a", "`  a `"),
        ("a|b", "`a|b`"),
        ("@someone #1 <b>", "`@someone #1 <b>`"),
        ("a\nb", r"`a\nb`"),
        ("", "(empty)"),
        # GitHub knows no fence of more than 80 backticks.
        ("`" * 200, f"` {'`' * 200} `"),
    ],
)
def test_a_name_is_a_code_span(name: str, span: str) -> None:
    report = compared(pa.table({"id": [1]}), pa.table({"id": [1], name: [1]}), key=None)
    assert f"- added (warning): {span}" in as_markdown([report], values=False).split("\n")


def test_a_pipe_stays_in_its_cell() -> None:
    before, after = ({"i|d": ["|"], "a|b": [text]} for text in ("x|y", r"x\|y"))
    report = compared(pa.table(before), pa.table(after), key="i|d")
    lines = as_markdown([report], values=True).split("\n")
    assert lines[6] == r"| `a\|b` | 1 |  |"
    assert lines[10] == r'| `a\|b` | `i\|d="\|"` | `"x\|y"` | `"x\\\|y"` |'


def shape(lines: Sequence[str]) -> list[str]:
    """Return the lines without what is in their code spans."""
    rows = [" | ".join(cells(line)) if line.startswith("|") else line for line in lines]
    return [CODE_SPAN.sub("", row).replace("(empty)", "") for row in rows]


@given(
    names=st.lists(HOSTILE, min_size=3, max_size=3, unique=True), texts=st.tuples(*[HOSTILE] * 3)
)
def test_no_text_of_the_data_is_outside_a_code_span(
    names: list[str], texts: tuple[str, str, str]
) -> None:
    def lines(names: Sequence[str], texts: Sequence[str]) -> list[str]:
        key, changed, added = names
        before = pa.table({key: [texts[0]], changed: [texts[1] + "1"]})
        after = pa.table({key: [texts[0]], changed: [texts[2] + "2"], added: [1]})
        return as_markdown([compared(before, after, key=key)], values=True).split("\n")

    found = lines(names, texts)
    assert shape(found) == shape(lines(["k", "c", "a"], ["x", "y", "z"]))
    row = cells(found[6])
    assert (spans(row[0]) or [""]) == [readable(names[1])]
    assert (spans(found[-1]) or [""]) == [readable(names[2])]
