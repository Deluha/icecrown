# User guide

Every command, option and report. The [quick start](quick-start.md) is the short way in.

## Installation

From the first release, 0.1.0, the package is on PyPI:

```bash
pip install icecrown
```

The only runtime dependency is `pyarrow`. DataFrames need the optional extra for pandas:
`pip install "icecrown[pandas]"`. A [database](#databases) needs `pip install "icecrown[sql]"` and the
driver of the database.

## Freeze and verify

`freeze` records the fingerprints of a table as the baseline of a snapshot, and `verify` compares
another table with it. Both take a `pyarrow.Table`, a `pandas.DataFrame` or a
[reference to a file or a database](#references).

```python
import icecrown

icecrown.freeze(orders, "orders", rounding={"amount": 2})

result = icecrown.verify(todays_orders, "orders")
if not result:
    print(result)
```

```text
orders: drift. 1200 rows, as in the baseline.
  changed: amount
  note: paid_at time zone was Europe/Paris, now UTC
```

The baseline is the file `.icecrown/snapshots/orders.json`; the
[store format](reference/store-format.md) describes it. `freeze` never replaces a baseline:
[`accept`](#accept-a-change) does. The check is made before the write, so two `freeze` calls for
one new name at the same time can both succeed, and the last one stays. When `freeze` refuses
anything, it writes nothing.

### Accept a change

When the drift is intended, `accept` replaces the baseline with one of the new table, and the commit that
changes the file is the record:

```python
icecrown.accept(todays_orders, "orders")
```

It takes the arguments of `freeze`, and returns what it recorded. An option that you leave out, or give as
`None`, keeps its value:

- The [capture options](#options) and `column_fingerprints` stay as the baseline has them. An option that
  you give replaces the recorded one as a whole: `rounding={"amount": 3}` drops the rounding of every other
  column. `rounding={}` and `schema=pyarrow.schema([])` clear theirs.
- `frozen_copy` is kept when the store folder holds a copy, which is then replaced as well. The baseline
  does not say whether there was one, so in a clone without the copy, give `frozen_copy=True` to write it.
  `frozen_copy=False` deletes the copy once the new baseline is written. If that call is interrupted, repeat
  it, because a copy left behind counts as one to keep.
- `url_env` is not recorded, so give it each time if the variable is not `ICECROWN_DB_URL`.

When the new table no longer has a column that the recorded `schema` or `rounding` names, `accept` raises an
`OptionError`: give that option without the column. Without a baseline it raises a `BaselineNotFoundError`,
and it does not replace a baseline file that cannot be read: restore that file, or delete it and freeze the
snapshot again. When `accept` refuses anything, it writes nothing.

`icecrown accept NAME` also prints what moved from the earlier baseline to the new one:

```text
orders: accepted. 1200 rows, 3 columns. The earlier baseline had 1200 rows.
  changed: amount
  baseline: .icecrown/snapshots/orders.json
  Commit the baseline file, and say in the message why the data changed.
```

- The lines are those of [`verify`](#the-result). `changed` names every column that kept its type when the
  number of rows changed, because a column fingerprint covers that number. Notes also tell of what changes
  the baseline and no fingerprint, such as another storage type or another order of the columns.
- The values are compared only when both baselines have the same [capture options](#options), because the
  same data has other fingerprints under other options. Otherwise a note names the options that changed. The
  columns and their types are compared all the same, as each baseline records them.
- When the values were not compared, or only such notes remain, the last line asks why the baseline changed,
  and not why the data did.
- With `frozen_copy = true`, a line `frozen copy:` with the path of the copy follows that of the baseline.
- When nothing moved, the first line says that the baseline is the same as before, and there is nothing to
  commit. Only a copy that your repository [commits](#what-the-store-reveals) can still differ, because it
  holds what the fingerprint [leaves out](#read-a-frozen-copy).

### What to commit

Commit the baselines, `.icecrown/snapshots/*.json`, and `.icecrown/.gitignore`, whose one line
`/frozen/` keeps frozen copies out of version control. Icecrown writes `.gitignore` only when it
creates the store folder. If the folder already existed, or a clone came without the file, add it with
that line yourself.

### Options

| Argument of `freeze` | Default | Meaning |
|---|---|---|
| `schema` | `None` | A `pyarrow.Schema` with the types to convert the named columns to before hashing |
| `rounding` | `None` | The number of decimal places, 0 to 15, of each float column to round |
| `row_order` | `False` | Whether the order of the rows counts |
| `column_order` | `False` | Whether the order of the columns counts |
| `nan_is_null` | `True` | Whether a NaN is a missing value |
| `index` | `None` | Whether the [index of a DataFrame](#dataframes) is data |
| `column_fingerprints` | `True` | Whether to record a fingerprint of each column, which names the columns that changed |
| `frozen_copy` | `False` | Whether to keep the values too, in `.icecrown/frozen/`, which [`.gitignore`](#what-to-commit) keeps out of version control; it [holds your data](#what-the-store-reveals), and [`thaw`](#read-a-frozen-copy) reads it |
| `url_env` | `None` | For a reference to a [database](#databases): the name of the environment variable that holds the URL, never the URL itself. `None` means `ICECROWN_DB_URL` |
| `directory` | `".icecrown"` | The store folder |

`verify` uses the options that the baseline recorded, so it needs only the table, the name and the
`directory`. It accepts the first six as well, and raises an `OptionError` when one differs from the
recorded value. A baseline does not record `url_env`, nor the `key` and the `tolerances` that
[`verify` can apply](#tolerances-in-verify).

Rounding does not absorb every small difference: two values that differ only in the last bit can lie on
either side of a rounding boundary, and then round to different results. With `rounding={"amount": 2}`,
2.675 and the float just below it do not match.

### What the store reveals

A baseline holds no values, but its hashes are not salted. The fingerprint of a column with few distinct
values says the most: someone who can guess the values can check the guess against the committed file.
`column_fingerprints=False` leaves the column fingerprints out; the content fingerprint, which stays, has
[the same limit](compatibility.md#what-the-fingerprint-does-not-promise).

A frozen copy holds the values themselves, and only the [`.gitignore`](#what-to-commit) of the store
folder keeps it out of version control. Committing a small one is a supported choice, and it puts those
values in version control; the [store format](reference/store-format.md#frozen-copy) says how.

### The result

Drift is a result, not an exception. The result is true when the table matches, and `str(result)` is the
report above. The report names at most ten columns of each kind and gives at most ten notes, those about
drift first, with a count of the rest, and leaves out the middle of a name or a note of more than 300
characters. These attributes hold everything:

| Attribute | Holds |
|---|---|
| `matches` | Whether the schema is equal, also with tolerances; the values are equal, or [within the tolerances](#tolerances-in-verify); and every column fits its declared type |
| `baseline`, `actual` | What was recorded of the frozen table, and the same of this one |
| `findings` | Each difference, and what else is worth knowing, as a [`Finding`](#findings) |
| `changed_columns` | Columns with other values, or, when the number of rows changed, every column that kept its type; where [tolerances](#tolerances-in-verify) were applied, only the columns with a value beyond its tolerance |
| `added_columns`, `removed_columns` | Columns that only this table has, or only the baseline |
| `retyped_columns` | Columns of another logical type, such as a float that was an integer |
| `unfit_columns` | Columns that do not fit the type that the schema declares |
| `notes` | What else is worth knowing, such as another time zone or decimal scale; there can be notes on a match too |
| `diff` | The [`TableDiff`](#compare-rows) with the frozen copy, when [tolerances](#tolerances-in-verify) needed one, otherwise `None` |

The tuples of column names and the notes are derived from `findings`. A table can drift without a changed
column: the same values, paired differently across rows, are reported as a note.

Data that cannot be fingerprinted, an invalid option, a malformed reference (`ConfigError`), a source
that cannot be read (`SourceError`) and a missing baseline raise an error that derives from
`icecrown.IcecrownError`. Three kinds of error do not: a file-system error in the store folder, such as
a missing permission or a full disk, stays the `OSError` that Python raised; an argument that Python
itself cannot use, such as a number or a path with a null character for `directory`, may raise a
`TypeError` or a `ValueError`; and malformed Arrow data, such as run ends that do not increase, may raise
an error of pyarrow.

### Findings

A `Finding` is one thing that a comparison found. It never holds a value of the table or a hash:

| Field | Holds |
|---|---|
| `kind` | What it says: a `FindingKind`, one of the kinds below |
| `severity` | How much it matters: a `Severity`, which is `breaking`, `warning` or `info` |
| `column` | The column it is about, or `None` for the whole table |
| `before`, `after` | What was there and what is there now, or `None` |
| `detail` | A sentence for what the other fields cannot say, or `None` |

`FindingKind` and `Severity` are string enumerations, so `finding.kind == "added"` works. The severity
depends on the question. `verify` asks for equality, so each difference that counts is breaking and none is
a warning. A [schema diff](#compare-two-schemas) asks whether the second table can stand in for the first.
A dash means that the comparison never reports the kind:

| Kind | In `verify` | In a schema diff | Says | `before`, `after` |
|---|---|---|---|---|
| `changed` | `breaking` | – | The values of the column changed | |
| `added` | `breaking` | `warning` | Only the second table has the column | `after`: its logical type |
| `removed` | `breaking` | `breaking` | Only the baseline, or the first table, has the column | `before`: its logical type |
| `retyped` | `breaking` | `breaking` | The column has another logical type | The two types |
| `unfit` | `breaking` | `breaking` | The column does not fit its declared type; `detail` says why | The type on each side: the recorded one where the baseline or soul is, and the one it arrived as where the table is |
| `reordered` | `breaking` | `warning` | The columns that both have are in another order; in `verify` only when `column_order` is on | |
| `paired` | `breaking` | – | The same values, paired differently across rows; with `row_order`, `detail` says that the rows may be in another order instead | |
| `unattributed` | `breaking` | – | The content differs, and the baseline has no column fingerprints to say where | |
| `converted` | `info` | – | The declared schema makes the column another logical type | The type it arrived as, and the declared one |
| `time_zone` | `info` | `info` | The column has another time zone | The two zones, `none` for none |
| `scale` | `info` | `info` | The column has another decimal scale | The two scales, `none` for none |
| `storage` | – | `info` | The column is stored as another Arrow type; not said of a retyped or unfit column | The two Arrow types, such as `int32` and `int64` |
| `nulls` | – | `info` | The column holds nulls on one side only | `none` and `some`, or the reverse |
| `rows_reordered` | `breaking` | – | The rows that both have are in another order; in `verify` only where [tolerances](#tolerances-in-verify) were applied and `row_order` is on | |
| `tolerances_unapplied` | `breaking` | – | The content differs, and the [tolerances](#tolerances-in-verify) were not applied; `detail` says why | |

A [row diff](#compare-rows) reports the columns as a schema diff does, and three more kinds, each about
the whole table:

| Kind | Severity | Says |
|---|---|---|
| `uncompared` | `breaking` | The rows were not compared; `detail` names the key columns that are the reason, if any |
| `rows_reordered` | `breaking` | As in `verify`; only beside a soul with `row_order` |
| `unkeyed` | `info` | Rows differ, and only a key can tell which of them changed |

### Compare two schemas

`diff_schema` compares the columns of two tables and ignores their values. It needs no baseline and writes
nothing:

```python
diff = icecrown.diff_schema("exports/main.parquet", "exports/branch.parquet")
print(diff)
```

```text
schema: breaking. 2 breaking changes, 2 warnings, 1 note.
  added (warning): channel
  removed: discount
  retyped: amount (was integer, now float)
  warning: the columns are in another order
  note: id storage was int32, now int64
```

The first line gives the outcome and counts the [findings](#findings) of each severity:

| Severity | Findings | Outcome |
|---|---|---|
| `breaking` | A removed, retyped or unfit column | `breaking` |
| `warning` | An added column, or another order of the columns that both have | `compatible` |
| `info` | Another storage type, time zone or decimal scale, or nulls on one side only | `compatible` |

Without any finding the outcome is `equal`. A `SchemaDiff` is true when nothing breaks, and its `findings`
hold each difference. A renamed column reads as one removed and one added column. A changed precision of a
decimal is not reported.

Each side is a table, a [reference](#references), or a `Soul`, which `freeze` returns and a `VerifyResult`
has as `baseline` and `actual`:

- **A table beside a soul** is captured with the options of that soul, so that both have the same declared
  types. A column that cannot be converted to its declared type is `unfit`.
- **Two tables** are captured with the default options, so no type is declared. The columns of a
  [CSV file](#csv-files) are then all strings, and only their names and order can differ.
- **Two souls** are compared as they are. A soul does not record that a column did not fit its declared
  type, so the `baseline` and `actual` of a `VerifyResult` do not show it. Compare with the table itself, or
  read the `findings` of the `VerifyResult`.

`index` says whether the [index of a DataFrame](#dataframes) is data. When it is left out, the soul on the
other side decides. `url_env` names the variable with the URL of a [database](#databases), and is refused
when neither side is a reference.

### Compare rows

`diff` tells which rows of a table were added, removed and changed, and which of their values. A key says
which rows belong together: a column, or a list of columns, whose values together identify a row.

```python
diff = icecrown.diff("exports/main.parquet", "exports/branch.parquet", key="order_id")
print(diff)
```

```text
diff: different. 1 row added, 1 row removed, 2 rows changed. 120 rows before, 120 rows after.
  changed amount: 2 rows, largest move 4.5
  changed status: 1 row
  added (warning): channel
```

The columns with the most changed rows come first, at most ten of them.

Without a key, rows are only counted, and a changed row counts once on each side:

```text
diff: different. 3 rows appeared, 3 rows disappeared. 120 rows before, 120 rows after.
  added (warning): channel
  note: without a key, rows are only counted; a key tells which rows changed
```

The columns that both sides have with the same logical type are compared, and the [findings](#findings)
name the others. A `TableDiff` is true when no row differs and no finding is breaking:

| Attribute | Holds |
|---|---|
| `findings` | How the columns differ, and what else is worth knowing |
| `key` | The names of the key columns |
| `rows_before`, `rows_after` | The number of rows of each side |
| `rows_added`, `rows_removed`, `rows_changed` | How many rows differ, or `None` when that is unknown |
| `rows_within_tolerance` | How many more rows differ, but only within the [tolerances](#tolerances), or `None` |
| `columns` | A `ColumnChange` for each column with a changed value; empty without a key |
| `added`, `removed`, `changed` | An Arrow table with the key columns of those rows, or `None` without a key |

A `ColumnChange` has the name of the `column`, the `count` of rows in which it changed, and in `moves` at
most ten of these changes, the largest first. A `Move` has the values of the `key`, the value `before` and
`after`, each a pyarrow scalar, and the `size`: the distance between two numbers, or between two timestamps
in seconds. It is `None` for another type, and where one of the two is a null or a NaN.

The three tables and the moves hold values of your data. The text and the `repr` of a `TableDiff` never do,
but the size of a move, which both the text and the `repr` of a `Move` give, is derived from two values: a
move from 0 gives the value away. A string or binary value has the large Arrow type, such as `large_string`.

`rows_changed` and `rows_within_tolerance` are `None` without a key. When a key column is missing on one
side, or has another type there, or when the two sides share no column, the rows are not compared: the
counts of differing rows and the three tables are `None`, and the breaking finding `uncompared` says so. A
key that is null in a row, or that two rows of a side share, raises an `OptionError` with the number of such
rows.

To compare with a baseline, freeze it with `frozen_copy=True`, because a baseline file holds no rows. Its
`Soul` as the first side then stands for the [frozen copy](#options) in `directory`:

```python
result = icecrown.verify(today, "orders")
if not result:
    print(icecrown.diff(result.baseline, today, key="order_id"))
```

The table is captured with the options of the soul, so a change that rounding hides from `verify` is no
difference here either. `schema`, `rounding` and `nan_is_null` are therefore refused beside a soul. For two
tables or [references](#references) they apply to both sides, and a [CSV file](#csv-files) needs `schema` to
be compared as anything but text. `index` and `url_env` work as for `diff_schema`.

From the command line, [`icecrown diff`](#diff-from-the-command-line) does the same.

#### Tolerances

`tolerances` says how far the values of a column may move before they count as changed. It needs a key:

```python
diff = icecrown.diff(
    "exports/main.parquet",
    "exports/branch.parquet",
    key="order_id",
    tolerances={
        "amount": icecrown.Tolerance(absolute=0.01),
        "rate": icecrown.Tolerance(relative=1e-6),
    },
)
```

```text
diff: equal. 120 rows.
  within tolerance: 3 rows
```

- **A value passes** when it is within the `absolute` *or* the `relative` tolerance. Both are 0 unless given.
  The relative one is a part of the value before: with 0.01, a value of 200 may move by 2, and one of 0 not
  at all.
- **A row is changed** when any of its values is. A row that differs only within the tolerances is no
  difference, and is counted apart.
- **Integers, floats, decimals and timestamps** can have a tolerance. For a timestamp `absolute` is in seconds
  and `relative` is refused. A tolerance for another type, for a key column or for a column that neither side
  has raises an `OptionError`. A column that has another type on one side only is a finding instead.
  A column of nulls alone may have a tolerance, whatever it holds on other days.
- **A null, a NaN and an infinity never pass**, whatever the tolerance. They still equal themselves, and a NaN
  equals a null unless `nan_is_null` is off.
- **The limit itself passes.** Integers, decimals and timestamps are compared exactly, and a limit given as a
  float counts as the number that it is written as. Floats are compared as such, so a difference that lies
  exactly on the limit may go either way: between 1.1 and 1.2 it is a little less than 0.1. Two floats
  further apart than a float can hold, about 1.8e308, never pass.
- **With `rounding`**, two values are equal when they round to the same number, or when the unrounded values
  are within the tolerance.

#### Tolerances in `verify`

`verify` takes the same `key` and `tolerances`, one never without the other. They need a snapshot with a
[frozen copy](#options), because a baseline holds no values:

```python
icecrown.freeze(orders, "orders", frozen_copy=True)

limits = {"amount": icecrown.Tolerance(absolute=0.01)}
print(icecrown.verify(todays_orders, "orders", key="order_id", tolerances=limits))
```

```text
orders: match. 120 rows.
  within tolerance: 3 rows
```

When the fingerprints are equal, the table matches and the copy is not read. Otherwise the rows of the copy
decide, and the report of a drift gives the counts of a row diff:

```text
orders: drift. 1 row added, 2 rows changed. 120 rows before, 121 rows after.
  changed amount: 2 rows, largest move 4.5
  within tolerance: 3 rows
```

- **`verify` stays stricter than `diff`.** An added column is drift, whatever the rows say. So is another
  order of the columns with `column_order`.
- **When the rows cannot be compared**, the table has drifted, and a note says why the tolerances were not
  applied: the copy is missing, damaged or of another baseline, a key is null or repeated, or a key column is
  missing or has another type. The rest of the report is then that of a `verify` without tolerances. To get a
  copy back, restore the file. A new one from `accept` makes the current data the baseline, drift included,
  and helps only from the next change on.
- **A tolerance that cannot apply**, such as one for an unknown column, is an `OptionError` on every run, also
  when nothing drifted.
- **With `rounding`**, the check of the copy cannot notice a change that rounding hides, nor the rest of
  [this list](#read-a-frozen-copy). The tolerances then apply to the values that the copy holds.
- **The largest move** in the report can give a value away when one side is 0, as [for `diff`](#compare-rows).

Git ignores the copies [by default](#what-to-commit), so a CI job with a fresh checkout has none and reports
any difference of a float as drift. There are two ways out:

- **Commit a small copy**, at the price of [cell values in version control](#what-the-store-reveals).
- **Compare two sources** when the data is too large to commit: run the pipeline twice, once with the code
  before the change and once with the code after it, and give both results to [`diff`](#compare-rows).

### Read a frozen copy

`thaw` returns the table of a [frozen copy](#options), for a snapshot that was frozen with
`frozen_copy=True`:

```python
orders = icecrown.thaw("orders")
```

The result is a `pyarrow.Table` with the values from before rounding, and nothing is written. The copy is
checked against the baseline each time, and a copy that is missing, damaged or of another baseline raises a
`FrozenCopyError`. The check compares fingerprints, so it cannot notice what a fingerprint leaves out:

- a change that the declared `rounding` hides;
- a NaN in the place of a null while `nan_is_null` is on;
- a -0.0 in the place of a 0.0;
- another order of the rows unless `row_order` is on;
- another time zone, decimal scale or storage type of the same values.

A copy does not keep that a column is NOT NULL, or the metadata of the columns and the table. Some types
come back as [another one](reference/store-format.md#frozen-copy) with the same values, such as a
dictionary as its values. The thawed table therefore still matches its baseline in `verify`.

### Keeping one state per period

A store folder holds one state of each snapshot. To keep the state of each month, give each month a store
folder of its own, with a frozen copy:

```python
icecrown.freeze(november, "orders", frozen_copy=True, directory="history/2026-11")
icecrown.freeze(december, "orders", frozen_copy=True, directory="history/2026-12")
```

`thaw` reads one of them, and [`diff`](#compare-rows) compares two:

```python
before = icecrown.thaw("orders", directory="history/2026-11")
after = icecrown.thaw("orders", directory="history/2026-12")
print(icecrown.diff(before, after, key="order_id"))
```

```text
diff: different. 1 row added, 1 row changed. 3 rows before, 4 rows after.
  changed amount: 1 row, largest move 2.5
```

A thawed table brings no options along, so give `rounding` or `nan_is_null` to `diff` if the comparison needs
them.

```{warning}
A frozen copy holds your data. Icecrown writes the `.gitignore` that keeps copies out of version control
only when it creates the store folder itself. If `history/2026-11` already exists, it gets none, and
`git add` stages the values. Put the line `frozen/` into `history/.gitignore` once, before the first
freeze: it covers every period.
```

- **Icecrown records no time.** The name of the folder is the only thing that says which period a state
  belongs to, and nothing checks it.
- **A period is not overwritten by accident**, because `freeze` refuses a snapshot that has a baseline.
  The check is made before the write, so two simultaneous freezes of one new name can both succeed, and
  the last one stays. Let one job freeze a period.
- **Each period is a full copy** of the table. Without `frozen_copy=True` a period is only a baseline, which
  `verify` can compare with a table, but `thaw` and `diff` cannot read.

### Refused columns

The [specification](reference/fingerprint-spec.md#logical-types) lists what is refused. Two cases can
surprise:

- **An extension type**, such as `arrow.uuid`, is also refused where pyarrow does not know it and shows
  the plain type it is stored as, as long as the metadata of the field names it. Cast the column to that
  type: `table.set_column(0, "key", table["key"].cast(pyarrow.binary(16)))`, with 0 for the position of
  the column.
- **A time zone read from a file** can have the path as its name. Give the name of the zone, which keeps
  every instant: `table["paid_at"].cast(pyarrow.timestamp("us", "Europe/Paris"))`, or for a datetime
  column of a DataFrame `frame["paid_at"].dt.tz_convert("Europe/Paris")`. Convert an `object` column with
  `pandas.to_datetime(frame["paid_at"], utc=True)` first.

### References

A reference is a string or a path that names the data, in place of the table:

```python
icecrown.freeze("exports/orders.parquet", "orders")
icecrown.verify("exports/orders.parquet", "orders")
```

The suffix says how to read a file, in upper or lower case. Where the suffix is another one, put the name
of the source in front, in a string: `"parquet:exports/orders.dat"`. A relative path starts at the working
directory.

| Source | Suffix | Reads |
|---|---|---|
| `parquet` | `.parquet` | One Parquet file, with every column that it holds |
| `csv` | `.csv` | One [CSV file](#csv-files), as text apart from the columns that `schema` declares |
| `sql` | `.sql` | The result of the query in the file, or, as `"sql:orders"`, a table of a [database](#databases) |

Only local files are read: a reference with a URI scheme, such as `s3://`, is refused. Download the file
first.

pandas writes the index of a DataFrame into a CSV file as a column, unless told `index=False`, and a column
counts as data here. Into a Parquet file it writes an index as a column too, apart from a `RangeIndex`, such
as the default one or that of the slice `frame[3:6]`: that one is only in the metadata of the file, which is
not read. When such an index is data, make it a column before you write the file:
`frame.reset_index().to_parquet(path)`.

A Parquet file with timestamps of the legacy type INT96 is refused with a `SourceError` when one of them
does not fit in nanoseconds, which reach from 1677 to 2262. Versions of pyarrow before 23 also wrote some
times before 1970 in a form that does not fit. Write the file again with another type of timestamp.

### CSV files

A CSV file has no types, and none are guessed: every column is text, so `001` stays `001`. Declare the
types of the others with `schema`. The baseline records them, and `verify` applies them again:

```python
schema = pyarrow.schema({"order_id": pyarrow.int64(), "amount": pyarrow.decimal128(12, 2)})
icecrown.freeze("exports/orders.csv", "orders", schema=schema)
icecrown.verify("exports/orders.csv", "orders")
```

A number column without a declared type is text, and does not match the same column of a DataFrame.

The format is fixed: UTF-8, with or without a byte-order mark; commas; double quotes, doubled inside a
quoted value, which may hold line breaks; and a first row with the column names. Read a file of another
format with pyarrow or pandas, and pass the table. A quote inside a value that does not start with one is
part of the value.

A file is refused with a `SourceError` when it:

- is empty, or is a header alone without a line break after it;
- is not UTF-8;
- names a column twice;
- has a row with another number of fields than the header, or a blank line and more than one column;
- has text after the closing quote of a value, as in `"big" one`;
- ends inside a quoted value.

A row longer than 16 MiB may be refused too.

An empty field is the empty string in a text column, and a missing value in a column declared as another
type. No other text means a missing value: `NULL` and `NA` are text. A value must denote exactly one value
of the declared type:

| Declared type | Accepted text |
|---|---|
| integer | Digits with an optional sign: `42`, `-7`, `001`. Not `1.0` or `0x1F` |
| float | A decimal number, also with an exponent, read as the nearest float; `inf`, `infinity` and `nan` in any case. Not a number beyond the range of the type |
| decimal | A decimal number, also with an exponent, that the declared precision and scale hold without rounding: `1.50` and `1.500`, but not `1.505`, for a scale of 2 |
| boolean | `true` and `false` in any case. Not `0` or `1` |
| date | `2026-03-01` |
| time | `14:30`, `14:30:05`, `14:30:05.25` |
| timestamp | A date, or a date and a time with a space or a `T` between them. Not with a UTC offset |
| timestamp with a time zone | A date and a time with a UTC offset: `2026-03-01 14:30:05Z`, `+01`, `+0100` or `+01:00` |

A fraction of a second must fit the declared unit. Spaces around a value are not accepted. Binary, duration
and `float16` columns cannot be parsed from text.

When a value does not fit, `freeze` raises a `DeclaredSchemaError`, and `verify` reports the column as
unfit.

### Databases

A database is read through SQLAlchemy, so it needs the `sql` extra and the driver of the database. A
reference is a query file or, in a string, a table or view, with its schema in front if that is not the
default one:

```python
icecrown.freeze("queries/monthly.sql", "monthly")
icecrown.freeze("sql:sales.orders", "orders", url_env="WAREHOUSE_URL")
```

The URL of the database, such as `postgresql+psycopg://user:password@host/shop`, comes only from an
environment variable: `ICECROWN_DB_URL`, or the one that `url_env` names. It is never written to a baseline
or shown in an error. An error of the database is reported by its class and code alone, because its text can
hold the URL or a value: run the query in another client to see the text.

A query file is UTF-8 and holds one `SELECT` statement, which is run as it is written, without parameters.
Reading happens in one transaction, which is always rolled back. That is no protection from a query that
ends the transaction itself, or from a database that commits some statements at once, as MySQL does with
`CREATE TABLE`: use an account that may only read.

With `row_order=True` the reference has to be a query file with an `ORDER BY` outside any parenthesis,
because a database returns the rows of a table in any order. Order by columns that are unique together, or
rows that tie can still change places.

The type of a column follows the values that the driver returns, for a table as for a query:

| Python type of the values | Arrow type |
|---|---|
| `bool`, `float`, `str` | `bool`, `double`, `string` |
| `int` | `int64`; a larger integer is refused |
| `bytes`, `bytearray`, `memoryview` | `binary` |
| `Decimal` | `decimal128(38, s)`, or `decimal256(76, s)` when that is too small, with the most decimal places among the values as `s`; NaN and infinity are refused |
| `date` | `date32[day]` |
| `datetime` | `timestamp[us]`, or `timestamp[us, tz=UTC]` with a time zone |
| `time` without a time zone | `time64[us]` |
| `timedelta` | `duration[us]` |
| `uuid.UUID` | `string` |

A column with values of another type, such as JSON or an array, or of more than one type, is refused: cast it
in a query file, for example to text. Three things can surprise:

- **A column without any value** has no type. When it can be empty at times, declare its type with `schema`.
- **SQLite** has no type for a date, a timestamp or a decimal: its driver returns the text or number that is
  stored.
- **Another driver** for the same database can return other types, and then the fingerprint differs.

### The configuration file

`icecrown.toml` declares each snapshot once, for the [`icecrown` command](#the-command). The Python functions
`freeze`, `verify` and `accept` do not read the file. It is UTF-8, with or without a byte-order mark.

```toml
[snapshots.orders]
source = "exports/orders.csv"
schema = { order_id = "int64", amount = "decimal128(12, 2)", day = "date32[day]" }
key = ["order_id"]
tolerances = { amount = { absolute = 0.01 } }

[snapshots.ledger]
source = "exports/ledger.parquet"
rounding = { balance = 6 }
row_order = true          # default false
column_order = true       # default false
nan_is_null = false       # default true
column_fingerprints = false  # default true
frozen_copy = true        # default false

[snapshots.monthly]
source = "queries/monthly.sql"
url_env = "WAREHOUSE_URL"  # default ICECROWN_DB_URL
```

The name of a snapshot follows `snapshots.`, and stands in quotes when it holds a dot:
`[snapshots."orders.v2"]`. `source` is a [reference](#references) and the only key that is required; a
relative path in it starts at the folder of the file. `key` and `tolerances` are for
[`icecrown diff NAME`](#diff-from-the-command-line) and `icecrown verify`. The other keys are
[the options of `freeze`](#options), with the same defaults:

- `schema` gives each type by the name that pyarrow prints for it, one of the
  [type names](reference/store-format.md#type-names) of a baseline: a `pyarrow.float64()` is `"double"`.
- `url_env` is only for a [database](#databases), and names the environment variable. The URL itself never
  belongs in the file.
- `key` lists the columns that [identify a row](#compare-rows), also when there is only one. Without
  `tolerances`, `icecrown verify` has no use for it.
- `tolerances` gives for a column its `absolute` [tolerance](#tolerances), its `relative` one, or both. It
  needs a `key`, and for [`icecrown verify`](#tolerances-in-verify) also `frozen_copy = true`, without which
  `icecrown freeze` and `icecrown accept` print a warning.
- `index` is not a key, because a reference is never a DataFrame.

The file is the whole declaration: an option that it leaves out has its default, whatever the baseline
recorded. When the two disagree, `icecrown verify` and `icecrown diff NAME` are an error until you
correct the file or run `icecrown accept`. Four keys are not compared, because a baseline does not record
them: `url_env`, `key` and `tolerances`, whose changes take effect at once, and `frozen_copy`, whose change
takes effect at the next `icecrown accept`. An unknown key, a value of another type or an invalid name is a
`ConfigError` that says where it is, such as `snapshots.ledger.rounding.balance`. The baselines are in
`.icecrown/`, beside the file.

### The command

`icecrown` does the same from a shell or a CI job, for the snapshots that
[`icecrown.toml`](#the-configuration-file) declares. Without the `NAME` in brackets, a command takes
[all of them](#all-snapshots-at-once):

| Command | Does |
|---|---|
| `icecrown freeze [NAME]` | Records the baseline of a snapshot that has none |
| `icecrown verify [NAME]` | Compares the data with the baseline, [within the tolerances](#tolerances-in-verify) that the file declares |
| `icecrown accept [NAME]` | Replaces the baseline with one of the current data, and with the options that the file declares now, and says [what moved](#accept-a-change) |
| `icecrown diff NAME` | [Compares the rows](#diff-from-the-command-line) of the frozen copy with those of the source |
| `icecrown diff BEFORE AFTER` | Compares the rows of two [references](#references) |
| `icecrown diff --schema NAME` | [Compares the schema](#compare-two-schemas) of the baseline with that of the source |
| `icecrown diff --schema BEFORE AFTER` | Compares the schemas of two [references](#references) |
| `icecrown status` | Lists the declared snapshots and whether each has a baseline, and the frozen copy that it needs, without reading any data |
| `icecrown --version` | Prints the version |

```console
$ icecrown status
orders: no baseline
$ icecrown freeze orders
orders: frozen. 1200 rows, 3 columns.
  baseline: .icecrown/snapshots/orders.json
$ icecrown verify orders
orders: drift. 1200 rows, as in the baseline.
  changed: amount
$ icecrown accept orders
orders: accepted. 1200 rows, 3 columns. The earlier baseline had 1200 rows.
  changed: amount
  baseline: .icecrown/snapshots/orders.json
  Commit the baseline file, and say in the message why the data changed.
```

`icecrown status` adds `no frozen copy` to a snapshot that has a baseline, declares `frozen_copy = true` or
`tolerances`, and has no copy in the store folder, as in a fresh clone:

```console
$ icecrown status
orders: has a baseline, no frozen copy
```

All of them but `--version` take these flags, after the name of the command:

- `--config PATH` names the configuration file. The default is `icecrown.toml` in the working directory.
  `diff` refuses it with two references.
- `--quiet`, or `-q`, prints nothing but errors, so drift shows in the exit code alone.
- `--strict`, of `diff` only, makes a warning exit with 1 too.
- `--format`, `--output` and `--show-values`, of `verify` and `diff` only, say how and where the
  [report](#reports) is written.

There is no flag for a URL or a query, because both would end up in the history of the shell and in CI logs.
An error of the command shows `(a URL, not shown)` in place of anything that looks like a URL, also when it
is the name of a column.
Reports go to standard output and errors to standard error. An interactive terminal also shows a banner of
one line, unless `NO_COLOR` is set or the report there is Markdown or JSON. `python -m icecrown` is the same
command.

### All snapshots at once

`icecrown verify`, `icecrown freeze` and `icecrown accept` without a name take every snapshot that the file
declares, in the order of the file:

```console
$ icecrown verify
icecrown: error: customers: No baseline for snapshot "customers": there is no file .icecrown/snapshots/customers.json. Freeze it first. Run: icecrown freeze customers
orders: match. 1200 rows.
ledger: drift. 1200 rows, as in the baseline.
  changed: amount
customers: error, exit code 3.
3 snapshots: 1 match, 1 drift (ledger), 1 error (customers).
```

- **Every snapshot runs**, also after one that drifted or ended in an error. The [exit code](#exit-codes) is
  the highest one that any of them gave.
- **An error** goes to standard error with the name of its snapshot, before the report and also with `--quiet`.
  In the [report](#reports) it is a result like the others.
- **The last line counts the outcomes** when there is more than one snapshot, and names at most ten of those
  that drifted and ten of those that ended in an error.
- **`icecrown freeze` leaves a snapshot that has a baseline as it is**, says so, and does not read its source. So
  after you declare new snapshots, it records only those. With a name, such a snapshot is an error.
- **`icecrown accept` replaces every baseline.** Look at the report of `icecrown verify` first, or name the
  snapshot whose change you intend.
- **A file that is not valid, or declares no snapshots**, is an error before anything runs: a check of nothing
  must not pass. So is an empty name, such as `"$NAME"` in a shell where that variable is not set.
- **Ctrl+C** ends the run without a report. What was frozen or accepted until then stays.

### Diff from the command line

`icecrown diff NAME` [compares the rows](#compare-rows) of a snapshot with those of its frozen copy, by the
`key` and the `tolerances` that [`icecrown.toml`](#the-configuration-file) declares, and with the options of
the baseline:

```console
$ icecrown diff orders
diff: different. 1 row added, 1 row removed, 2 rows changed. 120 rows before, 120 rows after.
  changed amount: 2 rows, largest move 12.5
  within tolerance: 1 row
```

The copy is there when the file declared `frozen_copy = true` at the last `icecrown freeze` or
`icecrown accept`. Without it the command exits with 2, and there is nothing to compare the rows with:
`icecrown verify NAME` tells only whether the data matches, and which columns changed unless
`column_fingerprints` is off. As [`.gitignore`](#what-to-commit) keeps the copy out of version control, a
clone or a CI job does not have it either.

`icecrown diff BEFORE AFTER` needs neither a snapshot nor `icecrown.toml`, which it does not read: relative
paths start at the working directory, and a database takes its URL from `ICECROWN_DB_URL`. Flags take the
place of the file, and are a usage error with `NAME`:

```console
$ icecrown diff exports/main.parquet exports/branch.parquet --key order_id --absolute-tolerance amount=0.01
diff: different. 1 row added, 1 row removed, 2 rows changed. 120 rows before, 120 rows after.
  changed amount: 2 rows, largest move 12.5
  within tolerance: 1 row
```

| Flag | Says |
|---|---|
| `--key COLUMN` | A column that identifies a row; repeat it for a key of several columns |
| `--absolute-tolerance COLUMN=NUMBER` | How far a value of the column may move; see [Tolerances](#tolerances) |
| `--relative-tolerance COLUMN=NUMBER` | The same, as a part of the value before. With both flags for one column, a value passes when it is within either |
| `--rounding COLUMN=PLACES` | The decimal places to [round](#options) a float column to, on both sides |
| `--nan-is-value` | Tells a NaN from a null, as `nan_is_null=False` does |

The flags with a `COLUMN=` can be repeated, once for each column; the last `=` ends the name. There is no
flag for a schema, so the columns of a [CSV file](#csv-files) are all text here, and cannot be rounded or
have a tolerance.

With `--schema`, both forms [compare the schemas](#compare-two-schemas) alone. That needs no frozen copy, and
takes none of the flags in the table:

```console
$ icecrown diff --schema exports/main.parquet exports/wider.parquet
schema: compatible. 1 warning.
  added (warning): channel
```

Keep the two references next to each other, and put every flag before or after both: a flag between them can
be a usage error.

### Reports

`icecrown verify` and every form of `icecrown diff` take three more flags:

| Flag | Does |
|---|---|
| `--format {console,markdown,json}` | Chooses the form of the report: the text of the examples above, which is the default, Markdown for a pull request, or [JSON](reference/json-report.md) for a program |
| `--output PATH` | Writes the report in that form to a file, and the console report to standard output |
| `--show-values` | Shows keys and cell values in the report, in every form |

```console
$ icecrown verify orders --format markdown
### `orders` verify: drift

1 row added, 1 row removed, 2 rows changed. 120 rows before, 120 rows after.

| Column | Rows changed | Largest move |
|---|---:|---:|
| `amount` | 2 | 4.5 |
| `status` | 1 |  |

- within tolerance: 1 row
```

Every name and value that comes from the data is a code span, so none of it can become a link, a mention or
HTML. A Markdown report has at most 60,000 characters, to fit into a comment on GitHub; a longer one loses
its end, and its last line says so.

**More than one snapshot.** `icecrown verify` without a name writes one report of
[all snapshots](#all-snapshots-at-once). In Markdown it starts with a summary. A cut at the end leaves its
heading with the counts in place, and its table too unless there are hundreds of snapshots. The part of each
snapshot follows, and that of an error has the exit code and the message. A message of more than 300
characters loses its middle there; standard error and the JSON report have all of it.

An example of the summary:

```markdown
### 3 snapshots: 1 match, 1 drift, 1 error

| Snapshot | Outcome |
|---|---|
| `orders` | match |
| `ledger` | drift |
| `customers` | error |
```

**The file.** With `--output`, one run fills both the log and the file:

- The file is replaced, not appended to. Its folder must exist, and a relative path starts at the working
  directory, also with `--config`.
- A run that ends in an error writes no report and leaves an older file as it is, unless the writing itself
  fails, for example on a full disk. So look at the [exit code](#exit-codes) before you use the file.
- Without a name, the error of one snapshot is a result, and the report of
  [all snapshots](#all-snapshots-at-once) is written. Only an error of the whole run, such as a configuration
  file that is not valid, leaves the file as it is.
- `--quiet` silences standard output. The file is still written.

**Values.** Without `--show-values`, no form holds a key or a cell value, but each has the size of the
largest move, which can [give a value away](#compare-rows). The console and the Markdown report round
that size to six digits, and JSON gives it as a 64-bit float, not rounded. With `--show-values`, the
console and the Markdown report show the three largest moves of each column that they name, and at most
ten keys each of the added and of the removed rows. JSON [holds more](reference/json-report.md#bounds).

```console
$ icecrown verify orders --show-values
orders: drift. 1 row added, 1 row removed, 2 rows changed. 120 rows before, 120 rows after.
  changed amount: 2 rows, largest move 4.5
    order_id=17: 9.25 -> 13.75
    order_id=42: 15.5 -> 16.0
  changed status: 1 row
    order_id=42: "paid" -> "refunded"
  within tolerance: 1 row
  rows added: order_id=1001
  rows removed: order_id=120
```

- **Without a comparison of rows by a key** there is no value to show. `diff` needs a key for that, and
  `verify` [tolerances](#tolerances-in-verify). With `--schema` the flag is a usage error.
- **Everybody who can read the log or the comment** can read the values in it. With `--output` they are in
  the console report too: add `--quiet` to keep them out of the log.

### Exit codes

| Code | Meaning |
|---|---|
| 0 | The data matches, or the command did what it was asked to |
| 1 | Drift, also when `verify` could not apply the declared tolerances; in `diff`, a row that differs beyond the tolerances or a breaking change, or with `--strict` also a warning |
| 2 | A mistake in the arguments, in `icecrown.toml` or in an option, an environment variable that is not set, a missing extra or database driver, a baseline that cannot be used, in `diff` a frozen copy that is missing or cannot be used, or a file that the system refuses to read or write, such as one in the store folder or the [report](#reports) |
| 3 | The snapshot has no baseline |
| 4 | The source cannot be read, or holds data that cannot be fingerprinted |
| 5 | An unexpected internal error. Its text is not shown, because it can hold a value; please report it |
| 130 | Interrupted with Ctrl+C |

A run of [all snapshots](#all-snapshots-at-once) exits with the highest code that any of them gave. So 0 means
that all of them match, and 1 that all were compared and at least one drifted. A higher code can hide a drift,
which the report still shows. If the file of `--output` cannot be written, the exit code is 2, whatever the
snapshots gave.

A failure while Python starts or imports the package, such as a broken installation of pyarrow, happens
before the command can catch it, and Python then exits with 1 too. A CI job that must tell drift from a
broken installation runs `icecrown --version` first:

```bash
icecrown --version || exit 5
icecrown verify orders
```

### In pytest

With Icecrown installed, pytest 7.0 or later has the fixture `frostmourne`, which verifies a table inside a test:

```python
def test_daily_orders(frostmourne):
    frostmourne.verify(build_orders(), rounding={"amount": 2})
```

Drift fails the test with [the report](#the-result). `verify` takes the arguments of `icecrown.verify` except
`directory`, and returns the result when the table matches. The store is `.icecrown/` in the root directory
of pytest. To annotate the argument of a test, import the class:
`from icecrown.pytest_plugin import Frostmourne`.

**Record a baseline.** A snapshot without a baseline fails its test, and a run without the flag never writes
one. This records the baseline of each snapshot that the run verifies, in place of any earlier one:

```bash
pytest tests/test_orders.py --icecrown-accept
```

Name the tests whose change you intend, look at the difference in version control, and
[commit the files](#what-to-commit). A CI job must run without this flag, because with it a test accepts
whatever its table holds. In such a run:

- An option that the test leaves out keeps its recorded value, as for [`accept`](#accept-a-change), or has the
  default of `freeze` for a new baseline. `column_fingerprints` and `frozen_copy` have an effect only here.
- `key` and `tolerances` are not applied, but what a later `verify` would refuse, such as a key without
  tolerances or a tolerance for an unknown column, fails the test and writes nothing. Tolerances
  [need a frozen copy](#tolerances-in-verify), and the end of the output warns when a snapshot has them
  without `frozen_copy=True`.
- A name that the run has already recorded is verified instead, so a second test with the same name and
  another table fails.
- The end of the output counts the new, changed and unchanged baselines, and names the new and changed ones:

```text
recorded baselines in /home/me/shop/.icecrown/snapshots: 1 new, 1 changed, 12 unchanged. Commit the files:
  invoices
  orders
```

**The default name.** Without a name, the snapshot is called after the test: `test_daily` in
`tests/test_orders.py` is `tests.test_orders.test_daily`. When that leaves something out, such as a capital, a
test class, a parameter or the end of a long name, a short hash of the test id follows. A renamed or moved test
therefore has another name, and no baseline under it. A test that verifies two tables names at least one of
them; a second table without a name is an `OptionError`:

```python
def test_report(frostmourne):
    frostmourne.verify(build_orders(), "orders")
    frostmourne.verify(build_invoices(), "invoices")
```

**Unused baselines.** `pytest --icecrown-unused` lists at the end the baselines that no test of the run used,
without those that [`icecrown.toml`](#the-configuration-file) in the root directory declares. It reads no
other configuration file, so it lists the baselines of a second one too. Use it with the whole suite: a test
that was skipped, left out or not reached, or that crashed its worker, did not use its baseline. The flag
deletes nothing and does not change the exit code. With `--collect-only` there is no list.

**Parallel runs.** Both flags work with pytest-xdist, and the output has one report for all workers. Each test
reports on its own, so a crash, `pytest.exit` or Ctrl+C in a terminal loses at most the tests that were
running. A signal sent to the main process alone can lose more. A baseline that a lost test had recorded is on
disk, but not in the report: look at the difference in version control.

Workers do not know what another one has recorded, so with `--icecrown-accept`, tests that share a name belong
in one worker: give them the same `xdist_group` mark and run with `--dist loadgroup`. When several workers did
record one name, the last baseline written is kept, and the output warns of it. With a frozen copy, the
baseline and the copy can then come from different workers, and not belong together. Fix the tests and record
the name again. A worker that replaces a crashed one counts as another worker.

**Values in the output.** The report of a drift and the errors of Icecrown hold no value of the table,
apart from the [largest move](#tolerances-in-verify), and pytest shows the line of the test, not the code
inside `verify`. An unexpected error does show the code inside, and its arguments and text can hold
values: a bug in Icecrown, or a timeout that stops the test there. And pytest prints the arguments of a
failing test, as for any test, and so the start of a table that is one, such as a fixture. To keep
arguments out of the log, run pytest with `--tb=short`, and without `--showlocals`. The text of an
unexpected error still shows.

**Turn it off.** pytest loads the plugin, and with it pyarrow, in every run of the environment. The flag
`-p no:icecrown` turns it off.

### In GitHub Actions

This workflow verifies [every declared snapshot](#all-snapshots-at-once) on each pull request and writes the
[report](#reports) to the summary of the job:

```yaml
name: Snapshots

on: pull_request

permissions:
  contents: read

jobs:
  verify:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
        with:
          persist-credentials: false
      - uses: actions/setup-python@v7
        with:
          python-version: "3.13"
      - run: pip install icecrown
      - run: python build_exports.py  # the step that builds your data
      - name: Verify the snapshots
        run: |
          icecrown --version || exit 5
          icecrown verify --format markdown --output "$GITHUB_STEP_SUMMARY"
```

- **Every snapshot is verified**, also after one that failed, and the step fails unless all of them match.
  The summary starts with a table of the outcomes. An error, such as a missing baseline, is in the summary
  too, and in the log of the step.
- **`--output` replaces the file**, and shows the console report in the log. Each step has a summary file of
  its own, so this removes nothing that another step wrote. A second `icecrown verify` in the same step would
  replace the first report: give it a step of its own.
- **The token can only read.** Nothing in the job writes to the repository, so a baseline changes only in a
  commit that somebody makes after `icecrown accept`.
- **Pull requests from forks** work for snapshots of files and of data that the run builds. GitHub passes no
  secrets to them, so a snapshot of a [database](#databases) cannot run there. Do not switch to
  `pull_request_target` to reach the secret: the job checks out and runs the code of the fork, which could
  then read it.
- **Tolerances** need the [frozen copy](#tolerances-in-verify) in the checkout. The summary then gives the
  largest move, which can [give a value away](#compare-rows) when one side is 0.
- **Pin the actions** to a commit if your repository asks for it. The tags above can move.

A database needs the `sql` extra and a [driver](#databases), so for PostgreSQL the install step above becomes
`pip install "icecrown[sql]" "psycopg[binary]"`. The step above verifies all that
`icecrown.toml` declares, and has no URL. So declare the snapshots of the database in a second file beside
it, such as `warehouse.toml`. Both files share the store folder, so no name may be in both. Verify the second
file in a step of its own, with the URL from a secret, and only on branches of your own repository.
`!cancelled()` runs it also when the step before it found drift:

```yaml
      - name: Verify the snapshots of the database
        if: ${{ !cancelled() && github.event.pull_request.head.repo.full_name == github.repository }}
        env:
          ICECROWN_DB_URL: ${{ secrets.ICECROWN_DB_URL }}
        run: icecrown verify --config warehouse.toml
```

Pull requests of Dependabot do not get these secrets either, and the step fails there. Store the URL as a
Dependabot secret too, or skip the step for them.

### DataFrames

A DataFrame and an Arrow table with the same data and types have the same fingerprints. pandas has no
type of its own for some data, which then arrives as another type:

- Integers with a missing value are floats in pandas.
- An `object` column that is empty or has only missing values has no type at all.

For these, declare the type with `schema`, or give the column a nullable pandas type such as `Int64`
or `string`.

A DataFrame is refused when Arrow would change a value:

- **Column names** must be strings.
- **The index** is dropped when it is the default one: the integers 0, 1, 2 and so on, without a
  name. For any other, also one of floats or an empty one of objects, say whether it is data:
  `index=True` makes each level a column, for which every level needs a name, and `index=False` drops
  it.
- **Missing values** in an `object` column are `None`, `NaT`, `pandas.NA` and the `NaN` of Python and
  of `decimal.Decimal`. The `NaN` of a NumPy `float16` or `float32` stays a NaN, as every NaN in a
  column of floats does, and `nan_is_null` decides whether it is missing.
- **An `object` column** must hold one Python type. Datetimes must all have a time zone or all have
  none, and a `time` must have none. A UTC offset with a fraction of a second is refused, and so may
  be one with seconds: convert those datetimes to UTC. `pandas.Timestamp` and `pandas.Timedelta`
  objects with nanoseconds must first be converted with `pandas.to_datetime` or
  `pandas.to_timedelta`.
