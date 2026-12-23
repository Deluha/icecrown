"""The sources: how what a caller hands over becomes an Arrow table."""

from __future__ import annotations

import sys

import pyarrow as pa  # type: ignore[import-untyped]  # pyarrow ships no type information

from icecrown._errors import UnsupportedDataError


def read_table(table: object, *, index: bool | None) -> pa.Table:
    """Return the data of a caller as an Arrow table.

    Args:
        table: A `pyarrow.Table`, which comes back as it is, or a `pandas.DataFrame`.
        index: Whether the index of a DataFrame is data; None when the caller did not say. It has no
            effect on an Arrow table.

    Raises:
        UnsupportedDataError: If the table is neither of the two, or a DataFrame that Arrow cannot
            hold exactly.
        OptionError: If a DataFrame has an index other than the default one and `index` is None.
    """
    if isinstance(table, pa.Table):
        return table
    # Whoever holds a DataFrame has imported pandas, so there is no need to import it to find out.
    pandas = sys.modules.get("pandas")
    if pandas is not None and isinstance(table, pandas.DataFrame):
        from icecrown._sources._pandas import read_frame  # noqa: PLC0415  # needs the extra

        return read_frame(table, index=index)
    kind = type(table)
    msg = (
        f"The table is a {kind.__module__}.{kind.__qualname__}, which cannot be read. Convert it "
        "to a pyarrow.Table or a pandas.DataFrame."
    )
    raise UnsupportedDataError(msg)
