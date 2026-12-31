"""The configuration file `icecrown.toml`, which declares the snapshots of the command.

The user guide describes the format, `docs/user-guide.md`. The keys of a snapshot are the fields of
`Snapshot`, apart from its name and folder.
"""

from __future__ import annotations

import re
import tomllib
from contextlib import contextmanager
from dataclasses import dataclass, fields
from typing import TYPE_CHECKING

import pyarrow as pa

from icecrown._errors import ConfigError, IcecrownError
from icecrown._soul import Node
from icecrown._sources import parse_reference, require_variable_name
from icecrown._store import check_name

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping
    from pathlib import Path

_POSITION = re.compile(r"line \d+, column \d+")
_SWITCHES = ("row_order", "column_order", "nan_is_null", "column_fingerprints", "frozen_copy")


@dataclass(frozen=True, slots=True, kw_only=True)
class Snapshot:
    """A snapshot that the file declares.

    Attributes:
        name: The name of the snapshot.
        source: The reference to its data.
        folder: Where a relative path in the reference starts: the folder of the file.
        url_env: The name of the environment variable that holds the URL of the database, or None
            when the file does not give one.
        schema: The declared types, as for `freeze`; without columns when the file declares none.
        rounding: As for `freeze`; empty when the file rounds nothing.
        row_order: As for `freeze`, with the same default, as each option below.
        column_order: As for `freeze`.
        nan_is_null: As for `freeze`.
        column_fingerprints: As for `freeze`.
        frozen_copy: As for `freeze`.
    """

    name: str
    source: str
    folder: Path
    url_env: str | None
    schema: pa.Schema
    rounding: Mapping[str, int]
    row_order: bool = False
    column_order: bool = False
    nan_is_null: bool = True
    column_fingerprints: bool = True
    frozen_copy: bool = False


@dataclass(frozen=True, slots=True)
class Config:
    """What the file declares.

    Attributes:
        snapshots: The snapshots, in the order of the file.
        directory: The store folder, which is beside the file.
    """

    snapshots: tuple[Snapshot, ...]
    directory: Path


def load_config(path: Path) -> Config:
    """Return what a configuration file declares.

    Args:
        path: The path of the file.

    Raises:
        ConfigError: If the file cannot be read, is not valid TOML, or is not what the user guide
            describes.
    """

    def invalid(problem: str) -> ConfigError:
        return ConfigError(
            f"{path}: {problem}. Correct the file; the user guide describes its keys and values."
        )

    top = Node(_read_toml(path), "", invalid)
    top.refuse_unknown_keys(["snapshots"])
    given = top.children()
    declared = given["snapshots"].children() if "snapshots" in given else {}
    return Config(
        snapshots=tuple(_read_snapshot(path, name, node) for name, node in declared.items()),
        directory=path.parent / ".icecrown",
    )


def _read_toml(path: Path) -> dict[str, object]:
    try:
        content = path.read_bytes()
    except FileNotFoundError as err:
        msg = (
            f"There is no file {path}, so no snapshot is declared. Create it with two lines for "
            'each snapshot, such as [snapshots.orders] and source = "orders.parquet", or give the '
            "path of another file."
        )
        raise ConfigError(msg) from err
    except OSError as err:
        msg = (
            f"{path}: The file cannot be read: {err.strerror}. Give the path of a file that this "
            "user may read."
        )
        raise ConfigError(msg) from err
    try:
        return tomllib.loads(content.decode("utf-8-sig"))  # some editors write a mark
    except (RecursionError, ValueError) as err:  # the first from a file nested too deeply
        position = _POSITION.search(str(err))
    # Outside the handler, and with the position alone: the text of the error, which it would keep
    # as its context, can quote the file, and a URL may have been pasted there.
    where = f" at {position[0]}" if position else ""
    msg = (
        f"{path}: The file is not valid TOML{where}. The usual causes are a text without quotes, a "
        "key that is given twice, and an encoding other than UTF-8. Correct the file."
    )
    raise ConfigError(msg)


def _read_snapshot(path: Path, name: str, node: Node) -> Snapshot:
    with _placed(path, node):
        check_name(name)
    node.refuse_unknown_keys({one.name for one in fields(Snapshot)} - {"name", "folder"})
    given = node.children()
    source = node.child("source")
    reference = source.read(str)
    with _placed(path, source):
        adapter, _ = parse_reference(reference, path.parent)
    url_env = None
    if "url_env" in given:
        url_env = given["url_env"].read(str)
        with _placed(path, given["url_env"]):
            require_variable_name(url_env)
        if not adapter.has_tables:
            given["url_env"].refuse("is given for a source that is not a database")
    schema = given["schema"].children() if "schema" in given else {}
    rounding = given["rounding"].children() if "rounding" in given else {}
    return Snapshot(
        name=name,
        source=reference,
        folder=path.parent,
        url_env=url_env,
        schema=pa.schema([(column, one.read_arrow_type()) for column, one in schema.items()]),
        rounding={column: one.read_places() for column, one in rounding.items()},
        **{switch: given[switch].read(bool) for switch in _SWITCHES if switch in given},
    )


@contextmanager
def _placed(path: Path, node: Node) -> Iterator[None]:
    """Put the file and the place in front of the message of an error, as a `ConfigError`."""
    try:
        yield
    except IcecrownError as err:
        msg = f"{path}: {node.place}: {err}"
        raise ConfigError(msg) from err
