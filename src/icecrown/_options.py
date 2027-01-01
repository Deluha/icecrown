"""The capture options as a caller gives them: what the gate and the row diff both check."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pyarrow as pa

from icecrown._errors import OptionError

if TYPE_CHECKING:
    from icecrown._soul import Column


def given_options(schema: pa.Schema | None, **others: object) -> dict[str, object]:
    """Return the capture options that a caller gave, without those left at None."""
    types = None if schema is None else declared_types(schema)
    arguments = {"schema": types, **others}
    return {option: value for option, value in arguments.items() if value is not None}


def not_a_float(column: Column) -> OptionError:
    """Return the error of a call that rounds a column which is not hashed as a float."""
    return OptionError(
        f'The option rounding names the column "{column.name}", which is hashed as '
        f"{column.type}, and only a float can be rounded. Give the option "
        "without that column, or declare the column as a float in the schema."
    )


def declared_types(schema: pa.Schema) -> dict[str, pa.DataType]:
    """Return the declared Arrow type of each column.

    Raises:
        OptionError: If it is not an Arrow schema, or names a column more than once.
    """
    if not isinstance(schema, pa.Schema):
        msg = (
            f"The option schema is a {type(schema).__name__}, which is not an Arrow schema. Give a "
            'pyarrow.Schema, such as pyarrow.schema({"id": pyarrow.int64()}).'
        )
        raise OptionError(msg)
    declared = dict(zip(schema.names, schema.types, strict=True))
    if len(declared) < len(schema.names):
        twice = next(name for name in schema.names if schema.names.count(name) > 1)
        msg = (
            f'The option schema names the column "{twice}" more than once, and a column has one '
            "type. Declare it once."
        )
        raise OptionError(msg)
    return declared
