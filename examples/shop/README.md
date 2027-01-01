# Example: a small shop

A pipeline of two steps, with a snapshot of each table it builds.

| Path | What it is |
|---|---|
| `data/orders.csv` | The raw orders, all invented |
| `build.py` | The pipeline: writes `exports/orders.parquet` and `exports/revenue.csv` |
| `icecrown.toml` | The two snapshots: `orders`, one row per order, and `revenue`, one row per country |
| `.icecrown/` | Their committed baselines, and the frozen copy of `revenue` |

## Run it

In this folder, with Icecrown installed:

```bash
python build.py
icecrown verify
```

```text
orders: match. 10 rows.
revenue: match. 3 rows.
2 snapshots: 2 match.
```

## Change something

Set `VAT = 0.21` in `build.py`, build again and verify. Both snapshots drift, and the exit code is 1:

```text
orders: drift. 10 rows, as in the baseline.
  changed: amount
revenue: drift. 3 rows changed. 3 rows before, 3 rows after.
  changed revenue: 3 rows, largest move 3.588
2 snapshots: 2 drift (orders, revenue).
```

The report on `revenue` says more, because `icecrown.toml` gives this snapshot a key, a tolerance and a
frozen copy to compare with. To see the values, run `icecrown diff revenue --show-values`:

```text
diff: different. 3 rows changed. 3 rows before, 3 rows after.
  changed revenue: 3 rows, largest move 3.588
    country="DE": 430.56 -> 434.14799999999997
    country="FR": 300.84000000000003 -> 303.347
    country="ES": 167.88 -> 169.279
```

Was the change intended? Then run `icecrown accept` and commit the files that it changed in `.icecrown/`.
If not, put `VAT = 0.20` back and build again: `icecrown verify` matches.

## The frozen copy is committed here

A frozen copy holds the data itself, so the `.gitignore` that Icecrown writes into `.icecrown/` keeps it
out of version control. This example replaces that line, because its data is invented. Read
[what the store reveals](../../docs/user-guide.md#what-the-store-reveals) before you do the same.
