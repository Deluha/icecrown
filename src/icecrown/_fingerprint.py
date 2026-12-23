"""Row hashes, and the content and column fingerprints built from them.

The hashes are those of the published specification, `docs/reference/fingerprint-spec.md`. Python
code runs once per hash here and nowhere else, so the speed of a capture is decided in `_digests`.
"""

from __future__ import annotations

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

_BATCH_ROWS = 65_536
_HASH_BYTES = 32
_MODULUS = 2**256


def fingerprint(  # noqa: PLR0913  # the capture options, by keyword
    table: pa.Table,
    schema: bytes,
    *,
    rounding: Mapping[str, int],
    row_order: bool,
    nan_is_null: bool,
    column_fingerprints: bool,
) -> tuple[bytes, dict[str, bytes]]:
    """Return the content fingerprint of a table and the fingerprint of each column.

    Args:
        table: A table that `prepare` returned, its declared columns converted.
        schema: The schema fingerprint.
        rounding: The number of decimal places, from 0 to 15, of each float column to round.
        row_order: Whether the order of the rows counts.
        nan_is_null: Whether a NaN is a missing value.
        column_fingerprints: Whether to compute them; without them the second result is empty.

    Raises:
        UnsupportedDataError: If a value cannot be encoded.
    """
    order = _blake2b("order")()
    row_sum = 0
    cell_sums = dict.fromkeys(table.column_names, 0) if column_fingerprints else {}
    for batch in _batches(table):
        cells = {}
        for name, array in zip(batch.schema.names, batch.columns, strict=True):
            settled = settle(array, places=rounding.get(name), nan_is_null=nan_is_null)
            cells[name] = encode(name, settled)
            if column_fingerprints:
                cell_sums[name] += _cell_sum(cells[name])
        hashes = row_hashes(cells, batch.num_rows)
        if row_order:
            order.update(b"".join(hashes))
        else:
            row_sum += sum(_numbers(hashes))

    rows = table.num_rows.to_bytes(8, "little")
    combined = order.digest() if row_order else _sum_bytes(row_sum)
    content = _blake2b("table")(bytes([row_order]) + rows + schema + combined).digest()
    columns = {}
    for name, cell_sum in cell_sums.items():
        tag = bytes([logical_type(name, table.schema.field(name).type).tag])
        data = encode_name(name) + tag + rows + _sum_bytes(cell_sum)
        columns[name] = _blake2b("column")(data).digest()
    return content, columns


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
