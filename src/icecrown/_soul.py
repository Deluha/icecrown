"""The soul of a table: what a baseline records of it, its JSON form, and how it is captured.

The JSON form is the published one, `docs/reference/store-format.md`. Its keys are the fields of the
dataclasses below, so a field that is added or renamed changes the store format.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass, field, fields
from typing import NamedTuple, NoReturn, TypeGuard, TypeVar

import pyarrow as pa

from icecrown._errors import (
    BaselineFormatError,
    DeclaredSchemaError,
    IcecrownError,
    OptionError,
)
from icecrown._fingerprint import fingerprint
from icecrown._types import (
    LogicalType,
    convert,
    declared_type,
    plain_type,
    prepare,
    storage_name,
    type_named,
)
from icecrown._versions import FINGERPRINT_SPEC_VERSION, STORE_FORMAT_VERSION

_MOST_PLACES = 15
_HASH = re.compile(r"[0-9a-f]{64}")
_LOGICAL_TYPES = frozenset(logical.value for logical in LogicalType)
_REMEDY = "Restore the file from version control, or delete it and freeze the snapshot again."
_JSON_TYPES = {
    dict: "an object with keys and values",
    list: "an array",
    str: "a string",
    bool: "true or false",
    int: "an integer",
}

_T = TypeVar("_T")


@dataclass(frozen=True, slots=True, kw_only=True)
class CaptureOptions:
    """The options of a capture, which decide what counts as a change.

    Attributes:
        schema: The Arrow type to convert each named column to, or None when no type is declared. A
            dictionary or run-end encoded type is replaced by the type of its values, and a schema
            without columns by None.
        rounding: The number of decimal places, from 0 to 15, of each float column to round.
        row_order: Whether the order of the rows counts.
        column_order: Whether the order of the columns counts.
        nan_is_null: Whether a NaN is a missing value.
        index: For pandas, whether the index is data; None when the caller did not say.

    Raises:
        OptionError: If the schema or the rounding is not a mapping, a number of decimal places is
            not an integer from 0 to 15, a declared type is not a `pyarrow.DataType`, or any other
            option is not a bool (or None, for `index`).
        DeclaredSchemaError: If a declared type is unsupported.
    """

    schema: Mapping[str, pa.DataType] | None = None
    rounding: Mapping[str, int] = field(default_factory=dict)
    row_order: bool = False
    column_order: bool = False
    nan_is_null: bool = True
    index: bool | None = None

    def __post_init__(self) -> None:
        """Check the options, and keep copies that a later change by the caller cannot reach."""
        for option in ("row_order", "column_order", "nan_is_null"):
            require_bool(option, getattr(self, option))
        if self.index is not None:
            require_bool("index", self.index, allowed="True, False or None")
        _require_mapping(
            "rounding",
            self.rounding,
            'the decimal places of each column to round, such as {"amount": 2}',
        )
        for name, places in self.rounding.items():
            if not _is_places(places):
                # Any other argument is named by its type: a DataFrame would print its cells.
                given = places if type(places) is int else f"a {type(places).__name__}"
                msg = (
                    f'The rounding of column "{name}" is {given}, which is not a number of '
                    f"decimal places. Give an integer from 0 to {_MOST_PLACES}."
                )
                raise OptionError(msg)
        object.__setattr__(self, "rounding", dict(self.rounding))
        if self.schema is not None:
            _require_mapping(
                "schema",
                self.schema,
                'the type of each column to convert, such as {"id": pyarrow.int64()}',
            )
            for name, arrow in self.schema.items():
                if not isinstance(arrow, pa.DataType):
                    msg = (
                        f'The schema declares column "{name}" with a {type(arrow).__name__}, which '
                        "is not an Arrow type. Give a pyarrow.DataType, such as pyarrow.int64()."
                    )
                    raise OptionError(msg)
            plain = {name: declared_type(name, arrow) for name, arrow in self.schema.items()}
            object.__setattr__(self, "schema", plain or None)


@dataclass(frozen=True, slots=True, kw_only=True)
class Column:
    """What a baseline records about one column.

    `type`, `has_nulls` and `fingerprint` describe the column as it was hashed, after the capture
    options; `storage`, `scale` and `time_zone` describe it as it arrived, before them.

    Attributes:
        name: The name of the column.
        type: The name of the logical type.
        storage: The name of the Arrow type, without the precision and scale of a decimal or the
            time zone of a timestamp.
        has_nulls: Whether a value is missing; a NaN is when the options say so.
        fingerprint: The column fingerprint in lower-case hex, or None when they are off.
        scale: The scale of a decimal, or None for any other type.
        time_zone: The time zone of a zone-aware timestamp, or None for any other type.
    """

    name: str
    type: str
    storage: str
    has_nulls: bool
    fingerprint: str | None = None
    scale: int | None = None
    time_zone: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Soul:
    """The soul of a table: its fingerprints, and what is needed to compute them again.

    Attributes:
        name: The name of the snapshot.
        options: The options the table was captured with.
        columns: The columns, in table order.
        row_count: The number of rows.
        schema_fingerprint: The fingerprint of the column names and types, in lower-case hex.
        content_fingerprint: The fingerprint of the whole table, in lower-case hex.
        fingerprint_spec: The version of the fingerprint specification that the hashes follow.
        store_format: The version of the store format that the JSON form follows.
    """

    name: str
    options: CaptureOptions
    columns: tuple[Column, ...]
    row_count: int
    schema_fingerprint: str
    content_fingerprint: str
    fingerprint_spec: int = FINGERPRINT_SPEC_VERSION
    store_format: int = STORE_FORMAT_VERSION

    def to_json(self) -> str:
        """Return the text of the baseline file, which is the same for equal souls."""
        data = asdict(self)
        data["columns"] = [
            {key: value for key, value in column.items() if value is not None}
            for column in data["columns"]
        ]
        if self.options.schema is not None:
            data["options"]["schema"] = {
                name: str(arrow) for name, arrow in self.options.schema.items()
            }
        return json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"

    @classmethod
    def from_json(cls, text: str) -> Soul:
        """Return the soul that the text of a baseline file describes.

        Args:
            text: What `to_json` returned.

        Raises:
            BaselineFormatError: If the text is not what the store format describes, or follows
                another version of it or of the fingerprint specification.
        """
        try:
            file = Node(json.loads(text, object_pairs_hook=_unique_keys), "", _invalid)
        except (RecursionError, ValueError) as err:  # the first from a file nested too deeply
            msg = (
                f"The baseline file is not valid JSON: {err}. The usual cause is a merge conflict "
                f"whose markers are still in the file. {_REMEDY}"
            )
            raise BaselineFormatError(msg) from err
        # First, because a file of another version may differ from this one in everything else.
        file.require_version("store_format", "store format", STORE_FORMAT_VERSION)
        file.require_version(
            "fingerprint_spec", "fingerprint specification", FINGERPRINT_SPEC_VERSION
        )
        file.refuse_unknown_keys(_names(cls))
        return cls(
            name=file.child("name").read(str),
            options=_read_options(file.child("options")),
            columns=_read_columns(file.child("columns")),
            row_count=file.child("row_count").read_count(),
            schema_fingerprint=file.child("schema_fingerprint").read_hash(),
            content_fingerprint=file.child("content_fingerprint").read_hash(),
        )


@dataclass(frozen=True, slots=True)
class Capture:
    """What a capture gives: the soul of a table, and the data that a frozen copy is made of.

    Attributes:
        soul: The soul of the table.
        values: The table that was hashed, before rounding: decoded, and converted to the declared
            types.
        row_hashes: The hash of each row, in table order, as `fixed_size_binary[32]`, or None when
            they are not kept.
        unfit: Why each column that does not fit the type declared for it does not, by its name.
            Such a column was hashed as it arrived.
    """

    soul: Soul
    values: pa.Table
    row_hashes: pa.ChunkedArray | None
    unfit: Mapping[str, str]


def capture(  # noqa: PLR0913  # the switches of a capture, by keyword
    table: pa.Table,
    name: str,
    options: CaptureOptions,
    *,
    column_fingerprints: bool,
    keep_row_hashes: bool = False,
    keep_unfit: bool = False,
) -> Capture:
    """Capture the soul of a table.

    A column that the declared schema names and the table lacks is ignored.

    Args:
        table: The table as it arrived.
        name: The name of the snapshot.
        options: The capture options.
        column_fingerprints: Whether to compute the fingerprint of each column.
        keep_row_hashes: Whether to return the hash of each row.
        keep_unfit: Whether to hash a column that does not fit its declared type as it arrived, and
            to say so in the result, instead of raising.

    Raises:
        UnsupportedDataError: If a column name is duplicated, or a column's type or a value cannot
            be fingerprinted.
        DeclaredSchemaError: If a column does not fit the type declared for it, unless `keep_unfit`
            is given.
    """
    declared = options.schema or {}
    unfit: dict[str, str] = {}
    prepared = prepare(table)
    for index, column_name in enumerate(prepared.column_names):
        if column_name in declared:
            try:
                column = convert(
                    column_name,
                    prepared.column(index),
                    declared[column_name],
                    nan_is_null=options.nan_is_null,
                )
            except DeclaredSchemaError as err:
                if not keep_unfit:
                    raise
                unfit[column_name] = str(err)
                continue
            prepared = prepared.set_column(index, column_name, column)
    result = fingerprint(
        prepared,
        rounding=options.rounding,
        row_order=options.row_order,
        column_order=options.column_order,
        nan_is_null=options.nan_is_null,
        column_fingerprints=column_fingerprints,
        keep_row_hashes=keep_row_hashes,
    )
    columns = []
    # The table is still as it arrived: `prepare` and `set_column` return new ones.
    for arrow, one in zip(table.schema.types, result.columns, strict=True):
        plain = plain_type(arrow)
        columns.append(
            Column(
                name=one.name,
                type=one.logical_type.value,
                storage=storage_name(arrow),
                has_nulls=one.has_nulls,
                fingerprint=one.fingerprint,
                scale=plain.scale if pa.types.is_decimal(plain) else None,
                time_zone=plain.tz if pa.types.is_timestamp(plain) else None,
            )
        )
    soul = Soul(
        name=name,
        options=options,
        columns=tuple(columns),
        row_count=result.row_count,
        schema_fingerprint=result.schema,
        content_fingerprint=result.content,
    )
    return Capture(soul, prepared, result.row_hashes, unfit)


def require_bool(option: str, given: object, *, allowed: str = "True or False") -> None:
    """Refuse a value of an option that is not a bool.

    Args:
        option: The name of the option, for the error message.
        given: The value.
        allowed: What the message says to give.

    Raises:
        OptionError: If the value is not a bool.
    """
    if type(given) is not bool:
        kind = type(given).__name__
        msg = f"The option {option} is a {kind}, which is not a bool. Give {allowed}."
        raise OptionError(msg)


def _require_mapping(option: str, given: object, allowed: str) -> None:
    if not isinstance(given, Mapping):
        msg = (
            f"The {option} is a {type(given).__name__}, which is not a mapping of column names. "
            f"Give {allowed}."
        )
        raise OptionError(msg)


def _is_places(value: object) -> TypeGuard[int]:
    return type(value) is int and 0 <= value <= _MOST_PLACES


# --- Reading a file -----------------------------------------------------------------------------


class Node(NamedTuple):
    """A value of a baseline or configuration file, and its place, such as `columns[2].type`.

    `error` makes the error that says what is wrong at which place of the file.
    """

    value: object
    place: str
    error: Callable[[str], IcecrownError]

    def refuse(self, problem: str) -> NoReturn:
        place = self.place or "the top level"
        raise self.error(place + " " + problem) from None

    def read(self, kind: type[_T]) -> _T:
        # Not isinstance, which takes true for an integer.
        if type(self.value) is not kind:
            self.refuse(f"must be {_JSON_TYPES[kind]}")
        return self.value

    def read_count(self) -> int:
        count = self.read(int)
        if count < 0:
            self.refuse("must not be negative")
        return count

    def read_hash(self) -> str:
        text = self.read(str)
        if not _HASH.fullmatch(text):
            self.refuse("must be 64 lower-case hexadecimal digits")
        return text

    def read_places(self) -> int:
        if not _is_places(self.value):
            self.refuse(f"must be an integer from 0 to {_MOST_PLACES}")
        return self.value

    def read_logical_type(self) -> str:
        name = self.read(str)
        if name not in _LOGICAL_TYPES:
            self.refuse(f"is {name!r}, which is not a logical type")
        return name

    def read_arrow_type(self) -> pa.DataType:
        name = self.read(str)
        try:
            return type_named(name)
        except ValueError:
            return self.refuse(f"is {name!r}, which is not a type name or needs a newer pyarrow")

    def children(self) -> dict[str, Node]:
        prefix = f"{self.place}." if self.place else ""
        return {
            key: self._replace(value=value, place=prefix + key)
            for key, value in self.read(dict).items()
        }

    def child(self, key: str) -> Node:
        children = self.children()
        if key not in children:
            self.refuse(f'lacks the key "{key}"')
        return children[key]

    def refuse_unknown_keys(self, known: Iterable[str]) -> None:
        for key, node in self.children().items():
            if key not in known:
                node.refuse("is not a key that this release of Project Icecrown knows")

    def require_version(self, key: str, what: str, known: int) -> None:
        version = self.child(key).read(int)
        if version != known:
            remedy = "Delete the file and freeze the snapshot again."
            if version > known:
                remedy = (
                    "Upgrade Project Icecrown to a release that reads it, or delete the file and "
                    "freeze the snapshot again."
                )
            msg = (
                f"The baseline file follows version {version} of the {what}, and this release of "
                f"Project Icecrown reads version {known}. {remedy}"
            )
            raise BaselineFormatError(msg)


def _names(kind: type[Soul | CaptureOptions | Column]) -> set[str]:
    return {one.name for one in fields(kind)}


def _invalid(problem: str) -> BaselineFormatError:
    return BaselineFormatError(f"The baseline file is invalid: {problem}. {_REMEDY}")


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Build an object of the file, where `json` alone would keep the last of two equal keys."""
    found: dict[str, object] = {}
    for key, value in pairs:
        if key in found:
            msg = (
                f'The baseline file is invalid: the key "{key}" is given twice in one object. The '
                f"usual cause is a merge that kept both sides. {_REMEDY}"
            )
            raise BaselineFormatError(msg)
        found[key] = value
    return found


def _read_options(node: Node) -> CaptureOptions:
    node.refuse_unknown_keys(_names(CaptureOptions))
    schema, index = node.child("schema"), node.child("index")
    rounding = node.child("rounding").children()
    return CaptureOptions(
        schema=None
        if schema.value is None
        else {name: one.read_arrow_type() for name, one in schema.children().items()},
        rounding={name: one.read_places() for name, one in rounding.items()},
        row_order=node.child("row_order").read(bool),
        column_order=node.child("column_order").read(bool),
        nan_is_null=node.child("nan_is_null").read(bool),
        index=None if index.value is None else index.read(bool),
    )


def _read_columns(node: Node) -> tuple[Column, ...]:
    columns: dict[str, Column] = {}
    for position, value in enumerate(node.read(list)):
        one = node._replace(value=value, place=f"{node.place}[{position}]")
        one.refuse_unknown_keys(_names(Column))
        given = one.children()
        name = one.child("name").read(str)
        if name in columns:
            one.child("name").refuse(f'is "{name}", which an earlier column has too')
        columns[name] = Column(
            name=name,
            type=one.child("type").read_logical_type(),
            storage=one.child("storage").read(str),
            has_nulls=one.child("has_nulls").read(bool),
            fingerprint=given["fingerprint"].read_hash() if "fingerprint" in given else None,
            scale=given["scale"].read(int) if "scale" in given else None,
            time_zone=given["time_zone"].read(str) if "time_zone" in given else None,
        )
    return tuple(columns.values())
