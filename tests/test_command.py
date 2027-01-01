"""The `icecrown` command: its reports, its errors and its exit codes."""

from __future__ import annotations

import io
import json
import os
import re
import sqlite3
import subprocess
import sys
import sysconfig
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import icecrown
from icecrown import _arguments, _command, _errors, _messages
from icecrown.__main__ import main

if TYPE_CHECKING:
    from collections.abc import Sequence

GUIDE = Path(__file__).parents[1] / "docs" / "user-guide.md"
SECRET = "hunter2"  # noqa: S105  # not a password, but what must not be shown
URL = f"postgresql://user:{SECRET}@host/shop"
ORDERS = '[snapshots.orders]\nsource = "orders.csv"\n'
BASELINE = Path(".icecrown/snapshots/orders.json")
COMMIT = "  Commit the baseline file, and say in the message why the data changed.\n"


@pytest.fixture(autouse=True)
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Work in a folder with one declared snapshot and its data."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("NO_COLOR", raising=False)
    declare(ORDERS)
    write("id,amount\n1,2.5\n2,3.5\n")
    return tmp_path


def declare(text: str) -> None:
    Path("icecrown.toml").write_text(text, encoding="utf-8")


def write(text: str, path: str = "orders.csv") -> None:
    Path(path).write_text(text, encoding="utf-8")


@pytest.fixture
def run(capsys: pytest.CaptureFixture[str]) -> Any:
    """Return a function that runs the command and returns its exit code, output and errors."""

    def call(*arguments: str) -> tuple[int, str, str]:
        try:
            code = main(arguments)
        except SystemExit as stop:  # from argparse
            code = int(stop.code or 0)
        out, err = capsys.readouterr()
        return int(code), out, err

    return call


def raising(error: BaseException) -> Any:
    def call(*_: object, **__: object) -> None:
        raise error

    return call


# --- Commands -----------------------------------------------------------------------------------


def test_freeze_verify_and_accept(run: Any) -> None:
    baseline = f"  baseline: {BASELINE}\n"
    assert run("freeze", "orders") == (0, f"orders: frozen. 2 rows, 2 columns.\n{baseline}", "")
    assert run("verify", "orders") == (0, "orders: match. 2 rows.\n", "")
    write("id,amount\n1,2.5\n2,9\n")
    drift = "orders: drift. 2 rows, as in the baseline.\n  changed: amount\n"
    assert run("verify", "orders") == (1, drift, "")
    write("id\n1\n")
    report = (
        "orders: accepted. 1 row, 1 column. The earlier baseline had 2 rows.\n"
        f"  changed: id\n  removed: amount\n{baseline}{COMMIT}"
    )
    assert run("accept", "orders") == (0, report, "")
    assert run("verify", "orders") == (0, "orders: match. 1 row.\n", "")


def test_status_reads_neither_a_source_nor_a_baseline(run: Any) -> None:
    declare('[snapshots.z]\nsource = "gone.csv"\n[snapshots.orders]\nsource = "gone.csv"\n')
    BASELINE.parent.mkdir(parents=True)
    BASELINE.write_text("not JSON", encoding="utf-8")
    assert run("status") == (0, "z: no baseline\norders: has a baseline\n", "")


@pytest.mark.parametrize(
    "declared",
    [
        "frozen_copy = true\n",
        'key = ["id"]\ntolerances = { amount = { absolute = 1 } }\n',
    ],
    ids=["frozen-copy", "tolerances"],
)
def test_status_tells_of_a_missing_frozen_copy(run: Any, declared: str) -> None:
    declare(f"{ORDERS}{declared}")
    assert run("status") == (0, "orders: no baseline\n", "")
    BASELINE.parent.mkdir(parents=True)
    BASELINE.write_text("not JSON", encoding="utf-8")
    assert run("status") == (0, "orders: has a baseline, no frozen copy\n", "")
    assert run("status", "-q") == (0, "", "")
    copy = Path(".icecrown/frozen/orders.parquet")
    copy.parent.mkdir()
    copy.write_text("not Parquet", encoding="utf-8")
    assert run("status") == (0, "orders: has a baseline\n", "")
    copy.unlink()
    declare(ORDERS)
    assert run("status") == (0, "orders: has a baseline\n", "")


def days(rows: int, amount: float = 1.5) -> pa.Table:
    return pa.table({"order_id": range(rows), "amount": [amount] * rows, "day": ["mon"] * rows})


@pytest.mark.parametrize(
    ("earlier", "changed"),
    [
        (days(1200, 2.5), "amount"),
        # A column fingerprint covers the number of rows, as in `verify`.
        (days(1180), "order_id, amount, day"),
    ],
    ids=["values", "rows-added"],
)
def test_accept_says_what_moved(run: Any, earlier: pa.Table, changed: str) -> None:
    declare('[snapshots.orders]\nsource = "orders.parquet"\n')
    pq.write_table(earlier, "orders.parquet")
    assert run("freeze", "orders")[0] == 0
    pq.write_table(days(1200), "orders.parquet")
    report = (
        "orders: accepted. 1200 rows, 3 columns. "
        f"The earlier baseline had {earlier.num_rows} rows.\n"
        f"  changed: {changed}\n"
        f"  baseline: {BASELINE}\n"
        "  Commit the baseline file, and say in the message why the data changed.\n"
    )
    assert run("accept", "orders") == (0, report, "")
    same = (
        "orders: accepted. 1200 rows, 3 columns. The baseline is the same as before.\n"
        f"  baseline: {BASELINE}\n"
    )
    assert run("accept", "orders") == (0, same, "")


def test_accept_does_not_blame_the_data_for_a_changed_option(run: Any) -> None:
    assert run("freeze", "orders")[0] == 0
    declare(f'{ORDERS}schema = {{ amount = "double" }}\nrounding = {{ amount = 1 }}\n')
    report = (
        "orders: accepted. 2 rows, 2 columns. The earlier baseline had 2 rows.\n"
        "  retyped: amount (was string, now float)\n"
        "  note: changed options: schema, rounding; the values were not compared\n"
        f"  baseline: {BASELINE}\n"
        "  Commit the baseline file, and say in the message why it changed.\n"
    )
    assert run("accept", "orders") == (0, report, "")


@pytest.mark.parametrize("text", ["", "[snapshots]\n"])
def test_a_file_without_snapshots(run: Any, text: str) -> None:
    declare(text)
    assert run("status") == (0, "icecrown.toml declares no snapshots.\n", "")
    code, out, err = run("verify", "orders")
    assert (code, out) == (2, "")
    assert err.endswith("The declared ones are: none.\n")


@pytest.mark.parametrize("arguments", [["--help"], ["verify", "--help"], ["diff", "--help"]])
def test_the_help_is_plain_text(
    run: Any, arguments: Sequence[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FORCE_COLOR", "1")
    code, out, err = run(*arguments)
    assert (code, err) == (0, "")
    assert out.startswith("usage: icecrown")
    assert "\x1b" not in out


def test_the_version(run: Any) -> None:
    assert run("--version") == (0, f"icecrown {icecrown.__version__}\n", "")


@pytest.mark.parametrize("flag", ["--quiet", "-q"])
def test_quiet_leaves_only_errors(run: Any, flag: str) -> None:
    assert run("status", flag) == (0, "", "")
    assert run("freeze", "orders", flag) == (0, "", "")
    assert run("verify", "orders", flag) == (0, "", "")
    write("id\n1\n")
    assert run("verify", "orders", flag) == (1, "", "")
    assert run("accept", "orders", flag) == (0, "", "")
    code, out, err = run("freeze", "orders", flag)
    assert (code, out) == (2, "")
    assert "already has a baseline" in err


# --- The declaration ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "option",
    [
        'schema = { id = "int64" }',
        "rounding = { amount = 1 }",
        "row_order = true",
        "column_order = true",
        "nan_is_null = false",
        "column_fingerprints = false",
    ],
)
def test_a_changed_declaration_is_an_error_until_it_is_accepted(run: Any, option: str) -> None:
    table = pa.table({"id": pa.array([1, 2], pa.int32()), "amount": [2.5, 3.5]})
    pq.write_table(table, "orders.parquet")
    plain = '[snapshots.orders]\nsource = "orders.parquet"\n'
    declare(plain)
    assert run("freeze", "orders")[0] == 0
    # First an option that the file adds, then the same one removed from it.
    for text in (plain + option, plain):
        declare(text)
        code, out, err = run("verify", "orders")
        assert (code, out) == (2, "")
        assert f"disagrees with its baseline on: {option.split(' ', maxsplit=1)[0]}. " in err
        assert err.endswith("Run: icecrown accept orders\n")
        assert run("accept", "orders")[0] == 0
        assert run("verify", "orders")[0] == 0


def test_a_frozen_copy_follows_the_declaration_when_accepted(run: Any) -> None:
    copy = Path(".icecrown/frozen/orders.parquet")
    stored = f"  baseline: {BASELINE}\n  frozen copy: {copy}\n"
    declare(f"{ORDERS}frozen_copy = true\n")
    assert run("freeze", "orders")[1].endswith(stored)
    copy.unlink()  # as in a clone
    assert run("verify", "orders")[0] == 0
    assert run("accept", "orders")[1].endswith(stored)
    assert copy.exists()
    declare(ORDERS)
    assert run("verify", "orders")[0] == 0
    assert "frozen copy:" not in run("accept", "orders")[1]
    assert not copy.exists()


def test_a_baseline_without_columns_does_not_say_whether_they_have_fingerprints(run: Any) -> None:
    pq.write_table(pa.table({}), "orders.parquet")
    text = '[snapshots.orders]\nsource = "orders.parquet"\ncolumn_fingerprints = false\n'
    declare(text)
    assert run("freeze", "orders")[0] == 0
    assert run("verify", "orders")[0] == 0


def test_a_relative_path_starts_at_the_folder_of_the_file(
    run: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write("id\n1\n", "data.bin")
    declare(f'{ORDERS}[snapshots.prefixed]\nsource = "csv:data.bin"\n')
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    for config in (tmp_path / "icecrown.toml", Path("..") / "icecrown.toml"):
        for name in ("orders", "prefixed"):
            command = "accept" if (tmp_path / f".icecrown/snapshots/{name}.json").exists() else None
            assert run(command or "freeze", name, "--config", str(config))[0] == 0
            assert run("verify", name, "--config", str(config))[0] == 0
    assert list(elsewhere.iterdir()) == []


def test_a_database(run: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("sqlalchemy")
    path = tmp_path / "shop.db"
    with closing(sqlite3.connect(path)) as connection:
        connection.executescript("CREATE TABLE sales (id INTEGER); INSERT INTO sales VALUES (1);")
    write("SELECT id FROM sales ORDER BY id", "sales.sql")
    declare(
        '[snapshots.table]\nsource = "sql:sales"\nurl_env = "SHOP_URL"\n'
        '[snapshots.query]\nsource = "sales.sql"\nurl_env = "SHOP_URL"\nrow_order = true\n'
    )
    code, _, err = run("freeze", "table")
    assert code == 2
    assert "SHOP_URL is not set" in err
    monkeypatch.setenv("SHOP_URL", f"sqlite:///{path}")
    for name in ("table", "query"):
        assert run("freeze", name)[0] == 0
        assert run("verify", name) == (0, f"{name}: match. 1 row.\n", "")
    monkeypatch.setenv("SHOP_URL", f"sqlite:///{tmp_path / SECRET / 'gone.db'}")
    code, out, err = run("verify", "table")
    assert (code, out) == (4, "")
    assert SECRET not in err


# --- The schema diff ----------------------------------------------------------------------------


@pytest.fixture(params=[False, True], ids=["plain", "color"])
def color(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Run the test also where the environment asks for colours, which no report has."""
    if request.param:
        monkeypatch.setenv("FORCE_COLOR", "1")


@pytest.mark.usefixtures("color")
@pytest.mark.parametrize(
    ("after", "report", "code", "strict"),
    [
        ("id,amount\n1,2.5\n", "schema: equal.\n", 0, 0),
        (
            "id,amount,channel\n1,2.5,web\n",
            "schema: compatible. 1 warning.\n  added (warning): channel\n",
            0,
            1,
        ),
        ("id\n1\n", "schema: breaking. 1 breaking change.\n  removed: amount\n", 1, 1),
    ],
    ids=["equal", "warning", "breaking"],
)
def test_diff_schema_in_both_forms(
    run: Any, after: str, report: str, code: int, strict: int
) -> None:
    write("id,amount\n1,2.5\n", "before.csv")
    assert run("freeze", "orders")[0] == 0
    write(after)
    assert run("diff", "--schema", "orders") == (code, report, "")
    assert run("diff", "--schema", "orders", "--strict") == (strict, report, "")
    assert run("diff", "orders", "--schema", "-q", "--strict") == (strict, "", "")
    # Two references need no configuration file, and do not read one.
    declare("not TOML")
    assert run("diff", "--schema", "before.csv", "orders.csv") == (code, report, "")
    Path("icecrown.toml").unlink()
    assert run("diff", "--schema", "before.csv", "orders.csv", "--strict") == (strict, report, "")
    assert run("diff", "--schema", "--quiet", "before.csv", "orders.csv") == (code, "", "")


def test_a_note_never_counts_as_drift(run: Any) -> None:
    declare('[snapshots.orders]\nsource = "orders.parquet"\n')
    pq.write_table(pa.table({"id": pa.array([1], pa.int32())}), "orders.parquet")
    assert run("freeze", "orders")[0] == 0
    pq.write_table(pa.table({"id": [1, None]}), "orders.parquet")
    report = (
        "schema: compatible. 2 notes.\n"
        "  note: id storage was int32, now int64\n"
        "  note: id holds nulls now, and held none\n"
    )
    assert run("diff", "--schema", "orders", "--strict") == (0, report, "")


@pytest.mark.usefixtures("color")
def test_diff_schema_and_its_errors(run: Any) -> None:
    code, out, err = run("diff", "--schema", "orders")
    assert (code, out) == (3, "")
    assert "orders" in err
    code, out, err = run("diff", "--schema", "gone")
    assert (code, out) == (2, "")
    assert 'There is no snapshot "gone"' in err
    code, out, err = run("diff", "--schema", "orders.csv", "gone.csv")
    assert (code, out) == (4, "")
    assert "gone.csv" in err
    assert run("freeze", "orders")[0] == 0
    declare(f"{ORDERS}nan_is_null = false\n")
    code, out, err = run("diff", "--schema", "orders")
    assert (code, out) == (2, "")
    assert "nan_is_null" in err
    declare(ORDERS)
    Path("orders.csv").unlink()
    code, out, err = run("diff", "--schema", "orders")
    assert (code, out) == (4, "")


def test_diff_schema_starts_at_the_folder_of_the_file(
    run: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert run("freeze", "orders")[0] == 0
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    given = ("diff", "--schema", "orders", "--config", str(Path("..") / "icecrown.toml"))
    assert run(*given) == (0, "schema: equal.\n", "")


def test_diff_schema_takes_the_variable_of_each_form(
    run: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("sqlalchemy")
    path = tmp_path / "shop.db"
    with closing(sqlite3.connect(path)) as connection:
        connection.executescript("CREATE TABLE sales (id INTEGER); INSERT INTO sales VALUES (1);")
    declare('[snapshots.sales]\nsource = "sql:sales"\nurl_env = "SHOP_URL"\n')
    monkeypatch.delenv("ICECROWN_DB_URL", raising=False)
    monkeypatch.setenv("SHOP_URL", f"sqlite:///{path}")
    assert run("freeze", "sales")[0] == 0
    assert run("diff", "--schema", "sales") == (0, "schema: equal.\n", "")
    code, _, err = run("diff", "--schema", "sql:sales", "sql:sales")
    assert code == 2
    assert "ICECROWN_DB_URL is not set" in err
    monkeypatch.setenv("ICECROWN_DB_URL", f"sqlite:///{path}")
    assert run("diff", "--schema", "sql:sales", "sql:sales") == (0, "schema: equal.\n", "")


# --- The row diff -------------------------------------------------------------------------------

PARQUET = '[snapshots.orders]\nsource = "orders.parquet"\nfrozen_copy = true\n'
# Neither a key nor a value of these tables is part of a name, a count or the size of a move.
KEY, VALUE = "k-7731", 5150.0
BEFORE = pa.table({"id": ["a", KEY, "c"], "amount": [1.0, VALUE, 3.0], "a=b": [1.0, 2.0, 3.0]})


def save(table: pa.Table, path: str = "orders.parquet") -> None:
    pq.write_table(table, path)


def with_column(name: str, values: list[Any], table: pa.Table = BEFORE) -> pa.Table:
    return table.set_column(table.column_names.index(name), name, pa.array(values))


@pytest.mark.usefixtures("color")
@pytest.mark.parametrize(
    ("after", "report", "code", "strict"),
    [
        (BEFORE, "diff: equal. 3 rows.\n", 0, 0),
        (
            BEFORE.append_column("channel", pa.array(["x", "y", "z"])),
            "diff: equal. 3 rows.\n  added (warning): channel\n",
            0,
            1,
        ),
        (
            with_column("amount", [1.004, VALUE + 4.5, 3.0]).slice(0, 2),
            (
                "diff: different. 1 row removed, 1 row changed. 3 rows before, 2 rows after.\n"
                "  changed amount: 1 row, largest move 4.5\n"
                "  within tolerance: 1 row\n"
            ),
            1,
            1,
        ),
        (
            BEFORE.drop_columns(["id"]),
            (
                "diff: different. 3 rows before, 3 rows after.\n  removed: id\n"
                "  note: the rows were not compared, because these key columns are not on both "
                "sides with the same type: id\n"
            ),
            1,
            1,
        ),
    ],
    ids=["equal", "warning", "changed", "uncompared"],
)
def test_diff_in_both_forms(run: Any, after: pa.Table, report: str, code: int, strict: int) -> None:
    declare(f'{PARQUET}key = ["id"]\ntolerances = {{ amount = {{ absolute = 0.01 }} }}\n')
    save(BEFORE)
    save(BEFORE, "before.parquet")
    assert run("freeze", "orders")[0] == 0
    save(after)
    assert run("diff", "orders") == (code, report, "")
    assert run("diff", "orders", "--strict") == (strict, report, "")
    assert run("diff", "--strict", "orders", "--quiet") == (strict, "", "")
    # Two references need no configuration file, and do not read one.
    declare("not TOML")
    keyed = ("diff", "before.parquet", "orders.parquet", "--key", "id")
    given = (*keyed, "--absolute-tolerance", "amount=0.01")
    assert run(*given) == (code, report, "")
    assert run(*given, "--strict") == (strict, report, "")
    assert run(*given, "-q") == (code, "", "")


def test_diff_without_a_key_counts_rows(run: Any) -> None:
    declare(PARQUET)
    save(BEFORE)
    save(BEFORE, "before.parquet")
    assert run("freeze", "orders")[0] == 0
    save(with_column("amount", [1.0, VALUE, 9.0]))
    report = (
        "diff: different. 1 row appeared, 1 row disappeared. 3 rows before, 3 rows after.\n"
        "  note: without a key, rows are only counted; a key tells which rows changed\n"
    )
    assert run("diff", "orders", "--strict") == (1, report, "")
    assert run("diff", "before.parquet", "orders.parquet") == (1, report, "")


def test_the_flags_of_two_references(run: Any) -> None:
    region = pa.array(["n", "n", "s"])
    save(BEFORE.append_column("region", region), "a.parquet")
    after = with_column("a=b", [1.1, 2.0, 3.0], with_column("amount", [1.004, float("nan"), 3.0]))
    save(after.append_column("region", region), "b.parquet")
    save(with_column("amount", [1.0, None, 3.0]).append_column("region", region), "c.parquet")

    def changed(before: str, *flags: str) -> list[str]:
        _, out, err = run("diff", before, "b.parquet", "--key", "id", "--key", "region", *flags)
        assert err == ""
        lines = [line.split(",")[0] for line in out.splitlines()]
        return [line for line in lines if line.startswith("  changed")]

    both = ["  changed amount: 2 rows", "  changed a=b: 1 row"]
    one = ["  changed amount: 1 row", "  changed a=b: 1 row"]
    assert changed("a.parquet") == both
    assert changed("a.parquet", "--rounding", "amount=2") == one
    assert changed("a.parquet", "--relative-tolerance", "amount=0.01") == one
    # The last sign ends the name. The row is changed all the same, by its amount.
    assert changed("a.parquet", "--absolute-tolerance", "a=b=0.11") == both[:1]
    # One tolerance of each kind for one column, and the values pass the first or the second.
    limits = ("--absolute-tolerance", "amount=0.0001", "--relative-tolerance", "amount=0.01")
    assert changed("a.parquet", *limits) == one
    # A NaN in the place of a null.
    assert changed("c.parquet", "--rounding", "amount=2") == ["  changed a=b: 1 row"]
    assert changed("c.parquet", "--rounding", "amount=2", "--nan-is-value") == one


ROW_FLAGS = [
    ["--key", "id"],
    ["--absolute-tolerance", "amount=1"],
    ["--relative-tolerance", "amount=1"],
    ["--rounding", "amount=1"],
    ["--nan-is-value"],
]


@pytest.mark.usefixtures("color")
@pytest.mark.parametrize("flag", ROW_FLAGS, ids=lambda flag: flag[0])
def test_the_flags_of_the_rows_are_for_two_references(run: Any, flag: list[str]) -> None:
    code, out, err = run("diff", "orders", *flag)
    assert (code, out) == (2, "")
    assert f"error: {flag[0]}: only for two references" in err
    assert "icecrown.toml declares these" in err
    code, out, err = run("diff", "orders", "--schema", *flag)
    assert (code, out) == (2, "")
    code, out, err = run("diff", "orders.csv", "orders.csv", "--schema", *flag)
    assert (code, out) == (2, "")
    assert f"error: {flag[0]}: not with --schema" in err


@pytest.mark.usefixtures("color")
@pytest.mark.parametrize(
    ("flags", "problem"),
    [
        (["--absolute-tolerance", "amount"], "--absolute-tolerance: 'amount' is not of the form"),
        (["--absolute-tolerance", "0.01"], "--absolute-tolerance: '0.01' is not of the form"),
        (["--relative-tolerance", "amount="], "--relative-tolerance: 'amount=' is not of the"),
        (["--relative-tolerance", "amount=1%"], "--relative-tolerance: 'amount=1%' is not of"),
        (["--absolute-tolerance", "amount=-1"], "--absolute-tolerance: The absolute tolerance is"),
        (["--relative-tolerance", "amount=nan"], "--relative-tolerance: The relative tolerance"),
        (["--absolute-tolerance", "amount=inf"], "--absolute-tolerance: The absolute tolerance"),
        (["--rounding", "amount"], "--rounding: 'amount' is not of the form COLUMN=PLACES"),
        (["--rounding", "amount=1.5"], "--rounding: 'amount=1.5' is not of the form"),
        (["--rounding", "amount=16"], '--rounding: The rounding of column "amount" is 16'),
        (
            ["--rounding", "amount=1", "--rounding", "amount=2"],
            "--rounding: the column 'amount' is",
        ),
        (["--absolute-tolerance", "a=1"] * 2, "--absolute-tolerance: the column 'a' is given tw"),
        (["--relative-tolerance", "a=1"] * 2, "--relative-tolerance: the column 'a' is given tw"),
        (["--key", "id", "--key", "id"], "The option key names a column more than once"),
        (["--absolute-tolerance", "amount=1"], "The option tolerances is given without a key"),
        (["--key", "id", "--rounding", "gone=1"], "names the column 'gone', which neither side"),
        (["--key", "amount", "--absolute-tolerance", "amount=1"], "names the key column 'amount'"),
    ],
)
def test_a_flag_that_cannot_be_used(run: Any, flags: list[str], problem: str) -> None:
    save(BEFORE)
    code, out, err = run("diff", "orders.parquet", "orders.parquet", *flags)
    assert (code, out) == (2, "")
    assert problem in err
    assert "Traceback" not in err


def test_a_number_is_the_one_that_is_written() -> None:
    # More digits than a float holds.
    given = _arguments.absolute_tolerance("a=0.12345678901234567890123")
    assert given == ("a", Decimal("0.12345678901234567890123"))


@pytest.mark.usefixtures("color")
@pytest.mark.parametrize("declared", ["", "frozen_copy = true\n"])
def test_diff_without_a_frozen_copy(run: Any, declared: str) -> None:
    assert run("freeze", "orders")[0] == 0
    # Declared or not, as in a clone: the baseline does not say whether there was a copy.
    declare(f"{ORDERS}{declared}")
    code, out, err = run("diff", "orders")
    assert (code, out) == (2, "")
    copy = Path(".icecrown/frozen/orders.parquet")
    assert f'No frozen copy for snapshot "orders": there is no file {copy}. Without' in err
    assert "icecrown verify orders tells only whether the data matches, and which columns" in err
    assert "frozen_copy = true in icecrown.toml" in err
    assert "Run: icecrown accept orders" in err
    assert "icecrown diff BEFORE AFTER" in err
    assert err.count("\n") == 1
    # The way that it names.
    declare(f"{ORDERS}frozen_copy = true\n")
    assert run("accept", "orders")[0] == 0
    assert run("diff", "orders") == (0, "diff: equal. 2 rows.\n", "")


def test_diff_without_a_frozen_copy_or_column_fingerprints(run: Any) -> None:
    declare(f"{ORDERS}column_fingerprints = false\n")
    assert run("freeze", "orders")[0] == 0
    code, _, err = run("diff", "orders")
    assert code == 2
    assert "tells only whether the data matches. To compare" in err


def test_diff_and_the_other_errors_of_a_snapshot(run: Any) -> None:
    assert run("diff", "gone")[0] == 2
    assert run("diff", "orders")[0] == 3
    declare(f"{ORDERS}frozen_copy = true\n")
    assert run("freeze", "orders")[0] == 0
    declare(f"{ORDERS}frozen_copy = true\nrow_order = true\n")
    code, out, err = run("diff", "orders")
    assert (code, out) == (2, "")
    assert "disagrees with its baseline on: row_order" in err
    declare(f"{ORDERS}frozen_copy = true\n")
    Path(".icecrown/frozen/orders.parquet").write_bytes(b"not Parquet")
    code, out, err = run("diff", "orders")
    assert (code, out) == (2, "")
    assert "cannot be read as a Parquet file" in err
    assert run("accept", "orders")[0] == 0
    Path("orders.csv").unlink()
    assert run("diff", "orders")[0] == 4


def test_a_baseline_does_not_record_the_key_and_the_tolerances(run: Any) -> None:
    save(BEFORE)
    declare(PARQUET)
    assert run("freeze", "orders")[0] == 0
    recorded = BASELINE.read_bytes()
    keyed = f'{PARQUET}key = ["id"]\ntolerances = {{ amount = {{ absolute = 1 }} }}\n'
    for text in (keyed, PARQUET):
        declare(text)
        assert run("verify", "orders")[0] == 0
        assert run("diff", "orders")[0] == 0
        assert run("diff", "orders", "--schema")[0] == 0
        assert run("accept", "orders")[0] == 0
        assert BASELINE.read_bytes() == recorded


@pytest.mark.parametrize("key", ["", 'key = ["id"]\n'], ids=["without-key", "key"])
@pytest.mark.parametrize("nan_is_null", [True, False])
@pytest.mark.parametrize(
    ("values", "same"),
    [([1.004, None], True), ([1.0, float("nan")], None), ([1.1, None], False)],
    ids=["rounded", "nan", "changed"],
)
def test_diff_agrees_with_verify(
    run: Any, values: list[Any], same: bool | None, nan_is_null: bool, key: str
) -> None:
    option = f"nan_is_null = {str(nan_is_null).lower()}\n"
    declare(f"{PARQUET}{key}{option}rounding = {{ amount = 2 }}\n")
    save(pa.table({"id": [1, 2], "amount": [1.0, None]}))
    assert run("freeze", "orders")[0] == 0
    save(pa.table({"id": [1, 2], "amount": values}))
    code = 0 if (nan_is_null if same is None else same) else 1
    assert run("verify", "orders")[0] == code
    assert run("diff", "orders")[0] == code


TOLERANT = 'key = ["id"]\ntolerances = { amount = { absolute = 0.01 } }\n'


def test_verify_applies_the_declared_tolerances(run: Any) -> None:
    declare(f"{PARQUET}{TOLERANT}")
    save(BEFORE)
    assert run("freeze", "orders")[0] == 0
    save(with_column("amount", [1.004, VALUE, 3.0]))
    report = "orders: match. 3 rows.\n  within tolerance: 1 row\n"
    assert run("verify", "orders") == (0, report, "")
    save(with_column("amount", [1.004, VALUE, 7.5]))
    report = (
        "orders: drift. 1 row changed. 3 rows before, 3 rows after.\n"
        "  changed amount: 1 row, largest move 4.5\n"
        "  within tolerance: 1 row\n"
    )
    assert run("verify", "orders") == (1, report, "")


def test_verify_without_a_copy_says_that_no_tolerance_was_applied(run: Any) -> None:
    declare(f"{PARQUET}{TOLERANT}")
    save(BEFORE)
    assert run("freeze", "orders")[0] == 0
    Path(".icecrown/frozen/orders.parquet").unlink()
    assert run("verify", "orders") == (0, "orders: match. 3 rows.\n", "")
    save(with_column("amount", [1.004, VALUE, 3.0]))
    code, out, err = run("verify", "orders")
    assert (code, err) == (1, "")
    assert out.startswith(
        "orders: drift. 3 rows, as in the baseline.\n"
        "  changed: amount\n"
        '  note: the tolerances were not applied. No frozen copy for snapshot "orders": '
    )


def test_a_key_alone_is_no_matter_of_verify(run: Any) -> None:
    declare(f'{PARQUET}key = ["id"]\n')
    save(BEFORE)
    assert run("freeze", "orders")[0] == 0
    save(with_column("amount", [1.004, VALUE, 3.0]))
    drift = "orders: drift. 3 rows, as in the baseline.\n  changed: amount\n"
    assert run("verify", "orders") == (1, drift, "")


def test_tolerances_without_a_copy_are_warned_of(run: Any) -> None:
    save(BEFORE)
    bare = PARQUET.replace("frozen_copy = true\n", "")
    declare(f"{bare}{TOLERANT}")
    for command in ("freeze", "accept"):
        code, out, err = run(command, "orders")
        assert (code, err) == (0, "")
        (warning,) = [line for line in out.splitlines() if line.startswith("  warning: ")]
        assert "frozen_copy = true" in warning
        assert warning.endswith("run: icecrown accept orders")
    # Nothing moved, so there is nothing to commit, and the warning is the last line.
    code, out, _ = run("accept", "orders")
    first, _, last = out.splitlines()
    assert first.endswith(" The baseline is the same as before.")
    assert last.startswith("  warning: ")
    save(with_column("amount", [1.0, VALUE, 9.0]))
    code, out, _ = run("accept", "orders")
    assert (code, out.splitlines()[-2:]) == (0, [last, COMMIT.rstrip("\n")])
    assert run("accept", "orders", "--quiet") == (0, "", "")
    for text in (f"{PARQUET}{TOLERANT}", bare, f'{bare}key = ["id"]\n'):
        declare(text)
        code, out, _ = run("accept", "orders")
        assert (code, "warning" in out) == (0, False)


@pytest.mark.usefixtures("color")
@pytest.mark.parametrize("form", [None, *_command.FORMS])
def test_no_output_holds_a_key_or_a_value(run: Any, form: str | None) -> None:
    chosen = ("--format", form) if form else ()
    declare(f"{PARQUET}{TOLERANT}")
    save(BEFORE)
    save(BEFORE, "before.parquet")
    assert run("freeze", "orders")[0] == 0
    texts = []
    for after in (
        with_column("amount", [1.0, VALUE + 1, 3.0]),
        BEFORE.slice(0, 1),
        with_column("id", [KEY, KEY, "c"]),
        with_column("id", ["a", None, "c"]),
        with_column("amount", ["x", str(VALUE), "y"]),
    ):
        save(after)
        texts += run("verify", "orders", *chosen)[1:]
        texts += run("diff", "orders", *chosen)[1:]
        texts += run("diff", "before.parquet", "orders.parquet", "--key", "id", *chosen)[1:]
        texts += run("diff", "before.parquet", "orders.parquet", *chosen)[1:]
    # A tolerance on a text column, and a declared type that the values do not fit.
    flags = ("--key", "id", "--absolute-tolerance", "amount=1")
    save(after, "before.parquet")
    texts += run("diff", "before.parquet", "orders.parquet", *flags, *chosen)[1:]
    text = "".join(texts)
    for part in ("different", "is not unique", "is null", "retyped", "can have a tolerance"):
        assert part in text
    assert KEY not in text
    assert "515" not in text


def test_diff_starts_at_the_folder_of_the_file(
    run: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    declare(f"{ORDERS}frozen_copy = true\n")
    assert run("freeze", "orders")[0] == 0
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    given = ("diff", "orders", "--config", str(Path("..") / "icecrown.toml"))
    assert run(*given) == (0, "diff: equal. 2 rows.\n", "")


def test_diff_takes_the_variable_of_each_form(
    run: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("sqlalchemy")
    path = tmp_path / "shop.db"
    with closing(sqlite3.connect(path)) as connection:
        connection.executescript("CREATE TABLE sales (id INTEGER); INSERT INTO sales VALUES (1);")
    declare('[snapshots.sales]\nsource = "sql:sales"\nurl_env = "SHOP_URL"\nfrozen_copy = true\n')
    monkeypatch.delenv("ICECROWN_DB_URL", raising=False)
    monkeypatch.setenv("SHOP_URL", f"sqlite:///{path}")
    assert run("freeze", "sales")[0] == 0
    assert run("diff", "sales") == (0, "diff: equal. 1 row.\n", "")
    assert run("diff", "sql:sales", "sql:sales")[0] == 2
    monkeypatch.setenv("ICECROWN_DB_URL", f"sqlite:///{path}")
    assert run("diff", "sql:sales", "sql:sales") == (0, "diff: equal. 1 row.\n", "")


def test_a_control_character_in_a_reference_is_escaped(run: Any) -> None:
    for arguments in (["\x1b[31m.csv", "orders.csv"], ["\x1b[31m"], ["a", "b", "\x1b[31m"]):
        code, out, err = run("diff", "--schema", *arguments)
        assert code in {2, 4}
        assert out == ""
        assert "\x1b" not in err


# --- The form of the report, and its file -------------------------------------------------------

REFERENCES = ("diff", "before.parquet", "orders.parquet", "--key", "id")


@pytest.fixture
def drifted(run: Any) -> None:
    """Freeze a snapshot, then change a value, drop a row and add a column."""
    declare(f"{PARQUET}{TOLERANT}")
    save(BEFORE)
    save(BEFORE, "before.parquet")
    assert run("freeze", "orders")[0] == 0
    after = with_column("amount", [1.0, VALUE + 4.5, 3.0])
    save(after.append_column("channel", pa.array(["x", "y", "z"])).slice(0, 2))


@pytest.mark.usefixtures("color", "drifted")
@pytest.mark.parametrize(
    ("command", "code", "first", "heading", "result"),
    [
        (
            ("verify", "orders"),
            1,
            "orders: drift. 1 row removed, 1 row changed. 3 rows before, 2 rows after.",
            "`orders` verify: drift",
            ("verify", "orders", "drift"),
        ),
        (
            ("diff", "orders"),
            1,
            "diff: different. 1 row removed, 1 row changed. 3 rows before, 2 rows after.",
            "`orders` diff: different",
            ("diff", "orders", "different"),
        ),
        (
            REFERENCES,
            1,
            "diff: different. 1 row removed, 1 row changed. 3 rows before, 2 rows after.",
            "diff: different",
            ("diff", None, "different"),
        ),
        (
            ("diff", "--schema", "orders"),
            0,
            "schema: compatible. 1 warning.",
            "`orders` schema: compatible",
            ("schema", "orders", "compatible"),
        ),
    ],
    ids=["verify", "snapshot", "references", "schema"],
)
def test_each_form_on_the_output_and_in_a_file(
    run: Any,
    command: tuple[str, ...],
    code: int,
    first: str,
    heading: str,
    result: tuple[str | None, ...],
) -> None:
    console = run(*command)
    texts = {form: run(*command, "--format", form)[1] for form in _command.FORMS}
    assert console == (code, texts["console"], "")
    assert texts["console"].startswith(f"{first}\n")
    assert texts["markdown"].startswith(f"### {heading}\n\n")
    (found,) = json.loads(texts["json"])["results"]
    assert (found["check"], found["snapshot"], found["outcome"]) == result
    assert found["passed"] is (code == 0)
    for form, text in texts.items():
        given = (*command, "--format", form, "--output", "report.txt")
        write("an older and longer report\n" * 500, "report.txt")
        assert run(*given) == console
        assert Path("report.txt").read_bytes() == text.encode()
        Path("report.txt").unlink()
        assert run(*given, "--quiet") == (code, "", "")
        assert Path("report.txt").read_bytes() == text.encode()


@pytest.mark.usefixtures("drifted")
@pytest.mark.parametrize("form", _command.FORMS)
@pytest.mark.parametrize("command", [("verify", "orders"), ("diff", "orders"), REFERENCES])
def test_keys_and_values_on_request(run: Any, command: tuple[str, ...], form: str) -> None:
    given = (*command, "--show-values", "--format", form)
    texts = [run(*given)[1], run(*given, "--output", "report.txt")[1]]
    texts.append(Path("report.txt").read_text("utf-8"))
    for text in texts:
        assert KEY in text
        assert str(VALUE) in text
    assert texts[2] == texts[0]


def test_values_are_refused_beside_a_schema(run: Any) -> None:
    code, out, err = run("diff", "--schema", "orders", "--show-values")
    assert (code, out) == (2, "")
    assert "error: --show-values: not with --schema" in err


def test_a_strict_warning_is_no_pass_in_json(run: Any) -> None:
    write("id,amount,channel\n1,2.5,web\n", "after.csv")
    given = ("diff", "orders.csv", "after.csv", "--schema", "--format", "json")
    for flags, passed in (((), True), (("--strict",), False)):
        code, out, _ = run(*given, *flags)
        report = json.loads(out)
        assert (code == 0, report["passed"], report["results"][0]["passed"]) == (passed,) * 3


def test_the_file_is_utf_8_and_as_safe_as_the_output(run: Any) -> None:
    save(pa.table({"größe\x1b[2K\n数量": [1]}))
    save(pa.table({"id": [1]}), "before.parquet")
    for form in _command.FORMS:
        given = ("diff", "--schema", "before.parquet", "orders.parquet", "--format", form)
        _, out, _ = run(*given)
        run(*given, "--output", "report.txt")
        data = Path("report.txt").read_bytes()
        assert data == out.encode()
        assert data.endswith(b"\n")
        assert b"\r" not in data
        assert b"\x1b" not in data
        assert ("größe".encode() in data) is (form != "json")  # which is ASCII


def test_the_file_starts_at_the_working_directory(
    run: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert run("freeze", "orders")[0] == 0
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    config = str(Path("..") / "icecrown.toml")
    assert run("verify", "orders", "--config", config, "--output", "report.txt")[0] == 0
    assert (elsewhere / "report.txt").read_text("utf-8") == "orders: match. 2 rows.\n"


def test_an_error_leaves_the_file_as_it_is(run: Any) -> None:
    report = Path("report.txt")
    given = ("verify", "orders", "--output", str(report))
    assert run(*given)[0] == 3
    assert not report.exists()
    assert run("freeze", "orders")[0] == 0
    write("old\n", str(report))
    Path("orders.csv").unlink()
    assert run(*given)[0] == 4
    declare("not TOML")
    assert run(*given)[0] == 2
    assert report.read_text("utf-8") == "old\n"


@pytest.mark.parametrize("path", [str(Path("missing") / "report.md"), ".", URL])
def test_a_file_that_cannot_be_written(run: Any, path: str) -> None:
    assert run("freeze", "orders")[0] == 0
    write("id\n1\n")
    drift = run("verify", "orders")[1]
    for flags, shown in (((), drift), (("--quiet",), "")):
        code, out, err = run("verify", "orders", "--output", path, *flags)
        assert (code, out) == (2, shown)
        place = "(a URL, not shown)" if path == URL else path
        assert err.startswith(f"icecrown: error: The report cannot be written to {place} (")
        assert err.count("\n") == 1
        assert "the store folder" not in err
        assert SECRET not in err


def test_the_error_of_a_write_keeps_no_password() -> None:
    outcome = _command.Outcome(_command.ExitCode.MATCH, ())
    with pytest.raises(_errors.OptionError) as caught:
        _command.deliver(outcome, "console", Path(URL), values=False, quiet=True)
    assert SECRET not in str(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None


# --- Errors and exit codes ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "arguments",
    [
        [],
        ["thaw"],
        ["verify"],
        ["verify", "orders", "more"],
        ["status", "orders"],
        ["verify", "orders", "--conf", "icecrown.toml"],
        ["verify", "orders", "--qui"],
        ["--vers"],
        ["diff"],
        ["diff", "--schema"],
        ["diff", "--schema", "a.csv", "b.csv", "c.csv"],
        ["diff", "--schema", "a.csv", "b.csv", "--config", "icecrown.toml"],
        ["diff", "a.csv", "b.csv", "--config", "icecrown.toml"],
        ["verify", "orders", "--strict"],
        ["verify", "orders", "--key", "id"],
        ["verify", "orders", "--format", "xml"],
        ["verify", "orders", "--output"],
        ["diff", "--schema", "orders", "--show-values"],
        ["diff", "--schema", "a.csv", "b.csv", "--show-values"],
        *(
            [*command, *flag]
            for command in (["freeze", "orders"], ["accept", "orders"], ["status"])
            for flag in (["--format", "json"], ["--output", "report.txt"], ["--show-values"])
        ),
    ],
)
def test_a_usage_error(run: Any, arguments: Sequence[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FORCE_COLOR", "1")  # argparse follows it from Python 3.14 on
    code, out, err = run(*arguments)
    assert (code, out) == (2, "")
    assert err.startswith("usage: icecrown")
    assert "error: " in err


@pytest.mark.parametrize(
    "arguments",
    [
        ["--url", URL, "verify", "orders"],
        ["verify", "--url", URL, "orders"],
        ["verify", "orders", f"--url={URL}"],
        ["verify", URL],
        ["verify", URL.replace(SECRET, f"a b@{SECRET}")],
        ["verify", "orders", "--config", URL],
        ["status", f"--config={URL}"],
        ["diff", "--schema", URL],
        ["diff", "--schema", URL, "orders.csv"],
        ["diff", "--schema", "orders.csv", URL],
        ["diff", "--schema", "orders.csv", "orders.csv", URL],
        ["diff", "--schema", "orders", "--config", URL],
        ["diff", URL],
        ["diff", URL, "orders.csv"],
        ["diff", "orders.csv", "orders.csv", "--key", URL],
        ["diff", "orders.csv", "orders.csv", "--rounding", URL],
        ["diff", "orders.csv", "orders.csv", "--rounding", f"{URL}=1"],
        ["diff", "orders.csv", "orders.csv", *["--absolute-tolerance", f"{URL}=1"] * 2],
        ["status", "--config", f"{URL}/{'x' * 300}"],  # the system refuses so long a name
    ],
)
def test_a_url_in_the_arguments_is_not_shown(run: Any, arguments: Sequence[str]) -> None:
    code, out, err = run(*arguments)
    assert (code, out) == (2, "")
    assert SECRET not in err


@pytest.mark.parametrize(
    "text",
    [
        f'[snapshots."{URL}"]\nsource = "orders.csv"\n',
        f'"{URL}" = 1\n',
        f'{ORDERS}"{URL}" = 1\n',
        f'{ORDERS}schema = {{ "{URL}" = "int" }}\n',
        f'{ORDERS}schema = {{ id = "{URL}" }}\n',
    ],
)
def test_a_url_in_the_file_is_not_shown(run: Any, text: str) -> None:
    declare(text)
    code, out, err = run("status")
    assert (code, out) == (2, "")
    assert err.startswith("icecrown: error: icecrown.toml: ")
    assert "(a URL, not shown)" in err
    assert SECRET not in err


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        (
            r"There is no file postgresql:\user:x@host\shop, so",
            "There is no file (a URL, not shown) so",
        ),
        (r"C:\data\icecrown.toml: Correct it", r"C:\data\icecrown.toml: Correct it"),
        ("C:/data/icecrown.toml: Correct it", "C:/data/icecrown.toml: Correct it"),
        ("a:b, c: /d and me@host", "a:b, c: /d and me@host"),
    ],
)
def test_what_counts_as_a_url(text: str, shown: str) -> None:
    assert _messages.without_urls(text) == shown


def test_a_long_text_is_searched_for_a_url_in_one_pass() -> None:
    text = "x" * 1_000_000  # a search from every character would take minutes
    assert _messages.without_urls(text) == text


def test_an_unknown_name(run: Any) -> None:
    declare("".join(f'[snapshots.s{number}]\nsource = "a.csv"\n' for number in range(12)))
    code, out, err = run("verify", "x\n\x1b[2K")
    assert (code, out) == (2, "")
    assert err.count("\n") == 1
    assert r'There is no snapshot "x\n\x1b[2K"' in err
    assert err.endswith("are: s0, s1, s2, s3, s4, s5, s6, s7, s8, s9, and 2 more.\n")


def test_a_missing_or_invalid_configuration_file(run: Any) -> None:
    for command in (["status"], ["verify", "orders"]):
        assert run(*command, "--config", "gone.toml")[0] == 2
    declare("nonsense")
    assert run("status")[0] == 2


@pytest.mark.parametrize("command", ["verify", "accept"])
def test_a_missing_baseline(run: Any, command: str) -> None:
    code, out, err = run(command, "orders")
    assert (code, out) == (3, "")
    assert err.startswith('icecrown: error: No baseline for snapshot "orders"')
    assert err.endswith("Run: icecrown freeze orders\n")
    assert not Path(".icecrown").exists()


def test_a_source_that_cannot_be_read_or_fingerprinted(run: Any) -> None:
    Path("orders.csv").unlink()
    code, out, err = run("freeze", "orders")
    assert (code, out) == (4, "")
    assert "There is no file orders.csv" in err
    pq.write_table(pa.table({"x": [[1]]}), "orders.parquet")
    declare('[snapshots.orders]\nsource = "orders.parquet"\n')
    assert run("freeze", "orders")[0] == 4


def test_every_error_of_the_library_has_its_code() -> None:
    others = {"BaselineNotFoundError": 3, "SourceError": 4, "UnsupportedDataError": 4}
    for name, kind in vars(_errors).items():
        if isinstance(kind, type):
            assert _command.explain(kind("why")) == (others.get(name, 2), "why")


def test_a_store_that_cannot_be_written(run: Any) -> None:
    write("a file where the folder belongs", ".icecrown")
    code, out, err = run("freeze", "orders")
    assert (code, out) == (2, "")
    assert err.startswith("icecrown: error: .icecrown")
    assert "The system refused to read or write a file (" in err


def test_an_error_of_the_system_without_a_path_or_a_text() -> None:
    code, message = _command.explain(OSError("only a text"))
    assert code == 2
    assert message.startswith("The system refused to read or write a file (OSError).")
    _, message = _command.explain(OSError(13, "why", "postgresql:/u:secret@h/.icecrown"))
    assert "secret" not in message


def test_an_unexpected_error_shows_its_class_alone(
    run: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_command, "load_config", raising(KeyError(SECRET)))
    code, out, err = run("status", "--quiet")
    assert (code, out) == (5, "")
    assert err.startswith("icecrown: error: Unexpected internal error (KeyError). ")
    assert err.endswith("https://github.com/Deluha/icecrown/issues\n")
    assert SECRET not in err


def test_an_interruption(run: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_command, "load_config", raising(KeyboardInterrupt()))
    assert run("status") == (130, "", "")


def test_the_user_guide_lists_every_exit_code() -> None:
    section = GUIDE.read_text("utf-8").partition("### Exit codes")[2].partition("\n### ")[0]
    assert re.findall(r"^\| (\d+) \|", section, re.MULTILINE) == [
        str(int(code)) for code in _command.ExitCode
    ]


# --- Output -------------------------------------------------------------------------------------


def test_the_report_is_bounded(run: Any) -> None:
    names = [f"c{number}" for number in range(11)]
    schema = ", ".join(f'{name} = "int64"' for name in names)
    declare(f"{ORDERS}schema = {{ {schema} }}\n")
    write(",".join(names) + "\n" + ",".join("1" * 11) + "\n")
    assert run("freeze", "orders")[0] == 0
    write(",".join(names) + "\n" + ",".join("x" * 11) + "\n")
    code, out, _ = run("verify", "orders")
    lines = out.splitlines()
    assert code == 1
    assert lines[1] == "  unfit: c0, c1, c2, c3, c4, c5, c6, c7, c8, c9, and 1 more"
    assert len(lines) == 13
    assert all(line.startswith("  note: ") for line in lines[2:12])
    assert lines[12] == "  note: and 1 more"


class Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


def test_a_terminal_shows_the_banner(monkeypatch: pytest.MonkeyPatch) -> None:
    def shown(*arguments: str) -> str:
        monkeypatch.setattr(sys, "stdout", Terminal())
        assert main(arguments) == 0
        assert isinstance(sys.stdout, Terminal)
        return sys.stdout.getvalue()

    banner = f"Project Icecrown {icecrown.__version__} - Gunship Battle\n"
    assert shown("status") == f"{banner}orders: no baseline\n"
    assert shown("status", "--quiet") == ""
    equal = ("diff", "--schema", "orders.csv", "orders.csv")
    assert shown(*equal) == f"{banner}schema: equal.\n"
    assert shown(*equal, "--format", "markdown") == "### schema: equal\n"
    assert shown(*equal, "--format", "json").startswith("{\n")
    to_file = (*equal, "--format", "markdown", "--output", "report.md")
    assert shown(*to_file) == f"{banner}schema: equal.\n"
    assert shown(*to_file, "--quiet") == ""
    assert Path("report.md").read_text("utf-8") == "### schema: equal\n"
    monkeypatch.setenv("NO_COLOR", "1")
    assert shown("status") == "orders: no baseline\n"


def test_a_name_that_the_encoding_of_the_output_lacks(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="cp1252", newline=""))
    _messages.say("größe, 数量\n")
    assert raw.getvalue().decode("cp1252") == "größe, \\u6570\\u91cf\\n\n"


def test_closed_streams(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    assert main(["status"]) == 0
    assert main(["verify", "orders"]) == 3
    with pytest.raises(SystemExit, match="0"):
        main(["--version"])


# --- The process --------------------------------------------------------------------------------

SCRIPT = [str(Path(sysconfig.get_path("scripts")) / "icecrown")]
MODULE = [sys.executable, "-m", "icecrown"]
FULL = Path("/dev/full")
needs_full = pytest.mark.skipif(not FULL.exists(), reason="only Linux has this device")


def start(*arguments: str, unbuffered: bool = False, **streams: Any) -> Any:
    """Run the command in a process that buffers its output, whatever this one was told."""
    environment = {name: text for name, text in os.environ.items() if name != "PYTHONUNBUFFERED"}
    if unbuffered:
        environment["PYTHONUNBUFFERED"] = "1"
    return subprocess.run([*MODULE, *arguments], env=environment, check=False, **streams)


@pytest.mark.parametrize("command", [SCRIPT, MODULE])
def test_the_installed_command(command: list[str]) -> None:
    def call(*arguments: str) -> tuple[int, str, str]:
        done = subprocess.run(
            [*command, *arguments], capture_output=True, encoding="utf-8", check=False
        )
        return done.returncode, done.stdout, done.stderr

    assert call("--version") == (0, f"icecrown {icecrown.__version__}\n", "")
    assert call("verify", "orders")[0] == 3
    assert call("freeze", "orders", "-q") == (0, "", "")
    write("id\n1\n")
    code, out, err = call("verify", "orders")
    assert (code, err) == (1, "")
    assert out.startswith("orders: drift. 1 row, 2 in the baseline.\n")
    assert "\x1b" not in out
    code, out, err = call()
    assert (code, out) == (2, "")
    assert "Traceback" not in err


@pytest.mark.parametrize(
    ("arguments", "code"), [(["verify", "orders"], 1), (["--version"], 0), (["--help"], 0)]
)
def test_a_closed_pipe_leaves_the_exit_code(run: Any, arguments: list[str], code: int) -> None:
    assert run("freeze", "orders")[0] == 0
    write("id\n1\n")
    reader, writer = os.pipe()
    os.close(reader)
    try:
        done = start(*arguments, stdout=writer, stderr=subprocess.PIPE)
    finally:
        os.close(writer)
    assert (done.returncode, done.stderr) == (code, b"")


@pytest.mark.parametrize(
    ("arguments", "code"),
    [
        (["thaw"], 2),
        (["verify", "unknown"], 2),
        (["verify", "orders"], 3),
        (["freeze", "gone"], 4),
    ],
)
def test_errors_that_nobody_reads_leave_the_exit_code(arguments: list[str], code: int) -> None:
    declare(f'{ORDERS}[snapshots.gone]\nsource = "gone.csv"\n')
    reader, writer = os.pipe()
    os.close(reader)
    try:
        assert start(*arguments, stderr=writer).returncode == code
    finally:
        os.close(writer)
    if FULL.exists():
        with FULL.open("wb") as full:
            assert start(*arguments, stderr=full).returncode == code


@needs_full
def test_no_stream_that_can_be_written() -> None:
    with FULL.open("wb") as full:
        assert start("--version", stdout=full, stderr=full).returncode == 2


@needs_full
@pytest.mark.parametrize("unbuffered", [False, True])
@pytest.mark.parametrize("argument", ["status", "--version", "--help"])
def test_an_output_that_cannot_be_written(argument: str, unbuffered: bool) -> None:
    with FULL.open("wb") as full:
        done = start(argument, unbuffered=unbuffered, stdout=full, stderr=subprocess.PIPE)
    assert done.returncode == 2
    assert done.stderr.startswith(b"icecrown: error: The system refused to read or write a file")
    assert done.stderr.count(b"\n") == 1


@needs_full
def test_a_link_or_a_device_is_written_in_place(run: Any) -> None:
    assert run("freeze", "orders")[0] == 0
    write("old\n", "target.txt")
    Path("link.txt").symlink_to("target.txt")
    given = ("verify", "orders", "--format", "markdown", "--output")
    report = "### `orders` verify: match\n\n2 rows.\n"
    assert run(*given, "link.txt")[0] == 0
    assert Path("link.txt").is_symlink()
    assert Path("target.txt").read_text("utf-8") == report
    done = start(*given, "/dev/stdout", stdout=subprocess.PIPE)
    assert (done.returncode, done.stdout.decode()) == (0, f"orders: match. 2 rows.\n{report}")
    code, out, err = run(*given, str(FULL))
    assert (code, out) == (2, "orders: match. 2 rows.\n")
    assert f"cannot be written to {FULL} (No space left on device). Free some space if" in err
