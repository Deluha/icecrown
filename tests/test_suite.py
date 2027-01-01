"""The commands without a name: every declared snapshot, one report and one exit code."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from icecrown import OptionError, _command, _suite
from icecrown.__main__ import main

if TYPE_CHECKING:
    from collections.abc import Callable

    from icecrown._command import Outcome
    from icecrown._config import Config, Snapshot

SECRET = "hunter2"  # noqa: S105  # not a password, but what must not be shown
URL = f"postgresql://user:{SECRET}@host/shop"
STORE = Path(".icecrown")
NAMES = ("orders", "ledger", "customers")  # not in the order of the alphabet
VALUE = 7125.5
MISSING = (
    f'No baseline for snapshot "customers": there is no file {STORE / "snapshots/customers.json"}. '
    "Freeze it first. Run: icecrown freeze customers"
)
ERROR = f"icecrown: error: customers: {MISSING}\n"
COMMANDS = ("freeze", "verify", "accept")

CONSOLE = """\
orders: match. 2 rows.
ledger: drift. 2 rows, as in the baseline.
  changed: amount
customers: error, exit code 3.
3 snapshots: 1 match, 1 drift (ledger), 1 error (customers).
"""
MARKDOWN = f"""\
### 3 snapshots: 1 match, 1 drift, 1 error

| Snapshot | Outcome |
|---|---|
| `orders` | match |
| `ledger` | drift |
| `customers` | error |

### `orders` verify: match

2 rows.

### `ledger` verify: drift

2 rows, as in the baseline.

- changed: `amount`

### `customers` verify: error

Exit code 3: `{MISSING}`
"""


@pytest.fixture(autouse=True)
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Work in a folder with three declared snapshots and their data."""
    monkeypatch.chdir(tmp_path)
    declare(*NAMES)
    for name in NAMES:
        save(name)


def declare(*names: str, more: str = "") -> None:
    tables = [f'[snapshots.{name}]\nsource = "{name}.parquet"\n{more}' for name in names]
    Path("icecrown.toml").write_text("".join(tables), encoding="utf-8")


def save(name: str, amount: float = 2.0) -> None:
    pq.write_table(pa.table({"id": [1, 2], "amount": [1.0, amount]}), f"{name}.parquet")


def baseline(name: str) -> Path:
    return STORE / "snapshots" / f"{name}.json"


@pytest.fixture
def mixed(run: Any) -> None:
    """Leave one snapshot that matches, one that drifted and one without a baseline."""
    assert run("freeze")[0] == 0
    save("ledger", VALUE)
    baseline("customers").unlink()


def failing(
    monkeypatch: pytest.MonkeyPatch, command: str, errors: dict[str, BaseException]
) -> None:
    """Make a command raise an error for some of the snapshots."""
    real: Callable[[Config, Snapshot], Outcome] = _command.GATE[command]

    def call(config: Config, snapshot: Snapshot) -> Outcome:
        if snapshot.name in errors:
            raise errors[snapshot.name]
        return real(config, snapshot)

    monkeypatch.setitem(_command.GATE, command, call)


# --- The combined report ------------------------------------------------------------------------


@pytest.mark.usefixtures("mixed")
def test_one_report_in_the_order_of_the_file(run: Any) -> None:
    assert run("verify") == (3, CONSOLE, ERROR)
    assert run("verify", "--format", "markdown") == (3, MARKDOWN, ERROR)
    code, text, err = run("verify", "--format", "json")
    assert (code, err) == (3, ERROR)
    report = json.loads(text)
    assert report["passed"] is False
    assert [
        (one["check"], one["snapshot"], one["outcome"], one["passed"], one["error"])
        for one in report["results"]
    ] == [
        ("verify", "orders", "match", True, None),
        ("verify", "ledger", "drift", False, None),
        ("verify", "customers", "error", False, {"exit_code": 3, "message": MISSING}),
    ]
    first, _, last = report["results"]
    assert last.keys() == first.keys()
    assert (last["rows"], last["keys"], last["columns"], last["findings"]) == (None, None, [], [])
    for form, shown in (("console", CONSOLE), ("markdown", MARKDOWN), ("json", text)):
        given = ("verify", "--format", form, "--output", "report.txt")
        assert run(*given) == (3, CONSOLE, ERROR)
        assert Path("report.txt").read_bytes() == shown.encode()
        Path("report.txt").unlink()
        assert run(*given, "--quiet") == (3, "", ERROR)
        assert Path("report.txt").read_bytes() == shown.encode()


@pytest.mark.usefixtures("mixed")
def test_the_errors_come_before_the_report(monkeypatch: pytest.MonkeyPatch) -> None:
    written: list[str] = []
    monkeypatch.setattr(_command, "fail", written.append)
    monkeypatch.setattr(_command, "say", lambda *lines: written.extend(lines))
    assert main(["verify"]) == 3
    assert written == [f"customers: {MISSING}", *CONSOLE.splitlines()]


def test_a_report_of_matches_passes(run: Any) -> None:
    assert run("freeze")[0] == 0
    code, out, err = run("verify")
    assert (code, err) == (0, "")
    assert out.endswith("customers: match. 2 rows.\n3 snapshots: 3 match.\n")
    assert json.loads(run("verify", "--format", "json")[1])["passed"] is True
    assert run("verify", "-q") == (0, "", "")


def test_the_summary_names_ten_at_most(run: Any) -> None:
    names = [f"s{place}" for place in range(12)]
    declare(*names)
    assert run("verify")[1].splitlines()[-1] == (
        "12 snapshots: 12 error (s0, s1, s2, s3, s4, s5, s6, s7, s8, s9, and 2 more)."
    )


@pytest.mark.parametrize("form", _command.FORMS)
def test_values_on_request(run: Any, form: str) -> None:
    declare(*NAMES, more='key = ["id"]\ntolerances.amount.absolute = 0.1\nfrozen_copy = true\n')
    assert run("freeze")[0] == 0
    save("ledger", VALUE)
    given = ("verify", "--format", form)
    assert str(VALUE) not in run(*given)[1]
    code, out, _ = run(*given, "--show-values")
    assert code == 1
    assert str(VALUE) in out


# --- The exit code ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("drifted", "errors", "code"),
    [
        (False, {}, 0),
        (True, {}, 1),
        (True, {"orders": OSError(13, "why")}, 2),
        (False, {"customers": OSError(13, "why")}, 2),
        (True, {"orders": KeyError(SECRET)}, 5),
        (True, {"orders": KeyError(SECRET), "customers": OSError(13, "why")}, 5),
    ],
    ids=["match", "drift", "error-and-drift", "error", "internal-and-drift", "internal-and-error"],
)
def test_the_highest_exit_code_counts(
    run: Any,
    monkeypatch: pytest.MonkeyPatch,
    drifted: bool,
    errors: dict[str, BaseException],
    code: int,
) -> None:
    assert run("freeze")[0] == 0
    if drifted:
        save("ledger", VALUE)
    failing(monkeypatch, "verify", errors)
    found, out, err = run("verify", "--format", "json")
    report = json.loads(out)
    assert found == code
    assert report["passed"] is (code == 0)
    outcomes = ["error" if name in errors else "match" for name in NAMES]
    if drifted:
        outcomes[1] = "drift"
    assert [result["outcome"] for result in report["results"]] == outcomes
    assert [line.split(": ")[2] for line in err.splitlines()] == [
        name for name in NAMES if name in errors
    ]
    assert SECRET not in out + err


def test_an_interruption_ends_the_run_without_a_report(
    run: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patch:
        failing(patch, "freeze", {"ledger": KeyboardInterrupt()})
        assert run("freeze") == (130, "", "")
    assert [baseline(name).exists() for name in NAMES] == [True, False, False]
    failing(monkeypatch, "verify", {"customers": KeyboardInterrupt()})
    assert run("verify", "--output", "report.txt") == (130, "", "")
    assert not Path("report.txt").exists()


@pytest.mark.parametrize("form", _command.FORMS)
def test_no_form_shows_a_url_of_an_error(
    run: Any, monkeypatch: pytest.MonkeyPatch, form: str
) -> None:
    assert run("freeze")[0] == 0
    failing(monkeypatch, "verify", {name: OptionError(f"No column {URL}.") for name in NAMES})
    code, out, err = run("verify", "--format", form, "--output", "report.txt")
    text = Path("report.txt").read_text("utf-8")
    assert code == 2
    assert SECRET not in out + err + text
    assert err.count("(a URL, not shown)") == 3
    assert text.count("(a URL, not shown)") == (0 if form == "console" else 3)


# --- Freeze and accept --------------------------------------------------------------------------


def frozen(name: str, word: str = "frozen") -> str:
    return f"{name}: {word}. 2 rows, 2 columns.\n  baseline: {baseline(name)}\n"


def test_freeze_takes_only_what_is_new(run: Any) -> None:
    declare("ledger")
    assert run("freeze") == (0, frozen("ledger"), "")
    declare(*NAMES)
    Path("ledger.parquet").unlink()  # the source of one that is left as it is, is not read
    Path("customers.parquet").unlink()
    before = baseline("ledger").read_bytes()
    skipped = "ledger: left as it is, because it has a baseline.\n"
    code, out, err = run("freeze")
    assert code == 4
    assert out == (
        f"{frozen('orders')}{skipped}customers: error, exit code 4.\n"
        "3 snapshots: 1 frozen, 1 left as it is, 1 error (customers).\n"
    )
    assert err.startswith("icecrown: error: customers: There is no file customers.parquet")
    assert baseline("ledger").read_bytes() == before
    declare("ledger")
    assert run("freeze") == (0, skipped, "")
    assert run("freeze", "-q") == (0, "", "")
    assert run("freeze", "ledger")[0] == 2


@pytest.mark.usefixtures("mixed")
def test_accept_goes_on_after_a_missing_baseline(run: Any) -> None:
    code, out, err = run("accept")
    assert (code, err) == (3, ERROR)
    lines = out.splitlines()
    assert lines[0].startswith("orders: accepted. ")
    assert lines[2].startswith("ledger: accepted. ")
    assert lines[-2:] == [
        "customers: error, exit code 3.",
        "3 snapshots: 2 accepted, 1 error (customers).",
    ]
    assert not baseline("customers").exists()
    assert run("verify", "ledger")[0] == 0
    assert run("accept", "-q") == (3, "", ERROR)


# --- One snapshot, and none ---------------------------------------------------------------------


@pytest.mark.parametrize("form", _command.FORMS)
def test_a_single_snapshot_is_as_if_it_was_named(run: Any, form: str) -> None:
    declare("orders")
    assert run("freeze") == (0, frozen("orders"), "")
    given = ("--format", form)
    assert run("verify", *given) == run("verify", "orders", *given)
    save("orders", VALUE)
    assert run("verify", *given) == run("verify", "orders", *given)
    assert run("accept")[1].startswith(frozen("orders", "accepted").partition("\n")[0])


def test_an_error_of_a_single_snapshot_is_a_result(run: Any) -> None:
    declare("customers")
    assert run("verify", "--output", "report.txt") == (3, "customers: error, exit code 3.\n", ERROR)
    assert Path("report.txt").read_text("utf-8") == "customers: error, exit code 3.\n"
    Path("report.txt").unlink()
    named = ERROR.replace("customers: ", "", 1)
    assert run("verify", "customers", "--output", "report.txt") == (3, "", named)
    assert not Path("report.txt").exists()
    assert run("accept") == (3, "customers: error, exit code 3.\n", ERROR)


@pytest.mark.parametrize("command", COMMANDS)
def test_a_file_without_snapshots_is_an_error(run: Any, command: str) -> None:
    declare()
    code, out, err = run(command)
    assert (code, out) == (2, "")
    assert err.startswith(
        f"icecrown: error: icecrown.toml declares no snapshots, so there is nothing to {command}. "
    )


@pytest.mark.parametrize("command", COMMANDS)
def test_an_empty_name_is_a_name(run: Any, command: str) -> None:
    code, out, err = run(command, "")
    assert (code, out) == (2, "")
    assert 'There is no snapshot "". ' in err
    assert not STORE.exists()


@pytest.mark.parametrize("command", COMMANDS)
def test_an_invalid_file_runs_nothing(
    run: Any, command: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    declare(*NAMES, more="unknown = 1\n")
    monkeypatch.setattr(_suite, "_run", lambda *_: pytest.fail("a snapshot ran"))
    code, out, err = run(command)
    assert (code, out) == (2, "")
    assert "snapshots.orders" in err
    assert not STORE.exists()
