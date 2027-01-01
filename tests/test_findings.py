"""The finding model, and the report that is made of findings."""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from typing import Any

import pytest

from icecrown import Finding, FindingKind, Severity
from icecrown._findings import render, sentence

BREAKING, WARNING, INFO = Severity.BREAKING, Severity.WARNING, Severity.INFO


def make(kind: str, severity: Severity = BREAKING, **fields: Any) -> Finding:
    return Finding(kind=FindingKind(kind), severity=severity, **fields)


# --- The model ----------------------------------------------------------------------------------


def test_a_finding_needs_only_a_kind_and_a_severity() -> None:
    finding = make("paired")
    assert (finding.column, finding.before, finding.after, finding.detail) == (None,) * 4
    assert finding == make("paired")


def test_a_finding_cannot_be_changed() -> None:
    finding: Any = make("added", column="x")
    with pytest.raises(FrozenInstanceError):
        finding.column = "y"


def test_the_values_of_the_enumerations_are_text() -> None:
    assert [str(severity) for severity in Severity] == ["breaking", "warning", "info"]
    assert [str(kind) for kind in FindingKind] == [
        "changed",
        "added",
        "removed",
        "retyped",
        "unfit",
        "reordered",
        "paired",
        "unattributed",
        "converted",
        "time_zone",
        "scale",
        "storage",
        "nulls",
        "uncompared",
        "rows_reordered",
        "unkeyed",
        "tolerances_unapplied",
    ]


# --- The sentences ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("finding", "said"),
    [
        (make("changed", column="x"), None),
        (make("added", column="x", after="float"), None),
        (make("removed", column="x", before="float"), None),
        (make("retyped", column="x", before="integer", after="float"), None),
        (make("unfit", column="x", before="integer", after="string", detail="Why"), "Why"),
        (make("reordered"), "the columns are in another order"),
        (make("paired"), "the same values, paired differently across rows"),
        (make("paired", detail="Another cause"), "Another cause"),
        (
            make("unattributed"),
            (
                "the baseline has no column fingerprints, so whether and which columns changed is "
                "unknown"
            ),
        ),
        (
            make("converted", INFO, column="x", before="integer", after="float"),
            "x arrived as integer, and the schema makes it float",
        ),
        (
            make("time_zone", INFO, column="x", before="none", after="UTC"),
            "x time zone was none, now UTC",
        ),
        (make("scale", INFO, column="x", before="2", after="1"), "x decimal scale was 2, now 1"),
        (
            make("storage", INFO, column="x", before="int32", after="int64"),
            "x storage was int32, now int64",
        ),
        (
            make("nulls", INFO, column="x", before="none", after="some"),
            "x holds nulls now, and held none",
        ),
        (
            make("nulls", INFO, column="x", before="some", after="none"),
            "x held nulls, and holds none now",
        ),
        (
            make("uncompared"),
            "the rows were not compared, because no column is on both sides with the same type",
        ),
        (make("rows_reordered"), "the rows are in another order"),
        (
            make("unkeyed", INFO),
            "without a key, rows are only counted; a key tells which rows changed",
        ),
    ],
    ids=lambda given: str(given.kind) if isinstance(given, Finding) else "",
)
def test_the_sentence_of_each_kind(finding: Finding, said: str | None) -> None:
    assert sentence(finding) == said


def test_braces_in_a_name_or_a_detail_are_text() -> None:
    finding = make("scale", INFO, column="{0.kind}{", before="2", after="1")
    assert sentence(finding) == "{0.kind}{ decimal scale was 2, now 1"
    assert sentence(make("unfit", column="x", detail="{0.kind}{")) == "{0.kind}{"


# --- The report ---------------------------------------------------------------------------------


def test_without_findings_the_report_is_the_headline() -> None:
    assert render("orders: match.", []) == "orders: match."


def test_the_lines_have_a_fixed_order_whatever_that_of_the_findings() -> None:
    findings = [
        make("scale", INFO, column="s", before="2", after="1"),
        make("reordered", WARNING),
        make("unfit", column="u", detail="u does not fit"),
        make("retyped", column="t", before="integer", after="float"),
        make("removed", column="r2"),
        make("removed", column="r1"),
        make("added", WARNING, column="a"),
        make("changed", column="c"),
    ]
    assert render("orders: drift.", findings) == (
        "orders: drift.\n"
        "  changed: c\n"
        "  added (warning): a\n"
        "  removed: r2, r1\n"
        "  retyped: t (was integer, now float)\n"
        "  unfit: u\n"
        "  warning: the columns are in another order\n"
        "  note: u does not fit\n"
        "  note: s decimal scale was 2, now 1"
    )


@pytest.mark.parametrize("kind", ["changed", "added", "removed", "retyped", "unfit"])
def test_a_warning_about_a_column_is_marked(kind: str) -> None:
    findings = [
        make(kind, severity, column=name, before="integer", after="float")
        for severity, name in ((WARNING, "x"), (BREAKING, "y"))
    ]
    types = " (was integer, now float)" if kind == "retyped" else ""
    assert render("", findings) == f"\n  {kind}: y{types}\n  {kind} (warning): x{types}"


def test_an_unfit_column_that_warns_gives_its_reason_as_a_warning() -> None:
    finding = make("unfit", WARNING, column="x", detail="Why")
    assert render("", [finding]) == "\n  unfit (warning): x\n  warning: Why"


@pytest.mark.parametrize(("severity", "mark"), [(BREAKING, ""), (WARNING, " (warning)")])
def test_a_line_names_at_most_ten_columns(severity: Severity, mark: str) -> None:
    findings = [make("added", severity, column=f"c{number}") for number in range(12)]
    names = ", ".join(f"c{number}" for number in range(10))
    assert render("", findings) == f"\n  added{mark}: {names}, and 2 more"
    assert "more" not in render("", findings[:10])


def test_the_warnings_and_the_notes_are_bounded_apart() -> None:
    findings = [
        make("scale", severity, column=f"c{number}", before="2", after="1")
        for number in range(12)
        for severity in (WARNING, INFO)
    ]
    lines = render("", findings).splitlines()[1:]
    assert len(lines) == 22
    assert lines[0] == "  warning: c0 decimal scale was 2, now 1"
    assert lines[10] == "  warning: and 2 more"
    assert lines[11] == "  note: c0 decimal scale was 2, now 1"
    assert lines[21] == "  note: and 2 more"


def test_the_notes_of_breaking_findings_come_first_in_their_own_order() -> None:
    findings = [
        *(make("scale", INFO, column=f"c{n}", before="2", after="1") for n in range(11)),
        make("unfit", column="u", detail="u does not fit"),
        make("paired"),
    ]
    lines = render("", findings).splitlines()[2:]
    assert lines[:3] == [
        "  note: u does not fit",
        "  note: the same values, paired differently across rows",
        "  note: c0 decimal scale was 2, now 1",
    ]
    assert lines[10:] == ["  note: and 3 more"]


def test_a_long_name_loses_its_middle() -> None:
    name = "a" * 1000 + "z"
    findings = [
        make("changed", column=name),
        make("scale", INFO, column=name, before="2", after="1"),
    ]
    _, changed, note = render("", findings).splitlines()
    assert changed == f"  changed: {'a' * 147}[...]{'a' * 146}z"
    assert len(note) < 320
    assert note.endswith("z decimal scale was 2, now 1")


def test_a_line_break_cannot_forge_a_line() -> None:
    name = "x\norders: match."
    findings = [
        make("added", WARNING, column=name),
        make("removed", column=name),
        make("scale", WARNING, column=name, before="2", after="1"),
        make("scale", INFO, column=name, before="2", after="1"),
    ]
    escaped = r"x\norders: match."
    assert render("a\nb", findings) == (
        "a\\nb\n"
        f"  added (warning): {escaped}\n"
        f"  removed: {escaped}\n"
        f"  warning: {escaped} decimal scale was 2, now 1\n"
        f"  note: {escaped} decimal scale was 2, now 1"
    )
