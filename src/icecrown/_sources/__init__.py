"""The sources: how what a caller hands over, or refers to, becomes an Arrow table.

An adapter is one module with one function, `read(target, request)`, which returns the table.
"""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING

import pyarrow as pa

from icecrown._errors import ConfigError, OptionError, SourceError, UnsupportedDataError

if TYPE_CHECKING:
    from collections.abc import Mapping

_VARIABLE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# One slash is enough, because a path object keeps no more. One letter is a Windows drive.
_URI_SCHEME = re.compile(r"[A-Za-z0-9+.-]{2,}:[/\\]")


@dataclass(frozen=True, slots=True, kw_only=True)
class Request:
    """What an adapter may need to know beside its target.

    Attributes:
        schema: The Arrow type declared for each column, or None without any.
        row_order: Whether the order of the rows counts.
        url_env: The name of the environment variable that holds the URL of a database, or None
            when the caller did not give one.

    Raises:
        OptionError: If `url_env` is not the name of an environment variable.
    """

    schema: Mapping[str, pa.DataType] | None
    row_order: bool
    url_env: str | None

    def __post_init__(self) -> None:
        """Check the name of the variable."""
        if self.url_env is not None:
            require_variable_name(self.url_env)


@dataclass(frozen=True, slots=True)
class Adapter:
    """An entry of the registry.

    Attributes:
        module: The module that reads the source, imported when it is first used.
        suffix: The file suffix that means this source, in lower case.
        has_tables: Whether the source also has tables: what follows the name of the source and has
            another suffix is then the name of a table, and not a path.
    """

    module: str
    suffix: str
    has_tables: bool = False


ADAPTERS = {
    "parquet": Adapter("icecrown._sources._parquet", ".parquet"),
    "csv": Adapter("icecrown._sources._csv", ".csv"),
    "sql": Adapter("icecrown._sources._sql", ".sql", has_tables=True),
}
"""The registry: every source that a reference can name."""


def read_table(table: object, *, index: bool | None, request: Request) -> pa.Table:
    """Return the data of a caller as an Arrow table.

    Args:
        table: A `pyarrow.Table`, which comes back as it is, a `pandas.DataFrame`, or a reference:
            a string or a path, relative to the working directory, or `sql:` and the name of a
            table.
        index: Whether the index of a DataFrame is data; None when the caller did not say. It has no
            effect on anything else.
        request: What the adapter of a reference may need.

    Raises:
        UnsupportedDataError: If the table is none of these, or holds what Arrow cannot hold
            exactly.
        OptionError: If a DataFrame has an index other than the default one and `index` is None, or
            if the request has a `url_env` and the table is not a reference, or if the row order
            counts and a database does not state one.
        ConfigError: If the reference is malformed or names no known source, or if the source needs
            an extra or an environment variable that is missing.
        SourceError: If the source cannot be read.
    """
    if isinstance(table, (str, os.PathLike)):
        adapter, target = parse_reference(table, Path())
        return import_module(adapter.module).read(target, request)
    if request.url_env is not None:
        raise url_env_without_reference()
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
        "to a pyarrow.Table or a pandas.DataFrame, or give the path of a file."
    )
    raise UnsupportedDataError(msg)


def parse_reference(reference: str | os.PathLike[str], folder: Path) -> tuple[Adapter, Path | str]:
    """Return the adapter that a reference names, and what the adapter is to read.

    That is a path, or a string with the name of a table.

    Args:
        reference: A path, whose suffix names the source; or, in a string, the name of a source, a
            colon and a path or, if the source has tables, the name of a table.
        folder: Where a relative path starts.

    Raises:
        ConfigError: If the reference has a URI scheme, or names no known source or no table.
    """
    # No message quotes the reference, because it may be the URL of a database.
    text = os.fsdecode(reference)
    name, _, rest = text.partition(":")
    adapter = ADAPTERS.get(name) if isinstance(reference, str) else None
    if adapter is not None and not rest.startswith("//"):
        text = rest
    if _URI_SCHEME.search(text):
        msg = (
            "The reference has a URI scheme, and only local files are read. Download the data, and "
            "give the path of the file. The URL of a database belongs in an environment variable."
        )
        raise ConfigError(msg)
    if adapter is not None and adapter.has_tables and not text.lower().endswith(adapter.suffix):
        if not all(text.split(".")):
            msg = (
                f'The reference has no name of a table after "{name}:", or a part of the name is '
                f'empty. Give the name, with its schema if it needs one, as in "{name}:orders" or '
                f'"{name}:sales.orders".'
            )
            raise ConfigError(msg)
        return adapter, text
    path = folder / text
    if adapter is None:
        suffix = path.suffix.lower()
        adapter = next((known for known in ADAPTERS.values() if known.suffix == suffix), None)
    if adapter is None:
        known = ", ".join(f"{name} ({entry.suffix})" for name, entry in ADAPTERS.items())
        msg = (
            "The reference does not end in a known file suffix, so nothing says how to read it. "
            "Put the name of the source and a colon in front of the path, as in "
            f'"parquet:data.bin". The known sources are: {known}.'
        )
        raise ConfigError(msg)
    return adapter, path


def anchor_reference(reference: str, folder: Path) -> str | Path:
    """Return a reference whose relative path starts at a folder, for `read_table`.

    Args:
        reference: The reference, as a string.
        folder: Where a relative path in it starts.

    Raises:
        ConfigError: As for `parse_reference`.
    """
    adapter, target = parse_reference(reference, folder)
    if isinstance(target, str):
        return reference
    if target.suffix.lower() == adapter.suffix:
        return target
    # Only the name of the source says how to read this one, and a path object cannot hold it.
    name = next(name for name, known in ADAPTERS.items() if known is adapter)
    return f"{name}:{target}"


def missing_file(target: Path) -> SourceError:
    """Return the error of an adapter whose file does not exist."""
    return SourceError(
        f"There is no file {target}, so the source cannot be read. Correct the path."
    )


def url_env_without_reference() -> OptionError:
    """Return the error of a call that gives `url_env` and no reference."""
    return OptionError(
        "The option url_env is given with a table, which is not read from a database. Leave "
        "the option out, or give a reference in place of the table."
    )


def require_variable_name(given: object) -> None:
    """Refuse what is not the name of an environment variable, without quoting it.

    Raises:
        OptionError: If it is not a string, or not such a name.
    """
    remedy = 'Give the name of the variable that holds the URL, such as "ICECROWN_DB_URL".'
    if not isinstance(given, str):
        msg = (
            f"The option url_env is a {type(given).__name__}, which is not the name of an "
            f"environment variable. {remedy}"
        )
        raise OptionError(msg)
    if not _VARIABLE.fullmatch(given):
        # Without the value, because it may be the URL itself.
        msg = (
            "The option url_env is not the name of an environment variable, which has only "
            f"letters, digits and underscores and does not start with a digit. {remedy}"
        )
        raise OptionError(msg)
