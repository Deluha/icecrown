# Project Icecrown

**Snapshot testing for tabular data.** Freeze the output of a data pipeline, verify it on every run
or pull request, and see which columns, rows and values changed.

> **Status: in development.** Nothing is released yet. `freeze`, `verify`, `accept` and `diff` are usable
> from Python and as the `icecrown` command, and `thaw` from Python. The scope, the build order and each
> phase's status are in [`ROADMAP.md`](https://github.com/Deluha/icecrown/blob/main/ROADMAP.md).

## What it does

Unit tests cover code, not data. A refactor that "changes nothing" can still shift a rating, drop forty
rows or turn a column from integer to float. Icecrown gives a pipeline the safety net a UI gets from
snapshot tests:

1. **Freeze** a dataset: capture a deterministic fingerprint (and optionally a frozen copy) as the
   baseline.
2. **Verify** on every run or pull request: recompute the fingerprint and compare.
3. **Explain** a mismatch: `verify` names the columns that changed, and `diff` tells by a key how
   many rows were added, removed or changed, and in which columns values moved beyond the declared
   tolerances. From Python, or with `--show-values`, it also gives the rows and the largest moves.
   `diff --schema` compares two schemas. The command writes a report as text, Markdown or JSON.
4. **Accept** an intended change explicitly; the commit that changes the baseline file is the record.
5. **Thaw** a frozen copy back into a table, for example to
   [compare one month with another](https://github.com/Deluha/icecrown/blob/main/docs/user-guide.md#keeping-one-state-per-period).

The baseline is a small, hash-only text file committed next to the code — no cell values — and the same
logical data, with the same column names and logical types, gives the same fingerprint whether it arrives
as an Arrow table, a pandas DataFrame, a Parquet file, a CSV file with declared types or a database. The
fingerprint is a published specification with test vectors.

It is a Python library and an `icecrown` command, with a
[pytest plugin](https://github.com/Deluha/icecrown/blob/main/docs/user-guide.md#in-pytest). There is no server,
no account, and no network access but to a database that you name.

## Quick start

```python
import icecrown
import pyarrow as pa

orders = pa.table({"order_id": [1, 2, 3], "amount": [19.99, 5.0, 42.5]})
icecrown.freeze(orders, "orders")

todays_orders = pa.table({"order_id": [1, 2, 3], "amount": [19.99, 5.0, 40.0]})
result = icecrown.verify(todays_orders, "orders")
if not result:
    print(result)
```

```text
orders: drift. 3 rows, as in the baseline.
  changed: amount
```

Or from a shell or a CI job, with the snapshot declared in `icecrown.toml`:

```toml
[snapshots.orders]
source = "exports/orders.parquet"
```

```bash
icecrown freeze orders    # once; commit the baseline
icecrown verify orders    # exits with 1 on drift
icecrown accept orders    # when the change is intended
```

Without a name, each of the three takes every declared snapshot.

The [quick start](https://github.com/Deluha/icecrown/blob/main/docs/quick-start.md) goes on from here,
[`examples/shop/`](https://github.com/Deluha/icecrown/tree/main/examples/shop) is a small pipeline to run
and to break, and the [user guide](https://github.com/Deluha/icecrown/blob/main/docs/user-guide.md)
has every option, report and exit code.

Installation from PyPI comes with the first release:

```bash
pip install icecrown
```

## Codenames

Each system is named after Icecrown Citadel. **Frostmourne**, the lead feature, is the snapshot engine:
it captures a dataset's *soul* — a deterministic fingerprint of its schema and content — and keeps it in
the Frozen Throne, the snapshot store. The full table is in the
[roadmap](https://github.com/Deluha/icecrown/blob/main/ROADMAP.md#codenames). The codenames appear
in a banner on an interactive terminal only; logs and CI output stay plain.

## Documentation

| For | Read |
|---|---|
| Users | The documentation site, built from [`docs/`](https://github.com/Deluha/icecrown/blob/main/docs/index.md): quick start, user guide, [related tools](https://github.com/Deluha/icecrown/blob/main/docs/comparison.md), [compatibility promise](https://github.com/Deluha/icecrown/blob/main/docs/compatibility.md), fingerprint spec and store format |
| Contributors | [CONTRIBUTING.md](https://github.com/Deluha/icecrown/blob/main/CONTRIBUTING.md): one command, `uv run python tools/verify.py`, runs the checkers, lint, types and tests |
| AI agents | [CLAUDE.md](https://github.com/Deluha/icecrown/blob/main/CLAUDE.md), the operating contract, and the development skill it routes through |
| What changed | `CHANGELOG.md`; what is planned: [ROADMAP.md](https://github.com/Deluha/icecrown/blob/main/ROADMAP.md) |

Security issues: see [SECURITY.md](https://github.com/Deluha/icecrown/blob/main/SECURITY.md). Everyone taking part follows the
[code of conduct](https://github.com/Deluha/icecrown/blob/main/CODE_OF_CONDUCT.md).

## License

[MIT](https://github.com/Deluha/icecrown/blob/main/LICENSE).

## Name

Project Icecrown is an independent open source project, named after the legendary raid as an homage. It is
not affiliated with or endorsed by Blizzard Entertainment, and it has nothing to do with World of Warcraft.
