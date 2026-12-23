"""The fingerprints of a table: of its schema, its content and each column.

The hashes are those of the published specification, `docs/reference/fingerprint-spec.md`. Python
code runs once per hash here and nowhere else, so the speed of a capture is decided in `_digests`.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial
from hashlib import blake2b
from itertools import pairwise
from typing import TYPE_CHECKING

import pyarrow as pa  # type: ignore[import-untyped]  # pyarrow ships no type information
import pyarrow.compute as pc  # type: ignore[import-untyped]  # pyarrow ships no type information

from icecrown._canon import encode, encode_name, settle
from icecrown._types import logical_type
from icecrown._versions import FINGERPRINT_SPEC_VERSION

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

    from icecrown._types import LogicalType

_BATCH_ROWS = 65_536
_HASH_BYTES = 32
_MODULUS = 2**256


@dataclass(frozen=True, slots=True)
class ColumnFingerprint:
    """What a capture records about one column.

    `has_nulls` says whether a value is missing as it was hashed, so a NaN that counts as missing is
    included. `fingerprint` is None when the column fingerprints are off.
    """

    name: str
    logical_type: LogicalType
    has_nulls: bool
    fingerprint: str | None


@dataclass(frozen=True, slots=True)
class Fingerprints:
    """The fingerprints of a table in lower-case hex, its columns in table order.

    `row_hashes` holds the hash of each row, in table order, as `fixed_size_binary[32]`. It is None
    when they are not kept.
    """

    schema: str
    content: str
    row_count: int
    columns: tuple[ColumnFingerprint, ...]
    row_hashes: pa.ChunkedArray | None


def fingerprint(  # noqa: PLR0913  # the capture options, by keyword
    table: pa.Table,
    *,
    rounding: Mapping[str, int],
    row_order: bool,
    column_order: bool,
    nan_is_null: bool,
    column_fingerprints: bool,
    keep_row_hashes: bool,
) -> Fingerprints:
    """Return the fingerprints of a table, in one pass over its data.

    Args:
        table: A table that `prepare` returned, its declared columns converted.
        rounding: The number of decimal places, from 0 to 15, of each float column to round.
        row_order: Whether the order of the rows counts.
        column_order: Whether the order of the columns counts.
        nan_is_null: Whether a NaN is a missing value.
        column_fingerprints: Whether to compute the fingerprint of each column.
        keep_row_hashes: Whether to return the hash of each row.

    Raises:
        UnsupportedDataError: If a value or a column type cannot be encoded.
    """
    types = {field.name: logical_type(field.name, field.type) for field in table.schema}
    order = _blake2b("order")()
    row_sum = 0
    cell_sums = dict.fromkeys(types, 0)
    null_counts = dict.fromkeys(types, 0)
    kept = []
    for batch in _batches(table):
        cells = {}
        for name, array in zip(types, batch.columns, strict=True):
            settled = settle(array, places=rounding.get(name), nan_is_null=nan_is_null)
            null_counts[name] += settled.null_count
            cells[name] = encode(name, settled)
            if column_fingerprints:
                cell_sums[name] += _cell_sum(cells[name])
        hashes = row_hashes(cells, batch.num_rows)
        if row_order:
            order.update(b"".join(hashes))
        else:
            row_sum += sum(_numbers(hashes))
        if keep_row_hashes:
            # An Arrow array takes less than half the memory of the list of bytes.
            kept.append(pa.array(hashes, pa.binary(_HASH_BYTES)))

    rows = table.num_rows.to_bytes(8, "little")
    schema = _schema_fingerprint(types, column_order=column_order)
    combined = order.digest() if row_order else _sum_bytes(row_sum)
    content = _blake2b("table")(bytes([row_order]) + rows + schema + combined)
    columns = []
    for name, logical in types.items():
        data = _name_and_tag(name, logical) + rows + _sum_bytes(cell_sums[name])
        digest = _blake2b("column")(data).hexdigest() if column_fingerprints else None
        columns.append(ColumnFingerprint(name, logical, null_counts[name] > 0, digest))
    return Fingerprints(
        schema=schema.hex(),
        content=content.hexdigest(),
        row_count=table.num_rows,
        columns=tuple(columns),
        row_hashes=pa.chunked_array(kept, pa.binary(_HASH_BYTES)) if keep_row_hashes else None,
    )


def row_hashes(cells: Mapping[str, pa.Array], rows: int) -> list[bytes]:
    """Return the hash of each row of a batch.

    Args:
        cells: The encoded cells of each column, by its name.
        rows: The number of rows, which a table without columns has too.
    """
    if not cells:
        return [_blake2b("row")().digest()] * rows
    in_name_order = [cells[name] for name in sorted(cells)]
    separator = pa.scalar(b"", pa.large_binary())
    return _digests("row", pc.binary_join_element_wise(*in_name_order, separator))


def _schema_fingerprint(types: Mapping[str, LogicalType], *, column_order: bool) -> bytes:
    names = list(types) if column_order else sorted(types)
    return _blake2b("schema")(b"".join(_name_and_tag(name, types[name]) for name in names)).digest()


def _name_and_tag(name: str, logical: LogicalType) -> bytes:
    return encode_name(name) + bytes([logical.tag])


def _batches(table: pa.Table) -> Iterator[pa.RecordBatch]:
    for start in range(0, table.num_rows, _BATCH_ROWS):
        # pyarrow does not shorten a slice that runs past the end of a table without columns.
        rows = min(_BATCH_ROWS, table.num_rows - start)
        # A table put together from many small pieces would otherwise come in batches as small.
        yield from table.slice(start, rows).combine_chunks().to_batches()


def _cell_sum(cells: pa.Array) -> int:
    """Return the sum of the hashes of a column's cells, hashing equal cells once."""
    distinct = pc.value_counts(cells)
    counts = distinct.field(1)
    times = _int64s(counts.buffers()[1], counts.offset, len(counts))
    numbers = _numbers(_digests("cell", distinct.field(0)))
    return sum([number * count for number, count in zip(numbers, times, strict=True)])


def _digests(label: str, data: pa.Array) -> list[bytes]:
    """Return the hash of each value of a `large_binary` array that has values and no nulls."""
    _, offsets, content = data.buffers()
    bounds = _int64s(offsets, data.offset, len(data) + 1)
    view = memoryview(content)
    hasher = _blake2b(label)
    return [hasher(view[start:end]).digest() for start, end in pairwise(bounds)]


def _int64s(buffer: pa.Buffer, start: int, length: int) -> list[int]:
    # Reading the memory is several times faster than to_pylist in pyarrow 18.
    return memoryview(buffer).cast("q")[start : start + length].tolist()


def _numbers(hashes: list[bytes]) -> list[int]:
    return [int.from_bytes(one, "little") for one in hashes]


def _sum_bytes(total: int) -> bytes:
    return (total % _MODULUS).to_bytes(_HASH_BYTES, "little")


def _blake2b(label: str) -> partial[blake2b]:
    person = f"icecrown{FINGERPRINT_SPEC_VERSION}.{label}".encode()
    return partial(blake2b, digest_size=_HASH_BYTES, person=person)
