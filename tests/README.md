# Tests

Every test lives here (hard rule R4). The rules for writing them are in
[qa-and-ci.md](../.claude/skills/project-icecrown-development/references/qa-and-ci.md#tests).

## Layout

| Path | Covers |
|---|---|
| `tests/test_<module>.py` | The package, one file per module it covers |
| `tests/tools/` | The checkers, the verify command, the release-notes tool and the Claude Code hooks |
| `tests/reference.py` | A second implementation of the fingerprint specification, which the tests compare the package with |
| `tests/strategies.py` | The Hypothesis strategies that more than one test module uses |
| `tests/test_golden.py`, `tests/golden/snapshots/` | Committed baselines that every platform, Python and pyarrow has to reproduce, byte for byte |
| `tests/postgres/` | The opt-in [PostgreSQL tests](#postgresql) of the SQL source |
| `tests/benchmarks/` | The opt-in [benchmark](#benchmark), which `pytest` does not collect |
| `tests/conftest.py` | Shared configuration: the Hypothesis profiles, and the fixtures of the hook tests |

## Running

```bash
uv run pytest                          # the suite
uv run python tools/verify.py          # the suite with coverage, plus the checkers, lint and types
HYPOTHESIS_PROFILE=ci uv run pytest    # the CI profile: derandomised, more examples
```

## Rules of thumb

- Tests import the installed package, never the checkout (`src/` layout); `ci-build` runs the suite
  against the built wheel.
- No network: sockets are disabled by `pytest-socket` for every test but the opt-in
  [PostgreSQL ones](#postgresql). SQL tests use SQLite.
- Warnings are errors. A test that needs a temporary file uses `tmp_path`.
- Benchmarks are opt-in and never run by default.

## PostgreSQL

SQLite has no decimal, date or timestamp type, so `tests/postgres/` tests the SQL source against a real
server. These tests are the one exception to the offline rule (R5). They are skipped unless the variable
below is set, and they create and drop the schema `Icecrown test` in that database, whose encoding must be
UTF-8:

```bash
export ICECROWN_TEST_POSTGRES_URL=postgresql+psycopg://postgres@localhost/test
uv run --group postgres pytest tests/postgres
```

In CI they run in `ci-postgres.yml`, started by hand or by the label `postgres` on a pull request, and never
as part of the `CI gate`.

## Benchmark

```bash
uv run python tests/benchmarks/bench_throughput.py    # about half a minute
```

It times `freeze` on one million rows by ten columns of mixed logical types, on one core: three runs
with column fingerprints and three without. It asserts nothing about time: compare its output with the
baseline below, on the same machine if you can. The target is the one confirmed in
[ROADMAP.md](../ROADMAP.md).

Recorded on 2026-12-23 on a shared cloud machine (Linux x86_64, 4 processors, one of them used). Such a
machine is noisy: other rounds on that day took up to 11.05 s with column fingerprints and 2.56 s without,
so the slowest was over the target of 10 s.
Seconds, best and worst of three runs:

| Column fingerprints | Target | Python 3.13.18, pyarrow 26.0.1 | Python 3.11.18, pyarrow 18.0.0 |
|---|---|---|---|
| with | 10 | 7.05 to 8.37 | 7.35 to 7.43 |
| without | 3 | 1.75 to 1.86 | 1.83 to 1.91 |
