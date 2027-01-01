"""The frozen copy: the values of a snapshot in a Parquet file, checked each time it is read.

The file is the published one, `docs/reference/store-format.md`.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pyarrow as pa
import pyarrow.parquet as pq

from icecrown._errors import DeclaredSchemaError, FrozenCopyError, UnsupportedDataError
from icecrown._soul import capture
from icecrown._store import atomic_write, frozen_path, read_baseline
from icecrown._types import convert

if TYPE_CHECKING:
    import os

    from icecrown._soul import Capture, Soul

_ROW_HASH = "icecrown.row_hash"

# Not `freeze`, which refuses a snapshot that has a baseline. The messages with it are short and
# have the path between the cause and this, because a report of `verify` quotes them, and cuts the
# middle out of what is longer than 300 characters.
_REMEDY = (
    "Restore it. Accepting with a copy makes the current data the baseline, and helps only from "
    "the next change."
)

# Parquet has no such type, or pyarrow writes values out of the range of the file's type wrongly.
_STORED_TYPES = {
    pa.string_view(): pa.large_string(),
    pa.binary_view(): pa.large_binary(),
    pa.date64(): pa.date32(),
    pa.time32("s"): pa.time64("us"),
}


def thaw(name: str, *, directory: str | os.PathLike[str] = ".icecrown") -> pa.Table:
    """Thaw a snapshot: return the table that its frozen copy holds.

    The copy is always checked against the baseline first. The check notices what a fingerprint
    covers, so it cannot notice a change that the declared rounding hides, a NaN in the place of a
    null when `nan_is_null` is on, a -0.0 in the place of a 0.0, another order of the rows unless
    `row_order` is on, or another time zone, decimal scale or storage type of the same values.

    The values are those from before rounding. A copy does not keep that a column is NOT NULL or
    the metadata of the columns and the table, and it stores a few types as another one. Nothing is
    written.

    Args:
        name: The name of the snapshot.
        directory: The store folder.

    Returns:
        The table, with its columns and rows in the order of the copy.

    Raises:
        SnapshotNameError: If the name is not one that the store format allows.
        BaselineNotFoundError: If the snapshot has no baseline.
        BaselineFormatError: If the baseline file cannot be read.
        FrozenCopyError: If there is no copy, if it cannot be read, or if it is not the copy of
            this baseline.
    """
    folder = Path(directory)
    return read_copy(folder, read_baseline(folder, name)).values


def write_copy(directory: Path, captured: Capture) -> None:
    """Write the frozen copy of a snapshot, in place of any that is there.

    Args:
        directory: The store folder, which is created if needed.
        captured: A capture that kept its row hashes. Its soul names the copy.

    Raises:
        SnapshotNameError: If the name of the soul is not one that the store format allows.
        FrozenCopyError: If a column has the name of the column of row hashes, or cannot be stored
            in Parquet exactly.
    """
    path = frozen_path(directory, captured.soul.name)
    names = captured.values.column_names
    if _ROW_HASH in names:
        msg = (
            f'The table has a column named "{_ROW_HASH}", which is the name that a frozen copy '
            "gives to its row hashes. Rename the column, or freeze without a copy."
        )
        raise FrozenCopyError(msg)
    columns = [
        _storable(name, column) for name, column in zip(names, captured.values.columns, strict=True)
    ]
    # From columns and names only, because the store format keeps no metadata.
    table = pa.table([*columns, captured.row_hashes], names=[*names, _ROW_HASH])
    with atomic_write(path) as file:
        pq.write_table(table, file)


def read_copy(directory: Path, soul: Soul) -> Capture:
    """Return the capture of the frozen copy of a snapshot, with the hash of each row.

    Its values have the types that the copy stores, which its own soul names as their storage.

    Args:
        directory: The store folder.
        soul: The baseline of the snapshot, which the copy has to match.

    Raises:
        SnapshotNameError: If the name of the soul is not one that the store format allows.
        FrozenCopyError: If there is no copy, if it cannot be read, or if it is not the copy of
            this baseline.
    """
    path = frozen_path(directory, soul.name)
    try:
        with path.open("rb") as file:
            # Not pq.read_table, and no threads: both start thread pools of pyarrow that made the
            # interpreter hang or abort at exit (seen on pyarrow 18.0.0 and 26.0.1). No pre-buffer,
            # which would hold the raw bytes of the file beside the table that is read from them.
            table = pq.ParquetFile(file, pre_buffer=False).read(use_threads=False)
    except FileNotFoundError as err:
        msg = f"{missing_copy(path, soul.name)} {_REMEDY}"
        raise FrozenCopyError(msg) from err
    except (pa.ArrowException, OSError, UnicodeDecodeError) as err:
        # The last comes from a damaged column name.
        msg = (
            "The frozen copy cannot be read as a Parquet file, as when it was cut off or changed. "
            f"File: {path}. {_REMEDY}"
        )
        raise FrozenCopyError(msg) from err

    names = [column.name for column in soul.columns]
    if table.column_names != [*names, _ROW_HASH]:
        raise _mismatch(path, "it has other columns")
    try:
        captured = capture(
            table.select(names),
            soul.name,
            soul.options,
            column_fingerprints=False,
            keep_row_hashes=True,
        )
    except (UnsupportedDataError, DeclaredSchemaError, UnicodeDecodeError) as err:
        # The last comes from a damaged time zone, which pyarrow decodes only when asked for it.
        raise _mismatch(path, "it does not fit the schema") from err
    if captured.soul.content_fingerprint != soul.content_fingerprint:
        raise _mismatch(path, "it has other values")
    if not table.column(_ROW_HASH).equals(captured.row_hashes):
        raise _mismatch(path, "its row hashes are wrong")
    return captured


def missing_copy(path: Path, name: str) -> str:
    """Return the sentence that says that a snapshot has no copy, without what to do about it."""
    return f'No frozen copy for snapshot "{name}": there is no file {path}.'


def delete_copy(directory: Path, name: str) -> None:
    """Delete the frozen copy of a snapshot, if there is one.

    Args:
        directory: The store folder.
        name: The name of the snapshot.

    Raises:
        SnapshotNameError: If the name is not one that the store format allows.
    """
    frozen_path(directory, name).unlink(missing_ok=True)


def _storable(name: str, column: pa.ChunkedArray) -> pa.ChunkedArray:
    """Return a column as the type that the copy stores it as, with every value exact."""
    arrow = column.type
    if arrow == pa.binary(0) or (pa.types.is_decimal(arrow) and arrow.scale > arrow.precision):
        msg = (
            f'Column "{name}" has the type {arrow}, which Parquet cannot hold. Freeze without a '
            "copy, or convert the column first."
        )
        raise FrozenCopyError(msg)
    stored = _stored_type(arrow)
    if stored == arrow:
        return column
    try:
        return convert(name, column, stored, nan_is_null=False)
    except DeclaredSchemaError:
        msg = (
            f'Column "{name}" has the type {arrow}, which a frozen copy stores as {stored}, and '
            "that type cannot hold every value exactly. Freeze without a copy, or convert the "
            "column first."
        )
        # The original speaks of a declared type, and nothing was declared.
        raise FrozenCopyError(msg) from None


def _stored_type(arrow: pa.DataType) -> pa.DataType:
    if pa.types.is_timestamp(arrow) and arrow.unit == "s":
        return pa.timestamp("ms", arrow.tz)
    if pa.types.is_decimal(arrow) and arrow.scale < 0:
        return pa.decimal256(76, 0)
    return _STORED_TYPES.get(arrow, arrow)


def _mismatch(path: Path, problem: str) -> FrozenCopyError:
    return FrozenCopyError(
        f"The frozen copy is not of this baseline, as after a branch switch: {problem}. "
        f"File: {path}. {_REMEDY}"
    )
