# Project Icecrown

**Snapshot testing for tabular data.** Freeze the output of a data pipeline, verify it on every run
or pull request, and see which columns, rows and values changed.

New here? Start with the [quick start](quick-start.md). `freeze`, `verify`, `accept`, `diff` and `thaw` work
from Python, and all but `thaw` as the `icecrown` command; the [user guide](user-guide.md) describes them.

The baseline is a small, hash-only text file committed next to the code, and the same logical data,
with the same column names and logical types, gives the same fingerprint whether it arrives as an
Arrow table, a pandas DataFrame, a Parquet file, a CSV file with declared types or a database.

```{toctree}
:maxdepth: 2

quick-start
user-guide
comparison
compatibility
reference/fingerprint-spec
reference/store-format
reference/json-report
reference/api/icecrown/index
```

Project Icecrown is an independent open source project, named after the legendary raid as an
homage. It is not affiliated with or endorsed by Blizzard Entertainment, and it has nothing to do
with World of Warcraft.
