"""The pytest plugin: the `frostmourne` fixture, its default names, its flags and its summary."""

from __future__ import annotations

import subprocess
import sys
from typing import TYPE_CHECKING

import pandas as pd  # noqa: F401  # kept between the runs of pytester, as it loads only once
import pyarrow as pa
import pytest
from hypothesis import given
from hypothesis import strategies as st

import icecrown
from icecrown._frostmourne import default_name
from icecrown._store import check_name, read_baseline

if TYPE_CHECKING:
    from pathlib import Path

pytest_plugins = ["pytester"]

DAILY = "test_orders.test_daily"
NEW = "recorded baselines in *snapshots: 1 new. Commit the files:"
# For a run in a process of its own. Its workers need a socket to each other, and none to a network.
XDIST = ("--disable-socket", "--allow-unix-socket", "--icecrown-accept", "--icecrown-unused")


def verify(arguments: str = "") -> str:
    """Return a line that verifies the table of two rows, with these arguments after it."""
    return f"frostmourne.verify(pa.table({{'amount': [1.0, 2.0]}}){arguments})"


@pytest.fixture
def store(pytester: pytest.Pytester) -> Path:
    return pytester.path / ".icecrown"


def write_test(pytester: pytest.Pytester, *lines: str) -> None:
    """Write `test_orders.py` with one test, `test_daily`, of these lines."""
    body = "".join(f"    {line}\n" for line in lines)
    source = f"import icecrown\nimport pyarrow as pa\n\ndef test_daily(frostmourne):\n{body}"
    (pytester.path / "test_orders.py").write_text(source, encoding="utf-8")


def run(pytester: pytest.Pytester, *flags: str) -> pytest.RunResult:
    # Without pytest-socket, whose inner run would lift the block of this one.
    return pytester.runpytest_inprocess("-p", "no:socket", *flags)


def freeze(store: Path, name: str, amounts: tuple[float, ...] = (1.0, 2.0), **options: bool) -> str:
    """Freeze a table like that of `verify`, and return the text of its baseline file."""
    table = pa.table({"amount": amounts})
    icecrown.freeze(table, name, directory=store, **options)  # type: ignore[arg-type]
    return (store / "snapshots" / f"{name}.json").read_text(encoding="utf-8")


def test_a_match_passes_and_adds_nothing_to_the_output(
    pytester: pytest.Pytester, store: Path
) -> None:
    freeze(store, DAILY)
    write_test(pytester, f"assert {verify()}.matches")
    result = run(pytester, "-p", "no:xdist")
    result.assert_outcomes(passed=1)
    result.stdout.no_fnmatch_line("*= icecrown =*")


def test_drift_fails_with_the_report_and_changes_nothing(
    pytester: pytest.Pytester, store: Path
) -> None:
    before = freeze(store, DAILY, (1.0, 3.0))
    write_test(pytester, verify())
    result = run(pytester)
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(
        [f"E * {DAILY}: drift. 2 rows, as in the baseline.", "E *changed: amount"]
    )
    result.stdout.no_fnmatch_line("*_frostmourne.py*")
    assert (store / "snapshots" / f"{DAILY}.json").read_text(encoding="utf-8") == before


def test_a_missing_baseline_fails_names_the_flag_and_writes_nothing(
    pytester: pytest.Pytester, store: Path
) -> None:
    write_test(pytester, verify())
    result = run(pytester)
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines([f'E *No baseline for snapshot "{DAILY}"*--icecrown-accept*'])
    assert not store.exists()


def test_another_error_stays_what_it_is(pytester: pytest.Pytester) -> None:
    write_test(
        pytester,
        "import pytest",
        "with pytest.raises(icecrown.SnapshotNameError):",
        "    " + verify(", 'Orders'"),
        "with pytest.raises(icecrown.SourceError):",
        "    frostmourne.verify('absent.parquet', 'orders')",
    )
    run(pytester, "--icecrown-accept").assert_outcomes(passed=1)


def test_accept_records_a_new_baseline_that_then_verifies(
    pytester: pytest.Pytester, store: Path
) -> None:
    write_test(
        pytester,
        "result = " + verify(", 'orders', rounding={'amount': 1}, frozen_copy=True"),
        "assert result.matches and result.actual == result.baseline",
    )
    result = run(pytester, "--icecrown-accept")
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(["*= icecrown =*", NEW, "  orders"])
    assert read_baseline(store, "orders").options.rounding == {"amount": 1}
    assert (store / "frozen" / "orders.parquet").exists()
    run(pytester).assert_outcomes(passed=1)


def test_accept_replaces_a_baseline_and_keeps_its_options(
    pytester: pytest.Pytester, store: Path
) -> None:
    freeze(store, DAILY, (5.0,), row_order=True, column_fingerprints=False, frozen_copy=True)
    write_test(pytester, verify())
    run(pytester, "--icecrown-accept").assert_outcomes(passed=1)
    baseline = read_baseline(store, DAILY)
    assert baseline.row_count == 2
    assert baseline.options.row_order
    assert baseline.columns[0].fingerprint is None
    assert icecrown.thaw(DAILY, directory=store).num_rows == 2


def test_a_name_that_the_run_recorded_is_verified(pytester: pytest.Pytester, store: Path) -> None:
    write_test(
        pytester,
        verify(", 'orders'"),
        "frostmourne.verify(pa.table({'amount': [9.0]}), 'orders')",
    )
    result = run(pytester, "--icecrown-accept")
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["E *orders: drift. 1 row, 2 in the baseline."])
    assert read_baseline(store, "orders").row_count == 2


def test_a_failure_to_record_does_not_count_as_recorded(
    pytester: pytest.Pytester, store: Path
) -> None:
    write_test(
        pytester,
        "import pytest",
        "with pytest.raises(icecrown.OptionError):",
        "    " + verify(", 'orders', rounding={'absent': 1}"),
        "assert not frostmourne._run.store.exists()",
        verify(", 'orders'"),
    )
    run(pytester, "--icecrown-accept").assert_outcomes(passed=1)
    assert read_baseline(store, "orders").row_count == 2


def test_tolerances_reach_verify(pytester: pytest.Pytester, store: Path) -> None:
    before = pa.table({"id": [1, 2], "amount": [1.0, 2.0]})
    icecrown.freeze(before, "orders", frozen_copy=True, directory=store)
    write_test(
        pytester,
        "table = pa.table({'id': [1, 2], 'amount': [1.0, 2.25]})",
        "limits = {'amount': icecrown.Tolerance(absolute=0.5)}",
        "assert frostmourne.verify(table, 'orders', key='id', tolerances=limits).diff",
    )
    run(pytester).assert_outcomes(passed=1)


def test_accept_tells_what_moved(pytester: pytest.Pytester, store: Path) -> None:
    for name in ("same", "other"):
        freeze(store, name)
    write_test(
        pytester,
        verify(", 'same'"),
        "frostmourne.verify(pa.table({'amount': [9.0]}), 'other')",
        verify(", 'orders'"),
    )
    result = run(pytester, "--icecrown-accept")
    result.stdout.fnmatch_lines(
        [
            "recorded baselines in *snapshots: 1 new, 1 changed, 1 unchanged. Commit the files:",
            "  orders",
            "  other",
            "=*",
        ],
        consecutive=True,
    )
    result = run(pytester, "--icecrown-accept")
    result.stdout.fnmatch_lines(
        ["recorded baselines in *snapshots: 3 unchanged.", "=*"], consecutive=True
    )


@pytest.mark.parametrize("earlier", [True, False])
@pytest.mark.parametrize(
    ("given", "problem"),
    [
        ("key='id'", "key is given without tolerances"),
        ("tolerances={'amount': LIMIT}", "tolerances is given without a key"),
        ("key='gone', tolerances={'amount': LIMIT}", "key names the column 'gone'"),
        ("key='id', tolerances={'gone': LIMIT}", "tolerances names the column 'gone'"),
        ("key='id', tolerances={'city': LIMIT}", "hashed as string"),
    ],
)
def test_accept_refuses_what_a_later_verify_would_refuse(
    pytester: pytest.Pytester, store: Path, *, given: str, problem: str, earlier: bool
) -> None:
    before = freeze(store, "orders") if earlier else None
    write_test(
        pytester,
        "table = pa.table({'id': [1], 'amount': [1.0], 'city': ['Oslo']})",
        "LIMIT = icecrown.Tolerance(absolute=0.5)",
        f"frostmourne.verify(table, 'orders', {given})",
    )
    result = run(pytester, "--icecrown-accept")
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines([f"E *OptionError: *{problem}*"])
    result.stdout.no_fnmatch_line("recorded*")
    baseline = store / "snapshots" / "orders.json"
    assert (baseline.read_text(encoding="utf-8") if baseline.exists() else None) == before


@pytest.mark.parametrize(
    ("line", "flags"),
    [
        (
            "frostmourne.verify('pay.csv', 'pay', schema=pa.schema([('salary', pa.int64())]))",
            ["--icecrown-accept"],
        ),
        ("frostmourne.verify(pay.table(), 'pay', rounding={'gone': 1})", ["--icecrown-accept"]),
        ("frostmourne.verify(pay.frame(), 'pay')", ["--icecrown-accept"]),
        ("frostmourne.verify(pay.frame(), 'pay')", []),
        ("frostmourne.verify(pay.table(), 'folder')", ["--icecrown-accept"]),
        ("frostmourne.verify(pay.table(), 'folder')", []),
    ],
    ids=["csv", "rounding", "index", "index-verify", "folder", "folder-verify"],
)
def test_an_error_shows_the_test_and_no_value_of_the_table(
    pytester: pytest.Pytester, store: Path, line: str, flags: list[str]
) -> None:
    freeze(store, "pay")
    (store / "snapshots" / "folder.json").mkdir()
    (pytester.path / "pay.csv").write_text("name,salary\nalice,31337\nbob,n/a\n")
    pytester.makepyfile(
        pay="""
        import pandas as pd
        import pyarrow as pa

        ROWS = {"name": ["alice", "bob"], "salary": [31337.0, 1.0]}

        def table():
            return pa.table(ROWS)

        def frame():
            return pd.DataFrame(ROWS).set_index("name")
        """
    )
    write_test(pytester, "import pay", line)
    result = run(pytester, "--tb=long", *flags)
    result.assert_outcomes(failed=1)
    assert f">       {line}" in result.stdout.lines
    # The system has an error of its own for a folder in the place of a file.
    result.stdout.fnmatch_lines(["E *Error: *" if "folder" in line else "E *icecrown.*Error: *"])
    for value in ("alice", "31337", "n/a"):
        assert value not in result.stdout.str()
    result.stdout.no_fnmatch_line("*icecrown?_*.py:*")
    result.stdout.no_fnmatch_line("*exception was the direct cause*")


@pytest.mark.parametrize(
    ("copied", "parallel"),
    [(True, False), (False, False), (False, True)],
    ids=["copied", "uncopied", "uncopied-parallel"],
)
def test_accept_warns_of_tolerances_without_a_frozen_copy(
    pytester: pytest.Pytester, *, copied: bool, parallel: bool
) -> None:
    write_test(
        pytester,
        "table = pa.table({'id': [1], 'amount': [1.0]})",
        "limits = {'amount': icecrown.Tolerance(absolute=0.5)}",
        f"given = {{'key': 'id', 'tolerances': limits, 'frozen_copy': {copied}}}",
        "frostmourne.verify(table, 'orders', **given)",
    )
    if parallel:
        result = pytester.runpytest_subprocess("-n1", *XDIST)
    else:
        result = run(pytester, "--icecrown-accept")
    result.assert_outcomes(passed=1)
    if copied:
        result.stdout.no_fnmatch_line("warning:*")
    else:
        result.stdout.fnmatch_lines(["warning: the tolerances *frozen_copy=True*", "  orders"])


def test_a_second_default_name_is_an_error(pytester: pytest.Pytester, store: Path) -> None:
    write_test(pytester, verify(), verify(", 'orders'"), verify())
    result = run(pytester, "--icecrown-accept")
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["E *OptionError: This test has already verified*Name the others*"])
    assert {path.stem for path in (store / "snapshots").iterdir()} == {DAILY, "orders"}


HASHED = {
    "tests/test_orders.py::TestDaily::test_sum": "tests.test_orders.testdaily.test_sum-",
    "tests/test_orders.py::test_Sum": "tests.test_orders.test_sum-",
    "tests/test_orders.py::test_sum[1-a b]": "tests.test_orders.test_sum-1-a-b-",
    "tests/test_orders.py::test_sum[x.]": "tests.test_orders.test_sum-x-",
    "tests/test_orders.py::test_sum[a::b/c]": "tests.test_orders.test_sum-a.b.c-",
    "tests/test_orders.py::test_größe": "tests.test_orders.test_gr--e-",
    "tests/v1.2/test_orders.py::test_sum": "tests.v1.2.test_orders.test_sum-",
    "_tests/test_orders.py::test_sum": "tests.test_orders.test_sum-",
    "con/test_orders.py::test_sum": "con-",
    "тест.py::тест": "",
    f"test_orders.py::test_{'x' * 200}": f"test_orders.test_{'x' * 74}-",
}


@pytest.mark.parametrize(("test_id", "start"), HASHED.items())
def test_a_default_name_that_loses_something_ends_in_a_hash(test_id: str, start: str) -> None:
    name = default_name(test_id)
    check_name(name)
    assert name[:-8] == start
    assert set(name[-8:]) <= set("0123456789abcdef")


def test_a_default_name_is_the_same_everywhere() -> None:
    assert default_name("tests/test_orders.py::test_daily") == "tests.test_orders.test_daily"
    assert default_name("t/a.py::test_x[1-2]") == "t.a.test_x-1-2-e0a6506e"


PARTS = st.text("aB_.-[é", min_size=1, max_size=3)
IDS = st.builds(
    "{}{}{}{}".format, PARTS, st.sampled_from(["/", "::", "."]), PARTS, st.just(".py::t")
) | st.builds("{}.py::{}{}".format, PARTS, st.sampled_from(["", "a::", "a."]), PARTS)


@given(st.lists(IDS, min_size=2, max_size=20, unique=True))
def test_two_ids_never_share_a_default_name(ids: list[str]) -> None:
    names = [default_name(test_id) for test_id in ids]
    for name in names:
        check_name(name)
    assert len(set(names)) == len(ids)


def test_unused_lists_what_no_test_used_and_no_file_declares(
    pytester: pytest.Pytester, store: Path
) -> None:
    for name in (DAILY, "declared", *(f"old{number:02}" for number in range(12))):
        freeze(store, name, (7.0,))
    (pytester.path / "icecrown.toml").write_text('[snapshots.declared]\nsource = "a.csv"\n')
    write_test(pytester, verify())
    result = run(pytester, "--icecrown-unused")
    result.assert_outcomes(failed=1)  # drift, which counts as used
    result.stdout.fnmatch_lines(
        ["unused baselines: 12 in *snapshots:", *(f"  old{number:02}" for number in range(12))],
        consecutive=True,
    )
    result.stdout.no_fnmatch_line(f"  {DAILY}")
    result.stdout.no_fnmatch_line("  declared")
    assert len(list((store / "snapshots").iterdir())) == 14


def test_unused_says_none_and_changes_no_exit_code(pytester: pytest.Pytester, store: Path) -> None:
    freeze(store, DAILY)
    write_test(pytester, verify())
    result = run(pytester, "--icecrown-unused")
    assert result.ret == pytest.ExitCode.OK
    result.stdout.fnmatch_lines(["*= icecrown =*", "unused baselines: none"])


def test_a_run_that_only_collects_lists_no_unused_baselines(
    pytester: pytest.Pytester, store: Path
) -> None:
    freeze(store, DAILY)
    write_test(pytester, verify())
    result = run(pytester, "--icecrown-unused", "--collect-only")
    result.stdout.no_fnmatch_line("unused baselines*")


def test_unused_says_when_icecrown_toml_is_not_valid(
    pytester: pytest.Pytester, store: Path
) -> None:
    freeze(store, DAILY)
    freeze(store, "declared")
    (pytester.path / "icecrown.toml").write_text("[snapshots.declared]\n")
    write_test(pytester, verify())
    result = run(pytester, "--icecrown-unused")
    assert result.ret == pytest.ExitCode.OK
    result.stdout.fnmatch_lines(
        ["warning: *icecrown.toml declares*cannot be read*", "unused baselines: 1 *", "  declared"]
    )


def test_parallel_workers_report_once(pytester: pytest.Pytester, store: Path) -> None:
    freeze(store, "old")
    pytester.makepyfile(
        test_orders="""
        import pyarrow as pa
        import pytest

        @pytest.mark.parametrize("number", range(6))
        def test_many(frostmourne, number):
            frostmourne.verify(pa.table({"amount": [number]}), f"many{number}")

        @pytest.mark.xdist_group("daily")  # which changes the id of a test before pytest-xdist 3.9
        def test_daily(frostmourne):
            frostmourne.verify(pa.table({"amount": [1]}))
        """
    )
    result = pytester.runpytest_subprocess("-n2", "--dist=loadgroup", *XDIST)
    result.assert_outcomes(passed=7)
    result.stdout.fnmatch_lines(
        [
            "recorded baselines in *: 7 new. Commit the files:",
            *(f"  many{number}" for number in range(6)),
            f"  {DAILY}",
            "unused baselines: 1 in *",
            "  old",
        ],
        consecutive=True,
    )
    assert result.stdout.str().count("recorded baselines") == 1
    result.stdout.no_fnmatch_line("warning:*")


def test_a_worker_verifies_a_name_that_it_recorded(pytester: pytest.Pytester, store: Path) -> None:
    pytester.makepyfile(
        test_orders="""
        import pyarrow as pa
        import pytest

        @pytest.mark.parametrize("rows", [2, 1])
        def test_shared(frostmourne, rows):
            frostmourne.verify(pa.table({"amount": [1] * rows}), "orders")
        """
    )
    result = pytester.runpytest_subprocess("-n1", *XDIST)
    result.assert_outcomes(passed=1, failed=1)
    result.stdout.fnmatch_lines(["E *orders: drift. 1 row, 2 in the baseline.", NEW, "  orders"])
    result.stdout.no_fnmatch_line("warning:*")
    assert read_baseline(store, "orders").row_count == 2


def test_a_name_that_two_workers_recorded_gives_a_warning(
    pytester: pytest.Pytester, store: Path
) -> None:
    pytester.makepyfile(
        test_orders="""
        import time
        from pathlib import Path

        import pyarrow as pa

        def test_shared(frostmourne, worker_id):
            first = Path("first")
            deadline = time.monotonic() + 30
            while worker_id == "gw1" and not first.exists():  # one after the other
                assert time.monotonic() < deadline
                time.sleep(0.01)
            frostmourne.verify(pa.table({"amount": [1] * (1 + int(worker_id[2:]))}), "orders")
            first.touch()
        """
    )
    # Each worker runs the test, so the placement does not depend on time.
    result = pytester.runpytest_subprocess("-n2", "--dist=each", *XDIST)
    assert result.ret == pytest.ExitCode.OK
    result.assert_outcomes(passed=2)
    result.stdout.fnmatch_lines(
        [NEW, "  orders", "warning: more than one worker *", "  orders"],
        consecutive=True,
    )
    assert result.stdout.str().count("more than one worker") == 1
    assert read_baseline(store, "orders").row_count == 2


def write_stop(pytester: pytest.Pytester, stop: str, *names: str) -> None:
    """Write a test that verifies for each name, and after the first one a test that stops."""
    lines = ["import os", "import pyarrow as pa", "import pytest", f"def test_stop():\n    {stop}"]
    for place, name in enumerate(names):
        call = f"frostmourne.verify(pa.table({{'amount': [{place}]}}), '{name}')"
        lines.insert(3 + 2 * place, f"def test_{place}(frostmourne):\n    {call}")
    pytester.makepyfile(test_orders="\n".join(lines))


@pytest.mark.parametrize("names", [("a", "b"), ("a", "a")], ids=["apart", "shared"])
def test_a_crashed_worker_loses_only_the_test_it_hit(
    pytester: pytest.Pytester, store: Path, names: tuple[str, str]
) -> None:
    freeze(store, "old")
    write_stop(pytester, "os._exit(1)", *names)
    # One worker at a time, so the second test runs in the one that replaces the crashed one.
    result = pytester.runpytest_subprocess("-n1", *XDIST)
    result.assert_outcomes(passed=2, failed=1)
    kept = sorted(set(names))
    lines = [f"recorded baselines in *: {len(kept)} new. Commit the files:"]
    lines += [f"  {name}" for name in kept]
    if len(kept) == 1:
        lines += ["warning: more than one worker *", "  a"]
    result.stdout.fnmatch_lines([*lines, "unused baselines: 1 in *", "  old"], consecutive=True)
    if len(kept) == 2:
        result.stdout.no_fnmatch_line("warning:*")


def test_an_exit_in_a_worker_keeps_what_it_recorded(pytester: pytest.Pytester) -> None:
    write_stop(pytester, "pytest.exit('enough')", "a", "b")
    result = pytester.runpytest_subprocess("-n1", *XDIST)
    assert result.ret != pytest.ExitCode.OK
    result.stdout.fnmatch_lines([NEW, "  a", "unused baselines: none"], consecutive=True)
    result.stdout.no_fnmatch_line("warning:*")


def test_without_workers_pytest_xdist_changes_nothing(pytester: pytest.Pytester) -> None:
    write_test(pytester, verify(", 'orders'"))
    result = run(pytester, "-n0", "--icecrown-accept")
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines([NEW, "  orders", "=*"], consecutive=True)


def test_the_package_imports_neither_pytest_nor_the_plugin() -> None:
    code = (
        "import sys, icecrown; "
        "sys.exit(bool({'pytest', '_pytest', 'icecrown.pytest_plugin', 'icecrown._frostmourne'}"
        " & set(sys.modules)))"
    )
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0
