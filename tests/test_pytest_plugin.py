"""The pytest plugin: the `frostmourne` fixture, its default names, its flags and its summary."""

from __future__ import annotations

import subprocess
import sys
from typing import TYPE_CHECKING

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
RECORDED = "recorded * in *snapshots. Commit the files:"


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
    result.stdout.fnmatch_lines(["*= icecrown =*", RECORDED, "  orders"])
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


@pytest.mark.parametrize("copied", [True, False])
def test_accept_warns_of_tolerances_without_a_frozen_copy(
    pytester: pytest.Pytester, *, copied: bool
) -> None:
    limits = "{'amount': icecrown.Tolerance(absolute=0.5)}"
    write_test(pytester, verify(f", 'orders', tolerances={limits}, frozen_copy={copied}"))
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
    flags = ("-n2", "--dist=loadgroup", "--disable-socket", "--allow-unix-socket")
    result = pytester.runpytest_subprocess(*flags, "--icecrown-accept", "--icecrown-unused")
    result.assert_outcomes(passed=7)
    result.stdout.fnmatch_lines(
        [
            "recorded 7 baselines in *",
            *(f"  many{number}" for number in range(6)),
            f"  {DAILY}",
            "unused baselines: 1 in *",
            "  old",
        ],
        consecutive=True,
    )
    assert result.stdout.str().count("recorded 7 baselines") == 1
    result.stdout.no_fnmatch_line("warning:*")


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
    flags = ("-n2", "--dist=each", "--disable-socket", "--allow-unix-socket")
    result = pytester.runpytest_subprocess(*flags, "--icecrown-accept")
    assert result.ret == pytest.ExitCode.OK
    result.assert_outcomes(passed=2)
    result.stdout.fnmatch_lines(
        ["recorded 1 baseline in *", "  orders", "warning: more than one worker *", "  orders"],
        consecutive=True,
    )
    assert result.stdout.str().count("more than one worker") == 1
    assert read_baseline(store, "orders").row_count == 2


def test_the_package_imports_neither_pytest_nor_the_plugin() -> None:
    code = (
        "import sys, icecrown; "
        "sys.exit(bool({'pytest', '_pytest', 'icecrown.pytest_plugin', 'icecrown._frostmourne'}"
        " & set(sys.modules)))"
    )
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0
