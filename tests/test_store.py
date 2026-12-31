"""The snapshot store: names, the layout of the folder, and how a baseline is written and read."""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from enum import Enum
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, NoReturn

import pyarrow as pa
import pytest
from hypothesis import given
from hypothesis import strategies as st

from icecrown._errors import (
    BaselineExistsError,
    BaselineFormatError,
    BaselineNotFoundError,
    SnapshotNameError,
)
from icecrown._soul import CaptureOptions, capture
from icecrown._store import (
    atomic_write,
    baseline_path,
    frozen_path,
    read_baseline,
    refuse_existing,
    write_baseline,
)

SOUL = capture(
    pa.table({"id": [1, 2], "\u00e9t\u00e9": ["a", None]}),
    "orders",
    CaptureOptions(),
    column_fingerprints=True,
).soul
OTHER = replace(SOUL, row_count=3)


@pytest.fixture
def store(tmp_path: Path) -> Path:
    """Return the path of a store folder that does not exist yet."""
    return tmp_path / ".icecrown"


def tree(folder: Path) -> list[str]:
    """Return everything below a folder, hidden and temporary files included."""
    return sorted(path.relative_to(folder).as_posix() for path in folder.rglob("*"))


# --- Names --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        *("a", "0", "orders", "orders-2026_03.v1", "a..b", "a-", "a_", "a" * 100),
        *("con-1", "console", "com0", "com10", "lpt", "a.con"),
    ],
)
def test_a_valid_name_is_a_file_in_snapshots_and_in_frozen(store: Path, name: str) -> None:
    assert baseline_path(store, name) == store / "snapshots" / f"{name}.json"
    assert frozen_path(store, name) == store / "frozen" / f"{name}.parquet"


@pytest.mark.parametrize(
    "name",
    [
        *("", "a" * 101, ".a", "-a", "_a", "a.", ".", "..", "Orders", "ordeRs", "\u00e9t\u00e9"),
        *("a/b", "a\\b", "../a", "/a", "c:a", "a b", " a", "a\n", "\na", "a\x00", "\u0661", "CON"),
    ],
    ids=repr,
)
def test_a_malformed_name_is_refused(store: Path, name: str) -> None:
    with pytest.raises(SnapshotNameError) as caught:
        baseline_path(store, name)
    message = str(caught.value)
    assert f"name {name!r} is not valid" in message
    assert "1 to 100 characters from a-z, 0-9" in message


@pytest.mark.parametrize("name", [None, 5, b"orders", Path("orders"), ["orders"]], ids=repr)
def test_a_name_that_is_not_a_string_is_refused_by_its_type(store: Path, name: Any) -> None:
    with pytest.raises(SnapshotNameError) as caught:
        baseline_path(store, name)
    assert str(caught.value) == (
        f"The snapshot name is a {type(name).__name__}, which is not a string. Give the table "
        "first and the name second."
    )


@pytest.mark.parametrize(
    ("name", "device"),
    [
        *((name, name) for name in ("con", "prn", "aux", "nul", "com1", "com9", "lpt1", "lpt9")),
        *(("nul.txt", "nul"), ("lpt9.a.b", "lpt9"), ("con..a", "con")),
    ],
)
def test_a_windows_device_name_is_refused(store: Path, name: str, device: str) -> None:
    with pytest.raises(SnapshotNameError) as caught:
        baseline_path(store, name)
    message = str(caught.value)
    assert f"name {name!r} is not valid" in message
    assert f'Windows reserves "{device}"' in message
    assert "Choose another name." in message


@given(st.text(max_size=5) | st.text("abcnou019._-/\\:A\n", max_size=8))
def test_an_accepted_name_never_leaves_the_folder(name: str) -> None:
    try:
        path = baseline_path(Path("store"), name)
    except SnapshotNameError:
        return
    assert path.parent == Path("store", "snapshots")
    assert path.name == f"{name}.json"
    for flavour in (PurePosixPath, PureWindowsPath):
        assert flavour(path.name).parts == (path.name,)


def test_a_member_of_a_string_enumeration_is_its_value(store: Path) -> None:
    class Name(str, Enum):  # noqa: UP042  # a StrEnum formats as its value, this does not
        ORDERS = "orders"

    assert baseline_path(store, Name.ORDERS) == baseline_path(store, "orders")
    assert frozen_path(store, Name.ORDERS) == frozen_path(store, "orders")


def test_every_function_checks_the_name(store: Path) -> None:
    with pytest.raises(SnapshotNameError):
        frozen_path(store, "../orders")
    with pytest.raises(SnapshotNameError):
        refuse_existing(store, "../orders")
    with pytest.raises(SnapshotNameError):
        read_baseline(store, "../orders")
    with pytest.raises(SnapshotNameError):
        write_baseline(store, replace(SOUL, name="../orders"))
    assert not store.exists()


# --- Writing ------------------------------------------------------------------------------------


def test_a_baseline_is_read_back_as_it_was_written(store: Path) -> None:
    write_baseline(store, SOUL)
    assert read_baseline(store, "orders") == SOUL


def test_the_bytes_on_disk_are_those_of_the_json_form(store: Path) -> None:
    write_baseline(store, SOUL)
    data = baseline_path(store, "orders").read_bytes()
    assert data == SOUL.to_json().encode("utf-8")
    assert "\u00e9t\u00e9".encode() in data
    assert b"\r" not in data


def test_the_first_write_creates_the_layout(tmp_path: Path) -> None:
    store = tmp_path / "data" / "deep" / ".icecrown"
    write_baseline(store, SOUL)
    write_baseline(store, replace(SOUL, name="customers"))
    expected = [".gitignore", "snapshots", "snapshots/customers.json", "snapshots/orders.json"]
    assert tree(store) == expected
    assert (store / ".gitignore").read_bytes() == b"/frozen/\n"


def test_an_edited_gitignore_is_left_alone(store: Path) -> None:
    write_baseline(store, SOUL)
    (store / ".gitignore").write_bytes(b"# mine\n")
    write_baseline(store, OTHER)
    assert (store / ".gitignore").read_bytes() == b"# mine\n"


def test_a_deleted_gitignore_is_not_written_again(store: Path) -> None:
    write_baseline(store, SOUL)
    (store / ".gitignore").unlink()
    write_baseline(store, OTHER)
    assert tree(store) == ["snapshots", "snapshots/orders.json"]


def test_a_folder_that_existed_gets_no_gitignore(store: Path) -> None:
    store.mkdir()
    write_baseline(store, SOUL)
    assert tree(store) == ["snapshots", "snapshots/orders.json"]


def test_writers_that_create_the_folder_together_all_succeed(store: Path) -> None:
    souls = [replace(SOUL, name=f"orders-{number}") for number in range(16)]
    with ThreadPoolExecutor(len(souls)) as pool:
        list(pool.map(lambda soul: write_baseline(store, soul), souls))
    assert [read_baseline(store, soul.name) for soul in souls] == souls
    assert len(tree(store)) == len(souls) + 2
    assert (store / ".gitignore").read_bytes() == b"/frozen/\n"


def test_a_store_path_that_is_a_file_is_an_error_that_names_it(store: Path) -> None:
    store.write_bytes(b"mine")
    with pytest.raises(FileExistsError) as caught:
        write_baseline(store, SOUL)
    assert Path(caught.value.filename) == store
    assert store.read_bytes() == b"mine"


def test_a_baseline_is_replaced(store: Path) -> None:
    write_baseline(store, SOUL)
    write_baseline(store, OTHER)
    assert read_baseline(store, "orders") == OTHER
    assert tree(store) == [".gitignore", "snapshots", "snapshots/orders.json"]


def test_a_baseline_has_the_permissions_of_any_new_file(store: Path) -> None:
    write_baseline(store, SOUL)
    plain = store / "plain"
    plain.write_bytes(b"")
    assert baseline_path(store, "orders").stat().st_mode == plain.stat().st_mode


def test_a_file_is_written_beside_its_final_place(store: Path) -> None:
    path = store / "frozen" / "orders.parquet"
    with atomic_write(path) as file:
        file.write(b"whole")
        (temporary,) = path.parent.iterdir()
        assert not path.exists()
    assert path.read_bytes() == b"whole"
    assert tree(store) == [".gitignore", "frozen", "frozen/orders.parquet"]
    prefix, digits, suffix = temporary.name.rsplit(".", 2)
    assert (prefix, suffix) == (".orders.parquet", "tmp")
    assert len(digits) == 12
    assert set(digits) <= set("0123456789abcdef")


@pytest.mark.parametrize("error", [ValueError, KeyboardInterrupt])
@pytest.mark.parametrize("earlier", [True, False], ids=["earlier-file", "no-earlier-file"])
def test_an_interrupted_write_leaves_what_was_there(
    store: Path, error: type[BaseException], earlier: bool
) -> None:
    path = baseline_path(store, "orders")

    def interrupted_write() -> None:
        with atomic_write(path) as file:
            file.write(b"half")
            raise error

    if earlier:
        write_baseline(store, SOUL)
    with pytest.raises(error):
        interrupted_write()
    assert list(path.parent.iterdir()) == ([path] if earlier else [])
    if earlier:
        assert read_baseline(store, "orders") == SOUL


def test_a_failed_replacement_leaves_the_earlier_file(
    store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_: object) -> NoReturn:
        msg = "in use"
        raise PermissionError(msg)

    write_baseline(store, SOUL)
    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", fail)
        with pytest.raises(PermissionError, match="in use"):
            write_baseline(store, OTHER)
    assert read_baseline(store, "orders") == SOUL
    assert tree(store) == [".gitignore", "snapshots", "snapshots/orders.json"]


# --- Refusing and reading -----------------------------------------------------------------------


def test_only_a_snapshot_with_a_baseline_is_refused(store: Path) -> None:
    refuse_existing(store, "orders")
    assert not store.exists()
    write_baseline(store, SOUL)
    refuse_existing(store, "customers")
    with pytest.raises(BaselineExistsError) as caught:
        refuse_existing(store, "orders")
    message = str(caught.value)
    for part in (
        '"orders"',
        str(baseline_path(store, "orders")),
        "Replace it with accept",
        "another",
    ):
        assert part in message


def test_a_path_in_a_message_is_the_one_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    with pytest.raises(BaselineNotFoundError) as caught:
        read_baseline(Path(".icecrown"), "orders")
    assert str(Path(".icecrown", "snapshots", "orders.json")) in str(caught.value)
    assert str(tmp_path) not in str(caught.value)


def test_a_missing_baseline_says_to_freeze_first(store: Path) -> None:
    with pytest.raises(BaselineNotFoundError) as caught:
        read_baseline(store, "orders")
    message = str(caught.value)
    for part in ('"orders"', str(baseline_path(store, "orders")), "Freeze it first."):
        assert part in message


def test_a_file_with_crlf_line_endings_is_read(store: Path) -> None:
    write_baseline(store, SOUL)
    path = baseline_path(store, "orders")
    path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    assert read_baseline(store, "orders") == SOUL


@pytest.mark.parametrize(
    ("text", "encoding", "parts"),
    [
        (SOUL.to_json(), "latin-1", ["not UTF-8", "Restore the file from version control"]),
        (
            f"<<<<<<< HEAD\n{SOUL.to_json()}=======\n{OTHER.to_json()}>>>>>>> main\n",
            "utf-8",
            ["not valid JSON", "merge conflict", "Restore the file from version control"],
        ),
        (
            replace(SOUL, name="customers").to_json(),
            "utf-8",
            ["'customers', not 'orders'", "copied or renamed", "freeze the snapshot again"],
        ),
    ],
    ids=["not-utf-8", "merge-conflict", "another-name"],
)
def test_a_file_that_is_not_the_baseline_is_refused(
    store: Path, text: str, encoding: str, parts: list[str]
) -> None:
    write_baseline(store, SOUL)
    path = baseline_path(store, "orders")
    path.write_bytes(text.encode(encoding))
    with pytest.raises(BaselineFormatError) as caught:
        read_baseline(store, "orders")
    message = str(caught.value)
    assert message.startswith(f"{path}: The baseline file is ")
    for part in parts:
        assert part in message
