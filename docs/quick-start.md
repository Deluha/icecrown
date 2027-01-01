# Quick start

From nothing to a check that fails when your data changes.

## 1. Install it

```bash
pip install icecrown
```

pandas DataFrames and databases need [an extra](user-guide.md#installation).

## 2. Declare a snapshot

A snapshot is a name for one table that your pipeline builds. Declare it in `icecrown.toml`, at the root of
your project:

```toml
[snapshots.orders]
source = "exports/orders.parquet"
rounding = { amount = 2 }
```

`source` is a [Parquet file, a CSV file or a query](user-guide.md#references). `rounding` compares the
floats of a column to two decimal places, so a difference in their last digits is no change. The
[configuration file](user-guide.md#the-configuration-file) has more options.

## 3. Freeze it

Build your data, then record it:

```console
$ icecrown freeze
orders: frozen. 1200 rows, 4 columns.
  baseline: .icecrown/snapshots/orders.json
```

Commit `icecrown.toml` and the folder `.icecrown/`. The baseline file holds fingerprints and no cell values;
[what the store reveals](user-guide.md#what-the-store-reveals) has the details.

## 4. Verify it

After each run of the pipeline, or after a refactor that should change nothing:

```console
$ icecrown verify
orders: drift. 1200 rows, as in the baseline.
  changed: amount
```

The [exit code](user-guide.md#exit-codes) is 0 when every snapshot matches, and 1 on drift, so a CI job fails
by itself. There is a ready workflow for [GitHub Actions](user-guide.md#in-github-actions).

## 5. Explain the drift, then decide

`verify` names the columns. To see which rows changed and by how much, Icecrown needs a
[key and a frozen copy](user-guide.md#diff-from-the-command-line) of the earlier data:

```toml
[snapshots.orders]
source = "exports/orders.parquet"
rounding = { amount = 2 }
key = ["order_id"]
frozen_copy = true
```

Run `icecrown accept orders` once to record the copy, and do it while the data is still the one you approved:
after a drift, build the earlier version first, because `accept` takes the data as it is. From then on,
`icecrown diff orders` compares the rows.

Then decide:

- **The change is a mistake**: fix the pipeline, and `icecrown verify` matches again.
- **The change is intended**: run `icecrown accept orders` and commit the baseline. That commit is the record
  of the change, and its message is the place for the reason.

## From Python

The same steps without a configuration file:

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

In a test suite, the fixture of the [pytest plugin](user-guide.md#in-pytest) does this in one line.

## Where to go next

- The [example project](https://github.com/Deluha/icecrown/tree/main/examples/shop): a small pipeline with two
  snapshots, a tolerance and a frozen copy, to run and to break.
- The [user guide](user-guide.md): every option, report and exit code.
- [Related tools](comparison.md): when another tool is the better choice.
