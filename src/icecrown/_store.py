"""The Frozen Throne: the folder that holds the baselines, and how its files are named and written.

The layout and the rules for a name are the published ones, `docs/reference/store-format.md`.
"""

from __future__ import annotations

import os
import re
import secrets
from contextlib import contextmanager, suppress
from typing import TYPE_CHECKING, BinaryIO

from icecrown._errors import (
    BaselineExistsError,
    BaselineFormatError,
    BaselineNotFoundError,
    SnapshotNameError,
)
from icecrown._soul import Soul

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

_NAME = re.compile(r"[a-z0-9](?:[a-z0-9_.-]{0,98}[a-z0-9_-])?")
_DEVICES = frozenset(
    ["con", "prn", "aux", "nul"]
    + [f"{port}{number}" for port in ("com", "lpt") for number in range(1, 10)]
)


def baseline_path(directory: Path, name: str) -> Path:
    """Return the path of the baseline file of a snapshot, whether or not the file exists.

    Args:
        directory: The store folder.
        name: The name of the snapshot.

    Raises:
        SnapshotNameError: If the name is not one that the store format allows.
    """
    check_name(name)
    # Not an f-string, which writes a member of a string enumeration as something else.
    return directory / "snapshots" / (name + ".json")


def frozen_path(directory: Path, name: str) -> Path:
    """Return the path of the frozen copy of a snapshot, whether or not the file exists.

    Args:
        directory: The store folder.
        name: The name of the snapshot.

    Raises:
        SnapshotNameError: If the name is not one that the store format allows.
    """
    check_name(name)
    # As in `baseline_path`, not an f-string.
    return directory / "frozen" / (name + ".parquet")


def refuse_existing(directory: Path, name: str) -> None:
    """Refuse a snapshot that already has a baseline.

    Args:
        directory: The store folder.
        name: The name of the snapshot.

    Raises:
        SnapshotNameError: If the name is not one that the store format allows.
        BaselineExistsError: If the baseline file exists.
    """
    path = baseline_path(directory, name)
    if path.exists():
        msg = (
            f'Snapshot "{name}" already has a baseline: {path}. Delete the file to freeze the '
            "snapshot again, or choose another name."
        )
        raise BaselineExistsError(msg)


def read_baseline(directory: Path, name: str) -> Soul:
    """Return the soul that the baseline file of a snapshot describes.

    Args:
        directory: The store folder.
        name: The name of the snapshot.

    Raises:
        SnapshotNameError: If the name is not one that the store format allows.
        BaselineNotFoundError: If there is no baseline file.
        BaselineFormatError: If the file is not what the store format describes, or is the baseline
            of a snapshot with another name.
    """
    path = baseline_path(directory, name)
    try:
        soul = Soul.from_json(path.read_text(encoding="utf-8"))
    except FileNotFoundError as err:
        msg = f'No baseline for snapshot "{name}": there is no file {path}. Freeze it first.'
        raise BaselineNotFoundError(msg) from err
    except UnicodeDecodeError as err:
        msg = (
            f"{path}: The baseline file is not UTF-8 text: {err}. The usual cause is a program "
            "that saved it in another encoding. Restore the file from version control, or freeze "
            "the snapshot again."
        )
        raise BaselineFormatError(msg) from err
    except BaselineFormatError as err:
        msg = f"{path}: {err}"
        raise BaselineFormatError(msg) from err
    if soul.name != name:
        msg = (
            f"{path}: The baseline file is that of the snapshot {soul.name!r}, not {name!r}. The "
            "usual cause is a file that was copied or renamed. Give the file its own name back, or "
            "delete it and freeze the snapshot again."
        )
        raise BaselineFormatError(msg)
    return soul


def write_baseline(directory: Path, soul: Soul) -> None:
    """Write the baseline file of a snapshot, in place of any that is there.

    Args:
        directory: The store folder, which is created if needed.
        soul: The soul to write, under its own name.

    Raises:
        SnapshotNameError: If the name of the soul is not one that the store format allows.
    """
    with atomic_write(baseline_path(directory, soul.name)) as file:
        file.write(soul.to_json().encode())


@contextmanager
def atomic_write(path: Path) -> Iterator[BinaryIO]:
    """Open a file that takes its place in the store only once it is written in full.

    When the block raises, the file is deleted and any earlier one stays as it was.

    Args:
        path: The final path, in a folder of the store folder. Both folders are created if needed.

    Yields:
        The binary file to write to, which the block leaves open.
    """
    _create_folders(path.parent)
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    # Outside the `try`: a file that this call did not create is not its to delete.
    file = temporary.open("xb")
    try:
        with file:
            yield file
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(path)
    except BaseException:
        # A failure to delete must not hide what went wrong; the file left behind is harmless.
        with suppress(OSError):
            temporary.unlink()
        raise


def check_name(name: object) -> None:
    """Refuse a name that the store format does not allow for a snapshot.

    Raises:
        SnapshotNameError: If the name is not a string, or not one that the format allows.
    """
    if not isinstance(name, str):
        # By its type: the usual cause is a table given as the name, which would print its cells.
        msg = (
            f"The snapshot name is a {type(name).__name__}, which is not a string. Give the table "
            "first and the name second."
        )
        raise SnapshotNameError(msg)
    if not _NAME.fullmatch(name):
        msg = (
            f"The snapshot name {name!r} is not valid. Give 1 to 100 characters from a-z, 0-9, "
            '"_", "-" and ".", of which the first is a letter or a digit and the last is not a dot.'
        )
        raise SnapshotNameError(msg)
    device = name.partition(".")[0]
    if device in _DEVICES:
        msg = (
            f'The snapshot name {name!r} is not valid: Windows reserves "{device}" for a device, '
            "with or without an extension. Choose another name."
        )
        raise SnapshotNameError(msg)


def _create_folders(folder: Path) -> None:
    """Create a folder of the store, and before it the store folder with its `.gitignore`."""
    store = folder.parent
    store.parent.mkdir(parents=True, exist_ok=True)
    try:
        store.mkdir()
    except FileExistsError:
        if not store.is_dir():
            raise
    else:
        (store / ".gitignore").write_bytes(b"/frozen/\n")
    folder.mkdir(exist_ok=True)
