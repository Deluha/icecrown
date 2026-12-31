# Project Icecrown

**Snapshot testing for tabular data.** Freeze the output of a data pipeline, verify it on every run
or pull request, and see which columns and rows changed. Naming the values that moved is planned.

```{note}
Project Icecrown is in development, and nothing is released yet. `freeze`, `verify`,
`accept` and the schema diff are usable from Python and as the `icecrown` command, and the row diff
from Python: see the [user guide](user-guide.md). The plan is in the repository's `ROADMAP.md`.
```

The baseline is a small, hash-only text file committed next to the code, and the same logical data,
with the same column names and logical types, gives the same fingerprint whether it arrives as an
Arrow table, a pandas DataFrame, a Parquet file, a CSV file with declared types or a database.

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
