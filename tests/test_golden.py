"""Baselines that are committed, which every supported machine has to reproduce."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pyarrow as pa  # type: ignore[import-untyped]  # pyarrow ships no type information
import pytest

import reference
from icecrown import freeze, verify
from icecrown._types import logical_type
from test_types import make

# The files below are pinned: every platform, Python and pyarrow of the CI matrix has to write the
# same bytes. The only reasons to change them are a new version of the fingerprint specification or
# of the store format (R6), so a difference is a bug in the package, not in the files.
GOLDEN = Path(__file__).parent / "golden"

INF = float("inf")
NAN = float("nan")
DAY = 86_400 * 10**9

# Each column as its type and values; a temporal value is its stored count, of days for a date and
# of nanoseconds otherwise, which is also what the reference takes.
COLUMNS: dict[str, tuple[pa.DataType, list[object]]] = {
    "whole": (pa.int64(), [1, -(2**63), 2**53 + 1, None, 0, 100]),
    "large": (pa.uint64(), [2**63, 2**64 - 1, None, 2**63 + 1, 0, 2**63]),
    # Rounded to 2 places, 0.09999999999999999 is 0.1 by the specification; pc.round leaves it.
    "real": (pa.float64(), [-0.0, NAN, INF, 0.09999999999999999, 2.675, None]),
    "flag": (pa.bool_(), [True, False, None, True, False, True]),
    "caf\u00e9": (pa.string(), ["Zo\u00eb", "Zoe\u0308", "", "\u51ac", None, "\U0001f9ca\n"]),
    "bytes": (pa.binary(), [b"", b"\x00\xff", None, b"\xc3", b"abc", b"\x00"]),
    "day": (pa.date32(), [0, -1, -25_567, None, 20_000, 1]),
    "clock": (pa.time64("ns"), [0, DAY - 1, None, 1, DAY // 2, 1_000]),
    "naive": (pa.timestamp("ns"), [0, -1, 1_700_000_000_123_456_789, None, -(10**9), -DAY - 1]),
    "aware": (
        pa.timestamp("ns", "Europe/Paris"),
        [None, 0, -1, 1_700_000_000_123_456_789, -DAY - 1, DAY],
    ),
    "span": (pa.duration("ns"), [0, -1, DAY, None, -DAY - 1, 1_500_000_000]),
    "amount": (
        pa.decimal128(12, 2),
        [Decimal("0.00"), Decimal("1.10"), Decimal(-100), None, Decimal("-0.05"), Decimal(7)],
    ),
    "nothing": (pa.null(), [None] * 6),
}
TABLE = pa.table({name: make(values, arrow) for name, (arrow, values) in COLUMNS.items()})

OPTIONS: dict[str, dict[str, Any]] = {
    "defaults": {},
    "every-option": {
        "schema": pa.schema(
            {"whole": pa.decimal128(38, 2), "day": pa.timestamp("ms"), "nothing": pa.string()}
        ),
        "rounding": {"real": 2},
        "row_order": True,
        "column_order": True,
        "nan_is_null": False,
        "index": False,
    },
}
# The columns that these options change before they are hashed, as they are then.
HASHED: dict[str, dict[str, tuple[pa.DataType, list[object]]]] = {
    "defaults": {"real": (pa.float64(), [0.0, None, INF, 0.09999999999999999, 2.675, None])},
    "every-option": {
        "whole": (
            pa.decimal128(38, 2),
            [Decimal(1), Decimal(-(2**63)), Decimal(2**53 + 1), None, Decimal(0), Decimal(100)],
        ),
        "day": (pa.timestamp("ns"), [0, -DAY, -25_567 * DAY, None, 20_000 * DAY, DAY]),
        "real": (pa.float64(), [0.0, NAN, INF, 0.1, 2.68, None]),
        "nothing": (pa.string(), [None] * 6),
    },
}

each_snapshot = pytest.mark.parametrize("name", list(OPTIONS))


@each_snapshot
def test_freezing_writes_the_committed_bytes(tmp_path: Path, name: str) -> None:
    freeze(TABLE, name, directory=tmp_path, **OPTIONS[name])
    file = Path("snapshots", f"{name}.json")
    assert (tmp_path / file).read_bytes() == (GOLDEN / file).read_bytes()


@each_snapshot
def test_the_table_matches_the_committed_baseline(name: str) -> None:
    result = verify(TABLE, name, directory=GOLDEN)
    assert result.matches, str(result)


@each_snapshot
def test_the_committed_fingerprints_are_those_of_the_reference(name: str) -> None:
    baseline = json.loads((GOLDEN / "snapshots" / f"{name}.json").read_text(encoding="utf-8"))
    row_order, column_order = (
        baseline["options"][option] for option in ("row_order", "column_order")
    )
    columns: list[reference.Column] = [
        (column, logical_type(column, arrow), values)
        for column, (arrow, values) in (COLUMNS | HASHED[name]).items()
    ]
    assert baseline["schema_fingerprint"] == (
        reference.schema(columns, column_order=column_order).hex()
    )
    assert baseline["content_fingerprint"] == (
        reference.content(
            columns, TABLE.num_rows, row_order=row_order, column_order=column_order
        ).hex()
    )
    assert {one["name"]: one["fingerprint"] for one in baseline["columns"]} == {
        column: reference.column(column, logical, values).hex()
        for column, logical, values in columns
    }
