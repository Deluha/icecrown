# Related tools

Several good tools check data. They answer different questions, and some work well together. This page was
written in January 2027; follow the links for what each tool does today.

| Your question | Look at |
|---|---|
| Did this table change since the last time I approved it? | Icecrown |
| Did this Python object, text or picture change? | [syrupy](#snapshot-tests-in-pytest) |
| Is this small table in a test still the expected one? | [pytest-regressions](#snapshot-tests-in-pytest), Icecrown |
| How do these two tables differ? | [datacompy](#comparing-two-tables), [reladiff](#comparing-two-tables), Icecrown |
| Does this table follow my rules? | [pandera, Great Expectations](#validating-against-rules) |

## What is particular to Icecrown

- **The baseline holds fingerprints, not data.** It is a small text file that you can commit whatever the
  size of the table, and it [contains no cell values](user-guide.md#what-the-store-reveals). You keep the
  values only when you ask for a frozen copy.
- **The fingerprint is a [published specification](reference/fingerprint-spec.md)** with test vectors. The
  same logical data gives the same fingerprint from an Arrow table, a DataFrame, a Parquet file, a CSV file
  with declared types or a database, and the order of the rows does not matter unless you say so.
- **It runs as a command as well as in a test**, so a pipeline that is not written in Python can use it.

## What it does not do

- It has no rules such as "no nulls" or "between 0 and 100". It tells you that the data changed, not that it
  is wrong.
- Without a frozen copy it names the columns that changed, but not the rows.
- It reads the whole table on your machine. It does not push the work to a database.
- Data that is meant to change every day drifts every day. Snapshot the part that should stay, or
  [one state per period](user-guide.md#keeping-one-state-per-period).

## Snapshot tests in pytest

[syrupy](https://github.com/syrupy-project/syrupy) is a general snapshot plugin for pytest. It writes the
serialised value into a snapshot file, where a review shows the old and the new one. That is the better choice
for API responses, text and small objects, and it has opt-in serialisers for pandas and NumPy. Icecrown suits
a table that is too large, or too private, to commit.

[pytest-regressions](https://github.com/ESSS/pytest-regressions) has a fixture for DataFrames that keeps the
expected data in a CSV file and compares with a tolerance per column. For a small table in a unit test, the
readable file is an advantage. Icecrown keeps the types, which a CSV file loses, and also works outside
pytest.

## Comparing two tables

[datacompy](https://github.com/capitalone/datacompy) compares two DataFrames by join columns, with absolute
and relative tolerances, and prints a detailed report. It supports pandas, Polars, Spark and Snowflake. Use it
when you hold both tables and want to study them. Icecrown's [`diff`](user-guide.md#compare-rows) does a
similar comparison, but its main job is to remember the approved state between two runs.

[reladiff](https://github.com/erezsh/reladiff) compares two tables within one database or across two, and
computes hashes of segments inside the databases, so little data travels. It is the better choice to check
the replication of a large table. It continues data-diff, whose
[own repository](https://github.com/datafold/data-diff) is archived.

## Validating against rules

[pandera](https://github.com/unionai-oss/pandera) checks DataFrames against a schema that you write in Python:
types, ranges, your own checks. [Great
Expectations](https://github.com/great-expectations/great_expectations) checks data against a set of declared
expectations and documents the results. Both tell you whether *new* data is acceptable, which a snapshot
cannot.

They complement Icecrown: rules catch data that is wrong in a way you foresaw, and a snapshot catches a change
that nobody foresaw.
