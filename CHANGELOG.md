# Changelog

All notable changes to Project Icecrown are recorded here, newest first. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project follows
[Semantic Versioning](https://semver.org/); what is covered is in the
[compatibility promise](docs/compatibility.md).

## [Unreleased]

## [0.1.0] - 2027-01-01

The first release.

### Added

- Phase 0, Light's Hammer: packaging (`src/` layout, `py.typed`, `pyarrow>=18.0.0` as the only
  runtime dependency, `pandas` and `sql` extras), the quality gates (ruff, mypy strict, pytest with
  offline tests, Hypothesis, 90 % branch coverage, pre-commit, gitleaks), the development guidance and
  its checkers, the one verify command, CI on Python 3.11–3.15 across Linux, macOS and Windows, supply
  chain hardening, the release pipeline with trusted publishing and attestations, and the
  documentation site with the compatibility promise.
- Phase 1, Frostmourne: the [fingerprint specification](docs/reference/fingerprint-spec.md), version 1,
  with test vectors, and the [store format](docs/reference/store-format.md), version 1; the public
  Python API: `freeze`, `verify` and its `VerifyResult`, `Soul` with its `Column` and `CaptureOptions`,
  and the exceptions under `IcecrownError`; the pandas adapter, behind the `pandas` extra; and the
  optional frozen copy of the values. The [user guide](docs/user-guide.md) covers them.
- Phase 2, Gunship Battle: `accept`, which replaces a baseline and keeps each recorded option that
  is not given; `freeze` and `verify` take a reference to a Parquet or CSV file, such
  as `"exports/orders.parquet"`, where they take a table, parse the columns of a CSV file only to the
  types that `schema` declares, and refuse a file whose values cannot be read exactly, such as a CSV file
  that ends inside a quoted value or a Parquet file with an INT96 timestamp beyond the range of
  nanoseconds; the SQL source, behind
  the `sql` extra, which reads a table (`"sql:sales.orders"`) or the result of a query file
  (`"queries/monthly.sql"`) in a transaction that is rolled back, with the URL of the database only in an
  environment variable, `ICECROWN_DB_URL` or the one that the argument `url_env` names; the format of
  [`icecrown.toml`](docs/user-guide.md#the-configuration-file), which declares the snapshots for the
  command; the [`icecrown` command](docs/user-guide.md#the-command), with `freeze`, `verify`, `accept` and
  `status`, and an [exit code](docs/user-guide.md#exit-codes) for each kind of outcome; and the exceptions
  `ConfigError` and `SourceError`. The text of a `VerifyResult` names at most ten columns of each kind,
  gives at most ten notes, and shortens a name or a note of more than 300 characters.
- Phase 3, Lord Marrowgar: `VerifyResult.findings`, each a [`Finding`](docs/user-guide.md#findings) with its
  `FindingKind`, its `Severity`, the column, and what was there before and after. The tuples of column names
  and the notes of a `VerifyResult` are derived from them. `diff_schema` and its `SchemaDiff`
  [compare the schemas](docs/user-guide.md#compare-two-schemas) of two tables, references or souls: a
  removed, retyped or unfit column breaks, an added column or another column order is a warning, and another
  storage type, time zone or decimal scale, or nulls on one side only, is a note. The command does the same
  with `icecrown diff --schema`, for a snapshot and its source or for two references; a breaking change
  exits with 1, and with `--strict` a warning does too.
- Phase 4, Blood Prince Council: `diff` and its `TableDiff`
  [compare the rows](docs/user-guide.md#compare-rows) of two tables or references, or of the frozen copy of
  a soul and a table. With a key they tell which rows were added, removed and changed; without one they
  count the rows that appeared and disappeared. For each changed column, a `ColumnChange` has the number of
  rows and the largest changes, each a `Move`. A [`Tolerance`](docs/user-guide.md#tolerances), absolute or
  relative, says how far the values of an integer, float, decimal or timestamp column may move. The command
  does the same with [`icecrown diff`](docs/user-guide.md#diff-from-the-command-line), which no longer needs
  `--schema`: for a snapshot by the new keys `key` and `tolerances` of `icecrown.toml`, and for two references
  by flags such as `--key`. Rows that differ exit with 1. `thaw`
  [returns the table of a frozen copy](docs/user-guide.md#read-a-frozen-copy), and the user guide shows how
  to [keep one state per period](docs/user-guide.md#keeping-one-state-per-period).
- Phase 5, Deathbringer Saurfang: `verify` takes a `key` and `tolerances`, and `icecrown verify` applies those
  that `icecrown.toml` declares. When the content differs, the rows of the frozen copy decide, and a table
  whose values moved only [within the tolerances](docs/user-guide.md#tolerances-in-verify) matches.
  `VerifyResult.diff` holds the `TableDiff`. Without a copy or a key that can be used it is drift, and a
  breaking finding of the new kind `tolerances_unapplied` says why. `icecrown freeze` and `icecrown accept`
  name the frozen copy that they wrote, and warn when the file declares tolerances without
  `frozen_copy = true`. `icecrown accept` says
  [what moved](docs/user-guide.md#accept-a-change) from the earlier baseline to the new one, and
  `icecrown status` says when a snapshot lacks the frozen copy that it needs. The user guide shows how to
  [verify in GitHub Actions](docs/user-guide.md#in-github-actions).
- Phase 5, the [pytest plugin](docs/user-guide.md#in-pytest): the fixture `frostmourne`, whose `verify` fails
  a test on drift and on a missing baseline, and names a snapshot after its test unless it is given a name.
  `--icecrown-accept` records the baselines of the run and says which are new or changed, and
  `--icecrown-unused` lists those that no test used.
  Both work with pytest-xdist. `icecrown.pytest_plugin.Frostmourne` is the class of the fixture.
- Phase 6, Lady Deathwhisper: [reports](docs/user-guide.md#reports) of `icecrown verify` and `icecrown diff`
  in other forms. `--format markdown` writes one for a pull request, in which every text from the data is a
  code span, and `--format json` one for a program, in a [published form](docs/reference/json-report.md),
  version 1. `--output` writes the report to a file and keeps the console report on standard output.
  `--show-values` adds the keys and the cell values of the largest moves, which no report shows otherwise.
- Phase 7, The Lich King: `icecrown verify`, `icecrown freeze` and `icecrown accept` without a name run
  [every declared snapshot](docs/user-guide.md#all-snapshots-at-once), with one report and the highest
  exit code of all. An error of one stops none of the others, and is a result of the report: the JSON form
  has the outcome `error` and the field `error` for it. `icecrown freeze` leaves a snapshot that has a
  baseline as it is. A file that declares no snapshots is an error.
- An example project, [`examples/shop/`](examples/shop/README.md): a small pipeline with its committed
  baselines, which a test builds and verifies.
- On the documentation site, a [quick start](docs/quick-start.md) and a
  [comparison with related tools](docs/comparison.md).

[Unreleased]: https://github.com/Deluha/icecrown/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/Deluha/icecrown/releases/tag/v0.1.0
