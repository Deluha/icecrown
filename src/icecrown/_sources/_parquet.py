"""The adapter for a Parquet file."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pyarrow as pa
import pyarrow.parquet as pq

from icecrown._errors import SourceError

if TYPE_CHECKING:
    from pathlib import Path

    from icecrown._sources import Request


def read(target: Path, request: Request) -> pa.Table:  # noqa: ARG001  # the adapter contract
    """Return the table that a Parquet file holds.

    Args:
        target: The path of the file.
        request: Not needed, because the file has its own types and a fixed order of rows.

    Raises:
        SourceError: If the file is missing or cannot be read as a Parquet file.
    """
    try:
        with target.open("rb") as file:
            # Not pq.read_table, and no threads, for the reason given in `icecrown._frozen`.
            table = pq.ParquetFile(file).read(use_threads=False)
        for arrow in table.schema.types:
            if pa.types.is_timestamp(arrow):
                _ = arrow.tz  # decoded only now, so that a damaged one fails here
    except FileNotFoundError as err:
        msg = f"There is no file {target}, so the source cannot be read. Correct the path."
        raise SourceError(msg) from err
    except (pa.ArrowException, OSError, ValueError) as err:
        # The last comes from a damaged name, or a path that no file can have.
        msg = (
            f"{target}: The source cannot be read as a Parquet file. The usual cause is a folder, "
            "a missing permission, or a file of another format or cut off. Check the path, or "
            "write the file again."
        )
        raise SourceError(msg) from err
    return table
