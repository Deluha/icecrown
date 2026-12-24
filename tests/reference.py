"""A second implementation of the fingerprint specification, and a reader of its published vectors.

It works on one value at a time with the standard library only, so that it shares no technique, and
no mistake, with the package. A date is a number of days here, any other temporal value a number of
nanoseconds, and a missing value None.
"""

from __future__ import annotations

import math
import re
import struct
from decimal import Decimal
from hashlib import blake2b
from pathlib import Path
from typing import TYPE_CHECKING

from icecrown._types import LogicalType

if TYPE_CHECKING:
    from collections.abc import Sequence

    Column = tuple[str, LogicalType, Sequence[object]]

SPEC = Path(__file__).parents[1] / "docs" / "reference" / "fingerprint-spec.md"


def published(heading: str) -> list[list[str]]:
    """Return the body rows of the last table under a heading, without the code marks."""
    section = SPEC.read_text(encoding="utf-8").split(f"\n### {heading}\n")[1].split("\n#")[0]
    rows = re.findall(r"^\| (.*) \|$", section.split("\n|---")[-1], flags=re.MULTILINE)
    return [[part.strip() for part in row.replace("`", "").split("|")] for row in rows]


# --- Cells --------------------------------------------------------------------------------------


def name_bytes(name: str) -> bytes:
    return struct.pack("<I", len(name.encode())) + name.encode()


def value_bytes(logical: LogicalType, value: object) -> bytes:
    if isinstance(value, bytes):
        content = value
    elif isinstance(value, str):
        content = value.encode()
    elif isinstance(value, bool):
        content = bytes([value])
    elif isinstance(value, Decimal):
        content = decimal_bytes(value)
    elif isinstance(value, float):
        nan = bytes.fromhex("000000000000f87f")
        content = nan if math.isnan(value) else struct.pack("<d", value + 0.0)
    elif isinstance(value, int) and logical is LogicalType.INTEGER:
        content = value.to_bytes(8 if value < 2**63 else 9, "little", signed=True)
    elif isinstance(value, int) and logical in {LogicalType.DATE, LogicalType.TIME}:
        content = struct.pack("<q", value)
    elif isinstance(value, int):
        content = struct.pack("<qI", *divmod(value, 10**9))
    else:
        raise AssertionError(value)
    return content


def decimal_bytes(value: Decimal) -> bytes:
    sign, digits, exponent = value.as_tuple()
    assert isinstance(exponent, int)
    coefficient = int("".join(map(str, digits)))
    if coefficient == 0:
        return b"0E0"
    while coefficient % 10 == 0:
        coefficient //= 10
        exponent += 1
    return f"{'-' * sign}{coefficient}E{exponent}".encode()


def cell(name: str, logical: LogicalType, value: object) -> bytes:
    if value is None:
        return name_bytes(name) + bytes(5)
    content = value_bytes(logical, value)
    return name_bytes(name) + struct.pack("<BI", logical.tag, len(content)) + content


def rounded(value: float, places: int) -> float:
    product = value * 10.0**places
    return float(round(product)) / 10.0**places if math.isfinite(product) else value


# --- Hashes and fingerprints --------------------------------------------------------------------


def digest(label: str, data: bytes) -> bytes:
    person = f"icecrown1.{label}".encode().ljust(16, b"\0")
    return blake2b(data, digest_size=32, person=person).digest()


def total(hashes: Sequence[bytes]) -> bytes:
    numbers = [int.from_bytes(one, "little") for one in hashes]
    return (sum(numbers) % 2**256).to_bytes(32, "little")


def row_hashes(columns: Sequence[Column], rows: int) -> list[bytes]:
    ordered = sorted(columns, key=lambda column: column[0].encode())
    return [
        digest(
            "row", b"".join(cell(name, logical, values[row]) for name, logical, values in ordered)
        )
        for row in range(rows)
    ]


def schema(columns: Sequence[Column], *, column_order: bool) -> bytes:
    ordered = columns if column_order else sorted(columns, key=lambda column: column[0].encode())
    return digest(
        "schema", b"".join(name_bytes(name) + bytes([logical.tag]) for name, logical, _ in ordered)
    )


def content(columns: Sequence[Column], rows: int, *, row_order: bool, column_order: bool) -> bytes:
    hashes = row_hashes(columns, rows)
    combined = digest("order", b"".join(hashes)) if row_order else total(hashes)
    head = struct.pack("<BQ", row_order, rows)
    return digest("table", head + schema(columns, column_order=column_order) + combined)


def column(name: str, logical: LogicalType, values: Sequence[object]) -> bytes:
    cells = total([digest("cell", cell(name, logical, value)) for value in values])
    head = name_bytes(name) + struct.pack("<BQ", logical.tag, len(values))
    return digest("column", head + cells)
