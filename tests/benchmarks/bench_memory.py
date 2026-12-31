"""Measure the memory that `freeze`, `diff` and `thaw` need for a large table. Run by hand only.

The command, the target and the recorded baseline are in `tests/README.md`. Linux and macOS only.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import resource
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from icecrown import diff, freeze, thaw
from icecrown._store import read_baseline

if TYPE_CHECKING:
    from collections.abc import Callable

ROWS = 5_000_000
COLUMNS = 50
# As many rows as pyarrow puts into a row group of its own accord, or nearly.
CHUNK = 1_000_000
SHIFTED = 1_000
STATUSES = pa.array(["new", "paid", "shipped", "returned"])
GIGABYTE = 10**9


# --- The two tables -----------------------------------------------------------------------------


def make_chunk(start: int, rows: int, *, edited: bool) -> pa.Table:
    """Return some rows of the table, in which one of 128 has other values when it is edited."""
    ids = pa.array(range(start, start + rows), pa.int64())
    edit = pc.equal(pc.bit_wise_and(ids, 127), 0).cast(pa.int64())
    columns = {"id": ids}
    for place in range(1, COLUMNS):
        # Arithmetic instead of a random generator, whose sequence could differ between versions.
        mixed = pc.multiply(pc.add(ids, place), 1_103_515_245)
        mixed = pc.bit_wise_and(pc.shift_right(mixed, 8), 2**31 - 1)
        if edited:
            mixed = pc.add(mixed, edit)
        columns[f"c{place}"] = make_column(place, mixed)
    return pa.table(columns)


def make_column(place: int, mixed: pa.Array) -> pa.Array:
    """Return a column of one of seven types, by its place."""
    digit = pc.bit_wise_and(mixed, 3)
    makers: list[Callable[[], pa.Array]] = [
        lambda: pc.if_else(pc.equal(digit, 0), None, pc.bit_wise_and(mixed, 1023)).cast(pa.int32()),
        lambda: pc.divide(mixed.cast(pa.float64()), 1000.0),
        lambda: pc.equal(digit, 1),
        lambda: STATUSES.take(digit),
        lambda: pc.binary_join_element_wise("user", mixed.cast(pa.string()), "@example.org", ""),
        lambda: pc.multiply(mixed, 1_000_003).cast(pa.timestamp("us", "UTC")),
        lambda: mixed.cast(pa.decimal128(19, 0)).cast(pa.decimal128(21, 2)),
    ]
    return makers[place % len(makers)]()


def write(rows: int) -> str:
    """Write both tables, a chunk at a time."""
    size = 0
    for name, first, edited in (("before", 0, False), ("after", SHIFTED, True)):
        writer = None
        for start in range(first, first + rows, CHUNK):
            chunk = make_chunk(start, min(CHUNK, first + rows - start), edited=edited)
            size += chunk.nbytes
            writer = writer or pq.ParquetWriter(f"{name}.parquet", chunk.schema)
            writer.write_table(chunk)
        if writer:
            writer.close()
    return f"{size / 2 / GIGABYTE:.2f} GB in memory per table"


# --- What is measured ---------------------------------------------------------------------------


def diff_files(_rows: int) -> str:
    return str(diff("before.parquet", "after.parquet", key="id")).splitlines()[0]


def freeze_copy(_rows: int) -> str:
    return f"{freeze('before.parquet', 'bench', frozen_copy=True).row_count} rows"


def diff_copy(_rows: int) -> str:
    soul = read_baseline(Path(".icecrown"), "bench")
    return str(diff(soul, "after.parquet", key="id")).splitlines()[0]


def thaw_copy(_rows: int) -> str:
    return f"{thaw('bench').num_rows} rows"


# In this order, because the later steps read what the earlier ones wrote.
STEPS: dict[str, Callable[[int], str]] = {
    "write": write,
    "diff of two Parquet files": diff_files,
    "freeze with a frozen copy": freeze_copy,
    "diff with the frozen copy": diff_copy,
    "thaw": thaw_copy,
}


def peak_memory() -> int:
    """Return the most memory that this process has held at once, in bytes."""
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak if sys.platform == "darwin" else peak * 1024


def measure(step: str, rows: int, folder: str) -> tuple[str, float, float]:
    """Run a step in a process of its own, and return its outcome, its peak in GB and its time."""
    command = [sys.executable, __file__, "--rows", str(rows), "--step", step]
    start = time.perf_counter()
    done = subprocess.run(command, cwd=folder, check=True, stdout=subprocess.PIPE, text=True)
    outcome, peak = json.loads(done.stdout)
    return outcome, peak / GIGABYTE, time.perf_counter() - start


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=ROWS)
    parser.add_argument("--step", choices=STEPS, help="run this step alone, in this process")
    options = parser.parse_args()
    if options.step:
        outcome = STEPS[options.step](options.rows)
        print(json.dumps([outcome, peak_memory()]))  # noqa: T201  # read by the process above
        return
    with TemporaryDirectory() as folder:
        for step in STEPS:
            outcome, peak, seconds = measure(step, options.rows, folder)
            line = f"{step}: peak {peak:.2f} GB, {seconds:.0f} s; {outcome}"
            print(line, flush=True)  # noqa: T201  # the result of a script that is run by hand
    print(  # noqa: T201
        f"{options.rows} rows, {COLUMNS} columns; Python {platform.python_version()}, "
        f"pyarrow {pa.__version__}, {platform.system()} {platform.machine()}, "
        f"{os.cpu_count()} processors"
    )


if __name__ == "__main__":
    main()
