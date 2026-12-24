"""Time `freeze` on one million rows by ten columns, on one core. Run by hand, never by pytest.

The command, the target and the recorded baseline are in `tests/README.md`.
"""

from __future__ import annotations

import os
import platform
import sys
import time
from contextlib import suppress
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

import pyarrow as pa

from icecrown import freeze

ROWS = 1_000_000
RUNS = 3
PRIME = 2_147_483_647
STATUSES = ("new", "paid", "shipped", "returned")


def make_table() -> pa.Table:
    # Arithmetic instead of a random generator, whose sequence could differ between versions.
    mixed = [row * 1_103_515_245 % PRIME for row in range(ROWS)]
    return pa.table(
        {
            "id": pa.array(range(ROWS), pa.int64()),
            "quantity": pa.array([None if n % 10 == 0 else n % 100 for n in mixed], pa.int32()),
            "price": pa.array([n / 1_000 for n in mixed], pa.float64()),
            "paid": pa.array([n % 2 == 0 for n in mixed], pa.bool_()),
            "status": pa.array([STATUSES[n % len(STATUSES)] for n in mixed], pa.string()),
            "email": pa.array([f"user{n}@example.org" for n in mixed], pa.string()),
            "day": pa.array([n % 20_000 for n in mixed], pa.int32()).cast(pa.date32()),
            "at": pa.array([n * 1_000_003 for n in mixed], pa.timestamp("us", "UTC")),
            "waited": pa.array(mixed, pa.duration("ms")),
            "amount": pa.array([Decimal(n).scaleb(-2) for n in mixed], pa.decimal128(12, 2)),
        }
    )


def hold_to_one_core() -> str:
    """Hold pyarrow and the process to one core, and return what was possible."""
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    if sys.platform == "linux":
        core = {min(os.sched_getaffinity(0))}
        # Each thread has its own setting, and the imports have started some already.
        for thread in Path("/proc/self/task").iterdir():
            with suppress(ProcessLookupError):  # it may have ended since it was listed
                os.sched_setaffinity(int(thread.name), core)
        held = "pyarrow and the process held to one core"
    else:
        held = "pyarrow held to one thread, the process not held to one core on this platform"
    return held


def time_freeze(table: pa.Table, *, column_fingerprints: bool) -> list[float]:
    seconds = []
    for _ in range(RUNS):
        with TemporaryDirectory() as directory:
            start = time.perf_counter()
            freeze(table, "bench", column_fingerprints=column_fingerprints, directory=directory)
            seconds.append(time.perf_counter() - start)
    return seconds


def main() -> None:
    # First, because a thread that starts later inherits the setting.
    held = hold_to_one_core()
    table = make_table()
    lines = [f"{table.num_rows} rows, {table.num_columns} columns; {held}"]
    for label, column_fingerprints in (("with", True), ("without", False)):
        seconds = time_freeze(table, column_fingerprints=column_fingerprints)
        runs = ", ".join(f"{one:.2f}" for one in seconds)
        lines.append(f"{label} column fingerprints: {runs} s; best {min(seconds):.2f} s")
    lines.append(
        f"Python {platform.python_version()}, pyarrow {pa.__version__}, "
        f"{platform.system()} {platform.machine()}, {os.cpu_count()} processors"
    )
    print("\n".join(lines))  # noqa: T201  # the result of a script that is run by hand


if __name__ == "__main__":
    main()
