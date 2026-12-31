# Project Icecrown

**Snapshot testing for tabular data.** Freeze the output of a data pipeline, verify it on every run
or pull request, and see which columns changed. Naming the rows and values that moved is planned.

```{note}
Project Icecrown is in development, and nothing is released yet. `freeze` and `verify` are usable from
Python: see the [user guide](user-guide.md). The plan is in the repository's `ROADMAP.md`.
```

The baseline is a small, hash-only text file committed next to the code, and the same logical data,
with the same column names and logical types, gives the same fingerprint whether it arrives as an
Arrow table, a pandas DataFrame, a Parquet file or a CSV file with declared types. A SQL source is
planned.

```{toctree}
:maxdepth: 2

user-guide
compatibility
reference/fingerprint-spec
reference/store-format
reference/api/icecrown/index
```

Project Icecrown is an independent open source project, named after the legendary raid as an
homage. It is not affiliated with or endorsed by Blizzard Entertainment, and it has nothing to do
with World of Warcraft.
