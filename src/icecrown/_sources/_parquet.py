"""The adapter for a Parquet file."""

from __future__ import annotations

from typing import TYPE_CHECKING, BinaryIO

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from icecrown._errors import SourceError
from icecrown._sources import missing_file

if TYPE_CHECKING:
    from pathlib import Path

    from icecrown._sources import Request


def read(target: Path, request: Request) -> pa.Table:  # noqa: ARG001  # the adapter contract
    """Return the table that a Parquet file holds.

    Args:
        target: The path of the file.
        request: Not needed, because the file has its own types and a fixed order of rows.

    Raises:
        SourceError: If the file is missing, cannot be read as a Parquet file, or has an INT96
            timestamp that nanoseconds cannot hold.
    """
    try:
        with target.open("rb") as file:
            # Not pq.read_table, no threads and no pre-buffer: `icecrown._frozen` says why.
            parquet = pq.ParquetFile(file, pre_buffer=False)
            table = parquet.read(use_threads=False)
            legacy = [column.path for column in parquet.schema if column.physical_type == "INT96"]
            if legacy:
                _refuse_wrapped(target, table, _read_in_seconds(file, legacy))
        for arrow in table.schema.types:
            if pa.types.is_timestamp(arrow):
                _ = arrow.tz  # decoded only now, so that a damaged one fails here
    except FileNotFoundError as err:
        raise missing_file(target) from err
    except (pa.ArrowException, OSError, ValueError) as err:
        # The last comes from a damaged name, or a path that no file can have.
        msg = (
            f"{target}: The source cannot be read as a Parquet file. The usual cause is a folder, "
            "a missing permission, or a file of another format or cut off. Check the path, or "
            "write the file again."
        )
        raise SourceError(msg) from err
    return table


def _read_in_seconds(file: BinaryIO, paths: list[str]) -> pa.Table:
    """Return columns of INT96, a legacy type of timestamp, in a unit that holds every value."""
    file.seek(0)
    parquet = pq.ParquetFile(file, coerce_int96_timestamp_unit="s", pre_buffer=False)
    return parquet.read(columns=paths, use_threads=False)


def _refuse_wrapped(target: Path, table: pa.Table, coarse: pa.Table) -> None:
    """Refuse INT96 timestamps beyond the range of nanoseconds, which pyarrow reads as others."""
    names = set(coarse.column_names)
    # By position, because two columns can have one name, which then selects both.
    columns = [table.column(i) for i, name in enumerate(table.column_names) if name in names]
    for name, exact, seconds in zip(coarse.column_names, columns, coarse.columns, strict=True):
        if not pa.types.is_timestamp(exact.type):
            continue  # nested, which no fingerprint supports
        # One rounds towards zero and the other down, and a wrapped value is centuries away.
        rounded = pc.divide(exact.cast(pa.int64()), 1_000_000_000)
        distance = pc.abs(pc.subtract(rounded, seconds.cast(pa.int64())))
        if pc.any(pc.greater(distance, 1)).as_py():
            msg = (
                f'{target}: Column "{name}" has a timestamp of the legacy type INT96 that does not '
                "fit in nanoseconds. It is outside the years 1677 to 2262, or a version of pyarrow "
                "before 23 wrote it for a time before 1970. Write the file again with another type "
                "of timestamp, such as microseconds."
            )
            raise SourceError(msg)
