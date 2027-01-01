# Project Icecrown — Roadmap

The planned scope of the next release. `CHANGELOG.md` records what shipped; this file records what is
planned. A release's section leaves this file when the release is tagged. Owner decisions are dated.

Two marks show how firm a value is:

- *proposed* — a default the owner accepted on 2026-11-25. A phase may bring it back to the owner with a
  reason; it never changes one on its own.
- *revised* — changed or added by the independent review of 2026-11-25 (library engineering and technical
  design), and accepted by the owner the same day. It binds like a *proposed* default.

The suggestions of the review of 2026-12-23 were all accepted by the owner that day. They are folded into
the text and dated.

## What Project Icecrown is

An open-source (MIT) Python toolkit for **snapshot testing of tabular data**: freeze the output of a data
pipeline, and prove later that a code change did not move it — or show exactly which rows, columns and
values moved.

The problem it solves: unit tests cover code, not data. A refactor that "changes nothing" can still shift a
rating, drop forty rows or turn a column from integer to float, and nobody notices until a report looks
wrong. Icecrown gives a pipeline the same safety net a UI gets from snapshot tests:

1. **Freeze** a dataset: capture a deterministic fingerprint (and optionally a frozen copy) as the baseline.
2. **Verify** on every run or pull request: recompute the fingerprint and compare.
3. **Explain** a mismatch: schema diff, keyed row diff, value diff within declared tolerances.
4. **Accept** an intended change explicitly, so the new state becomes the baseline; the commit that
   changes the baseline file is the record.

Audience: data engineers and analysts with Arrow, pandas or SQL pipelines who want parity checks in CI
without a data platform. Form: a Python library, an `icecrown` command and a pytest plugin. No server, no
account, no network access.

What sets it apart (*revised*; the promise qualified by the owner, 2026-12-23): the baseline is a small,
hash-only text file committed next to the code, and the same logical data, with the same column names and
logical types, gives the same fingerprint whether it arrives as a DataFrame, a CSV, a Parquet file or a
SQL result. The fingerprint is a published specification with test vectors, so a result can be checked
independently of this library. Phase 0 sign-off includes a short written comparison with the existing
tools (DataFrame comparison libraries, snapshot-testing plugins, database diff tools, validation
frameworks, versioned table formats) to confirm that position before code is written.

### Codenames

Each system is named after Icecrown Citadel. An entry point shows its codename in a banner on an
interactive terminal only; logs, CI output and `--quiet` runs stay plain (*revised*).

| Codename | System | In v0.1 |
|---|---|---|
| **Frostmourne** | **The lead feature.** The snapshot engine: it captures a dataset's *soul* — a canonical, deterministic fingerprint of its schema and content, row by row | Phase 1 |
| **The Frozen Throne** | The snapshot store: the `.icecrown/` directory holding one baseline file per snapshot and optional frozen copies | Phase 1 |
| **Light's Hammer** | The foundation: packaging, the guidance machinery, the checkers, CI and the release pipeline | Phase 0 |
| **Gunship Battle** | Sources: the adapters that carry data in (Arrow, pandas, CSV, Parquet, SQL) and the `icecrown` command itself | Phase 2 |
| **Lord Marrowgar** | The schema ("bones") diff: columns added, removed, reordered, retyped | Phase 3 |
| **Blood Prince Council** | The keyed row and value diff: two datasets reconciled into added, removed and changed rows, within tolerances | Phase 4 |
| **Deathbringer Saurfang** | The gate: `verify` / `accept` with tolerances and the pytest plugin — the thing that fails a build | Phase 5 |
| **Lady Deathwhisper** | Reports: the findings as Markdown (for a pull request) and JSON | Phase 6 |
| **The Lich King** | The suite: the whole project's snapshots run as one, and the release | Phase 7 |
| Festergut | Distribution drift (statistical shift without a row-level baseline) | later |
| Rotface | Rot checks: staleness, null-rate and duplicate growth | later |
| Professor Putricide | Fault injection: mutate a dataset on purpose to prove the checks catch it | later |
| Blood-Queen Lana'thel | Lineage: the bloodline from a snapshot back to the inputs and code version that produced it | later |
| Valithria Dreamwalker | Healing: `thaw` a frozen copy back into a table | Phase 4; back into a source: later |
| Sindragosa | Cold storage: retention, compaction and a remote store | later |

Project Icecrown is an independent open source project, named after the legendary raid as an homage. It is
not affiliated with or endorsed by Blizzard Entertainment, and it has nothing to do with World of Warcraft.

## v0.1 — Frostmourne

Goal: a pip-installable first release in which a user can freeze a dataset, verify it in CI, read a
useful diff when it moved, and accept an intended change. Everything else waits.

### Scope rules

Owner decisions (2026-11-25):

- **Licence.** MIT, open source.
- **Naming.** Every feature is named after Icecrown Citadel; Frostmourne is the lead feature.
- **Process.** Development follows the process set up in Phase 0: an operating contract, a routing skill,
  writer / reader / reviewer agents, mechanical checkers, one verify command, phase-based delivery.
- **Quality bar.** A state-of-the-art library that follows current industry best practice.

Accepted as proposed (owner, 2026-11-25):

- **Offline and local.** The core makes no network call and needs no service. A database is reached only
  through a connection the user supplies.
- **Deterministic.** The same data gives the same fingerprint on every machine, operating system and
  library version the release supports. No wall-clock time, randomness or environment-dependent ordering
  enters a fingerprint.
- **Not in v0.1.** The *later* codenames above; polars / Spark / DuckDB adapters; a web UI; a remote
  store; nested column types.
- **Delivery.** One pull request per phase, several commits each.
- **Phase order.** Phases 0 to 7 in the order listed.
- **Sign-off.** Each phase lists what the owner confirms before its code is written.

*Revised* by the review, accepted (owner, 2026-11-25):

- **Arrow is the core.** The only runtime dependency is `pyarrow`; the fingerprint is computed from Arrow
  data. pandas is an optional extra and one adapter among others, as is SQL (`sqlalchemy`). This replaces
  the accepted default "`pandas` and `pyarrow`": pandas types change with a single null and between
  pandas versions, which would break the determinism rule. A new runtime dependency stays ask-first.
- **Support policy.** Every Python version that is not end-of-life, from 3.11. A stated lower bound for
  each dependency (`pyarrow` no lower than the release that fixed its known deserialisation
  vulnerability), tested in CI at the lowest bound, the latest release and the next pre-release.
- **Typed.** The package ships `py.typed` and passes a strict type check that gates every pull request.
- **What the privacy claim covers.** A baseline file holds hashes, schema and counts — never cell values —
  and a frozen copy is written only on request. The hashes are unsalted: someone who can guess a row can
  confirm it, so a baseline of low-entropy or very small data is not secret. Row hashes are never printed.
- **Threat model.** The fingerprint detects accidental change. It is not a defence against a party who
  deliberately constructs a colliding dataset.
- **Two format versions.** The store-format version (file layout; migratable) and the fingerprint-spec
  version (how bytes are hashed; an older spec stays readable or gives a clear "freeze again" error) are
  separate, both written from the first commit. Migrations are owed only from the 0.1.0 tag on.
- **Compatibility promise.** What is public, what 0.x may break and how a deprecation is announced is
  written down in Phase 0, in [docs/compatibility.md](docs/compatibility.md), and published with the
  release (the list here became a link: owner, 2026-12-23).

### Status

| Phase | Status | Pull request |
|---|---|---|
| 0 — Light's Hammer: foundation and guidance | Merged | [#2](https://github.com/Deluha/icecrown/pull/2) |
| 1 — Frostmourne: soul capture and the Frozen Throne | Merged | [#10](https://github.com/Deluha/icecrown/pull/10) |
| 2 — Gunship Battle: sources, the command and the basic gate | Merged | [#14](https://github.com/Deluha/icecrown/pull/14) |
| 3 — Lord Marrowgar: findings and schema diff | Merged | [#15](https://github.com/Deluha/icecrown/pull/15) |
| 4 — Blood Prince Council: row and value diff | Merged | [#16](https://github.com/Deluha/icecrown/pull/16) |
| 5 — Deathbringer Saurfang: the full gate | Merged | [#17](https://github.com/Deluha/icecrown/pull/17) |
| 6 — Lady Deathwhisper: reports | Merged | [#18](https://github.com/Deluha/icecrown/pull/18) |
| 7 — The Lich King: suite and release | In review | [#19](https://github.com/Deluha/icecrown/pull/19) |

### Running a phase

One development session per phase, in order. A phase starts only when the previous phase's pull request
is merged. Kick-off prompt: "Implement Phase N of `ROADMAP.md` following its Running a phase section."

1. **Read.** This file, then (from Phase 1 on) `CLAUDE.md` and the skill; from Phase 1 on, route each
   commit through the skill's workflow file.
2. **Sign-off first.** From Phase 2 to the end of v0.1 the owner delegates the sign-off to the session
   (owner, 2026-12-31): it keeps the accepted defaults, decides the open items itself and records them
   as below, marked "delegated". The owner reviews them in the pull request. Two things stay with the
   owner: a new runtime dependency or change of scope, and a release. Without that delegation, a
   sign-off item with a *proposed* or *revised* default is already accepted and is not asked again.
   Present the remaining items — those with no default, and the concrete form of the accepted ones
   (signatures, file layouts with sample content, sample output) — to the owner and wait for
   confirmation before writing code. Record each confirmed decision under the phase, dated, in the
   phase's first commit.
3. **Implement.** One commit per table row, in order, each passing the verify command (from the commit
   of Phase 0 that creates it).
4. **Review.** The `reviewer` agent reviews the whole phase diff before the pull request opens; its
   findings are fixed in further commits and reviewed again.
5. **Deliver.** One pull request for the phase; the phase's Status row names it ("In review"). The next
   phase's first commit sets the previous row to "Merged". Each phase adds its entry to the
   "Unreleased" section at the top of `CHANGELOG.md`; Phase 7 turns it into the release entry.
6. **Stay in scope.** The scope rules bind every phase. A phase that finds an agreed item infeasible, or
   needs something not listed here, stops and asks the owner; it never narrows or widens scope itself.
7. **Tests are offline.** No test touches the network or a live database. One exception (owner,
   2026-12-23): the opt-in PostgreSQL job of Phase 2, `ci-postgres.yml`, never part of the `CI gate`.
8. **Each phase ships something usable.** The package builds, installs and passes its tests from the
   built wheel at the end of every phase.

### Phase 0 — Light's Hammer: foundation and guidance

Builds the process and the pipeline every later phase runs under. No product feature.

| Commit | Content |
|---|---|
| 1 | Packaging: `pyproject.toml` with a standards-based build backend, SPDX licence expression, project URLs, the single product version (`0.1.0.dev0`) and dependency groups; `src/icecrown/` skeleton with `py.typed` and `__version__` read from the package metadata; a lockfile for development; `.gitignore`, `.gitattributes` (LF for text), `.editorconfig`; the source distribution excludes `.claude/`, `tools/` and `evals/`. Reserve the name `icecrown` on PyPI (free on 2026-11-25; distribution and import name are the same). |
| 2 | Quality configuration: lint and format (`ruff check`, `ruff format`), strict type check, pytest with warnings as errors, branch coverage with a threshold, property-based testing (Hypothesis), `.pre-commit-config.yaml` with the lint, format, type and secret-scan hooks, `.gitleaks.toml`. |
| 3 | Operating contract `CLAUDE.md`: operating principles, hard rules (short form, each pointing at its full form), the ask-first list, the workflow for any change. Budget: at most 80 lines and 8 KiB. |
| 4 | Routing skill `.claude/skills/project-icecrown-development/`: `SKILL.md` is a routing table only (task → the one file holding its detail); `references/` holds `conventions.md` (hard rules in full, module layout, simplicity audit, error handling), `style.md` (comments, console messages, CLI flags), `architecture.md` (module map, codenames, data flow), `qa-and-ci.md` (gates, verify, workflows), `checkers.md` (what each guard parses), `recipes.md` (grep-before-coding, decision format, orchestration, lessons loop) and `references/workflows/` (`adding-a-source.md`, `changing-the-fingerprint.md`, `changing-the-store-format.md`, `adding-a-cli-command.md`, `changing-guidance.md`, `releasing.md`). Product facts (fingerprint spec, store format, user guide) live once, under `docs/`; the skill points there. |
| 5 | Agents `.claude/agents/`: `implementer` (writer, from a complete brief; Read, Grep, Glob, Edit, Write, Bash), `reader` (read-only, reads spanning more than three files, answers with `file:line`; Read, Grep, Glob), `reviewer` (independent diff review, never the author, never edits; Read, Grep, Glob, Bash), `scribe` (notes outside the repository tree, never committed; Read, Write). Model and effort live only in agent frontmatter and the roles table of `recipes.md`. |
| 6 | Path rules `.claude/rules/` (pointer-only, at most 6 non-blank body lines, one per guarded area) and command skills (pointer-only): `verify`, `review-diff`, `guidance-change`, `new-source`, `release`. |
| 7 | `.claude/settings.json` (default mode, allow-list for the verify and check commands, `ask` gates mirroring the ask-first list, `deny` for secret files and the built-in explore agent) and hooks: `session-start.sh` (dev environment and git hooks in cloud sessions, skipped by `ICECROWN_SKIP_DEV_SETUP=1`) and `post_edit_check.py` (lint after an edit). A third hook was added after the phase; [qa-and-ci.md](.claude/skills/project-icecrown-development/references/qa-and-ci.md#hooks) lists them all. |
| 8 | Checkers under `tools/`, their tests under `tests/tools/`: `check_conventions.py` (the mechanical code conventions), `check_guidance_integrity.py` (pointers and anchors resolve, the `CLAUDE.md` budget, one routing row per reference, rule and command-skill shape), `check_docs_sync.py` (a code change in a documented area touches its doc; `[skip-docs]` on its own line in a commit body is the escape hatch), and `verify.py` (every check plus lint, format check, type check and tests; one pass/fail table). The checker hooks join the pre-commit config (docs-sync at commit-msg). |
| 9 | CI: `ci-pre-commit`, `ci-docs-sync`, `ci-tests` (the support-policy matrix on Linux, macOS and Windows, including one arm64 runner; lowest-bound, latest and pre-release dependency jobs; coverage; ending in one `CI gate` check) and `ci-build` (source distribution and wheel built on every pull request, metadata checked, the test suite run against the installed wheel). |
| 10 | Supply chain: every action pinned to a commit hash, least-privilege token permissions at the top of each workflow, workflow linting (actionlint and a workflow security linter), code scanning, dependency review, an OpenSSF Scorecard workflow, `dependabot.yml`, `CODEOWNERS`, and the branch ruleset the owner applies to `main`. |
| 11 | Release pipeline, rehearsed: a tag-triggered workflow using PyPI trusted publishing with build attestations, behind an approval-gated environment, creating the GitHub Release from the changelog entry. Proven in this phase by publishing `0.1.0.dev0` to TestPyPI. |
| 12 | Documentation site skeleton under `docs/`, built in CI with warnings as errors: home, user guide stub, API reference generated from docstrings, the compatibility promise, placeholders for the fingerprint spec and the store-format reference. |
| 13 | Community and release docs: `README.md` (what it is, codenames, quick start placeholder, documentation layers), `CONTRIBUTING.md` (a contributor needs only the verify command; the agent machinery is optional for humans), `CODE_OF_CONDUCT.md`, `SECURITY.md` (GitHub private vulnerability reporting, supported versions), issue templates, `.github/pull_request_template.md`, `CHANGELOG.md` with the "Unreleased" section, `tests/README.md`, `evals/evals.json` (routing and ask-first prompts run by hand before a guidance change merges). |

Design the phase follows:

- **Every fact lives in one file.** `CLAUDE.md` holds the contract; the skill routes each task to its
  authoritative file; product documentation lives under `docs/`. A pointer replaces a second copy.
- **Operating principles (proposed).** (1) Flag uncertainties — ask, don't assume; validate a request
  against repository patterns and flag a conflict instead of silently complying. (2) The orchestrator
  designs and signs off; the writer implements; the reader reads; the reviewer reviews. The session owns
  ask-first gates, design, briefs and the done gate (it reads the diff and runs the verify itself); a
  small edit — one file, about 20 changed lines, no ask-first item, no new logic — it makes itself.
  (3) Be concise; never drop a confidence label on an architectural call, a pattern-conflict flag or a
  better approach when one exists. (4) Modular, single source of truth; surgical changes over sweeping
  refactors.
- **Hard rules (proposed set, R1–R8; R4 and R6 *revised*).** R1 registries (sources, logical types,
  format versions) are imported, never hardcoded. R2 shared helpers are reused, never re-implemented;
  console output goes through the shared message helpers. R3 nothing non-deterministic in a fingerprint
  path. R4 no files the user didn't ask for; every test lives under `tests/`. R5 the core is offline and
  tests are offline, apart from the opt-in PostgreSQL job of Phase 2 (*revised*, owner, 2026-12-23), which
  is never part of the `CI gate`. R6 a store-format or fingerprint-spec change bumps its version, updates the published
  spec and its test vectors, and — from the 0.1.0 tag on — ships a migration or a clear "freeze again"
  error with a compatibility test. R7 docs move with the code. R8 entry points (CLI commands, the pytest
  plugin) hold only their flow; logic lives in private `_*.py` modules, and the public API is what
  `icecrown/__init__.py` exports.
- **Ask first (proposed list).** The fingerprint spec (canonicalisation, hash, combination); the store
  layout and baseline-file format; default tolerances and exit codes; public API and CLI signatures; a
  new runtime dependency or a changed lower bound; publishing a release; and the guidance machinery and
  CI (`CLAUDE.md`, `.claude/settings.json`, `.claude/agents/`, `.claude/hooks/`, `.github/workflows/`,
  `.pre-commit-config.yaml`, `.gitleaks.toml`).
- **Workflow for any change.** Understand the request → route through the skill and read the routed file
  → grep the established pattern → validate, flag conflicts → implement → verify → update the changed
  area's docs → simplicity audit and the `reviewer` agent on every non-trivial diff.
- **Subagent briefs** are self-contained: goal, files, exact change, constraints, acceptance criteria,
  report. A reviewer brief gives the diff range and the acceptance criteria, never the author's reasoning.
- **Lessons loop.** A class of review finding becomes, in order of preference, a checker rule, a test, a
  hook, or one guidance line; the pull-request template has a section for it.
- **Pull-request template sections.** Summary; Changes; Docs updated; QA gates run; Review agents run;
  Not tested / to do by hand; Lessons; Format changes (store-format or fingerprint-spec version bumped?
  y / n); Ask-first items touched.
- **Commits.** Imperative subject, at most 72 characters; the body explains why when it is not obvious.
- **Versioning.** Semantic; the version lives only in `pyproject.toml`; `CHANGELOG.md` is the one
  changelog, newest first, in the Keep a Changelog layout.

Sign-off: the prior-art comparison; the hard-rule set and the ask-first
list; the agents' model and effort tiers and the session model named in `.claude/settings.json`; the
`permissions` lists; the conventions the checker enforces mechanically; the exact CI matrix; the tools
behind commits 1, 2, 10 and 12 (*revised* defaults: `hatchling`, `uv` with `uv.lock`, `ruff`, `mypy`
strict, `zizmor`, CodeQL; the documentation generator is chosen at sign-off after checking which ones
are actively maintained); the coverage threshold (*revised*: 90 % branch); the `src/` layout
(*revised*, replacing the accepted flat layout: tests then run against the installed package, not the
checkout); `CHANGELOG.md` (*revised*, replacing `RELEASE_NOTES.md`); the branch ruleset.

Kept against the review's advice, because they are owner decisions: the full agent process in this phase
(the review found it heavy for a one-maintainer v0.1) and the codenames (the review suggested keeping
them out of user-facing output; the banner rule above is the compromise).

Confirmed at sign-off (owner, 2026-11-26):

- **Prior art.** No maintained tool combines a hash-only committed baseline, a cross-source fingerprint
  with a published spec, and the freeze → verify → explain → accept loop. The closest workflow is
  pytest-regressions' `dataframe_regression` (its baseline holds the values, pandas only); the closest
  keyed diff is datacompy (no baseline). Small fingerprint projects (df-fingerprint's "df-canon", dfhash,
  idhash) and the Dataverse UNF are prior art the Phase 1 spec cites. Position: a pytest-regressions-style
  workflow without the data in git, the same across sources.
- **Lower bounds.** `pyarrow>=18.0.0` (above the CVE-2023-47248 fix in 14.0.1; the first release that
  works with numpy 2 and makes numpy optional, so the lowest-bound job installs). Extras:
  `pandas>=2.2.2`, `sqlalchemy>=2.0`.
- **Support policy, concretely.** Python 3.11–3.15 (3.10 reached end of life on 2026-10-01; 3.15.0
  shipped on 2026-10-09). Pre-release: Python `3.16-dev` and pre-release dependencies, both reported
  and non-blocking.
- **CI matrix.** Tests on Python 3.11–3.15 on `ubuntu-24.04`; 3.11 and 3.15 on `macos-15` (arm64) and
  `windows-2025`; 3.15 on `ubuntu-24.04-arm`. Lowest-bound job (`uv --resolution lowest-direct`) on
  3.11. Combined branch coverage, 90 %, inside the `CI gate` check. Runner labels pinned, never
  `-latest`.
- **Documentation generator.** Sphinx with MyST-Parser, sphinx-autoapi and the Furo theme, built with
  warnings as errors. MkDocs has had no release since 2024-08 and Material for MkDocs reaches end of
  life on 2027-05-05; Zensical is revisited when its API-reference support is stable.
- **Further tools.** pre-commit, gitleaks, actionlint, Hypothesis, and `pytest-socket` (development
  only) to enforce offline tests.
- **Models.** Session `opus` at effort `high`; `implementer` `opus` / `high`; `reviewer` `opus` /
  `xhigh`; `reader` `sonnet` / `medium`; `scribe` `haiku` / `low`. Aliases, not pinned model IDs.
- **Permissions.** Default mode `acceptEdits`. Allow: the verify and check commands, `uv run` of
  pytest, ruff, mypy and pre-commit, `uv sync`, read-only git. Ask: edits to the guidance machinery and
  CI files, `pyproject.toml`, the fingerprint-spec and store-format docs; `uv add`, `uv remove`,
  `uv publish`, `git push`, `git tag`. Deny: reading `.env` files, keys and `~/.pypirc`; the built-in
  explore agent.
- **Mechanical conventions.** C1 console output only through the message helpers; C2 no clock,
  randomness, environment, locale or builtin `hash()` in a fingerprint path; C3 no network imports in
  `src/`; C4 public modules are only `__init__`, `__main__` and declared entry points, whose functions
  stay short; C5 test files only under `tests/`; C6 format-version constants only in the versions
  registry; C7 `__all__` exists, is sorted, and every name in it has a docstring.
- **Rulesets.** `main`: pull request required with no required approval (one maintainer), the CI
  checks required, conversations resolved, no force-push or deletion. `v*` tags: created only by the
  owner, never moved or deleted.
- **The PyPI name.** A pending trusted publisher does not reserve a name, so after the TestPyPI
  rehearsal `0.1.0.dev0` is also published to PyPI (pip skips pre-releases by default).

Owner steps still open, both due before the Phase 1 pull request merges (owner, 2026-12-23). Commits 1,
10, 11 and 13 and the sign-off above rely on them, and no session can take them. State checked on
2026-12-23.

- **The repository settings.** No ruleset is imported, so `main` is unprotected, and private
  vulnerability reporting is off although `SECURITY.md` sends reporters there. The list is in
  [qa-and-ci.md](.claude/skills/project-icecrown-development/references/qa-and-ci.md#repository-settings).
- **The release rehearsal.** `icecrown` is on neither TestPyPI nor PyPI and the repository has no tag, so
  the pipeline is unproven and the name is not reserved. The steps are in
  [releasing.md](.claude/skills/project-icecrown-development/references/workflows/releasing.md#one-time-setup-owner).
  Whether the environments and the pending publishers exist was not checked.

### Phase 1 — Frostmourne: soul capture and the Frozen Throne

The lead feature. After this phase the Python API can freeze a table and say whether another one matches.

| Commit | Content |
|---|---|
| 1 | The fingerprint specification, written before the code (`docs/`): the logical type model, the canonical byte form of each type, the row encoding, the combination of row hashes, and test vectors. Spec version 1. |
| 2 | Logical types on Arrow: integer, float, boolean, string, binary, date, time, timestamp (naive and zone-aware are distinct types), duration, decimal, null. The value is hashed, not its storage width: the same integer hashes the same as int8 or int64, and float16 and float32 are widened exactly to float64; dictionary-encoded columns are decoded. Refused with a clear error: nested types, columns of mixed type, duplicate or non-string column names. |
| 3 | Canonicalisation, vectorised and batched: one canonical byte form per cell, each with a type tag and a length prefix, so no two different rows share an encoding. |
| 4 | Row hashes and the content fingerprint: cells are bound to their column names and hashed in sorted-name order; the order-insensitive fingerprint is the sum of the row hashes modulo 2^256, finalised with the row count and the schema fingerprint, so duplicate rows count; an order-sensitive mode on request. |
| 5 | Schema fingerprint: column names and logical types. Storage width, time zone, decimal scale, column order and observed nullability are recorded beside it but are not part of the hash. |
| 6 | The soul: the baseline object (store-format version, spec version, name, schema, row count, schema and content fingerprints, one fingerprint per column, capture options) with a stable JSON form — sorted keys, LF line endings, no timestamp, no user or machine name. |
| 7 | The Frozen Throne: `.icecrown/snapshots/<name>.json`, one file per snapshot, which *is* the accepted baseline; snapshot names validated (no path traversal, safe on case-insensitive and Windows file systems); atomic writes. |
| 8 | Optional frozen copy: `.icecrown/frozen/<name>.parquet`, named after its snapshot, written only on request, replaced with its baseline or deleted when the new baseline has no copy, verified against the fingerprint when read. |
| 9 | Public API: `freeze(table, name, …)`, with an optional schema, and `verify(table, name, …)` returning a result object, `Soul`, the exception hierarchy; the pandas adapter behind the optional extra, which refuses a non-default index unless the caller says whether it is data. |
| 10 | Tests: the spec's test vectors; cross-platform golden fingerprints pinned across the CI matrix; property-based tests (row permutation never changes the fingerprint, a duplicated row always does, the same logical data through numpy-backed pandas, nullable pandas and Arrow, with a declared schema, gives the same fingerprint, a frozen copy reads back to its own fingerprint). |
| 11 | Benchmark suite (opt-in, not a CI gate) with a recorded throughput baseline. |
| 12 | Docs and changelog entry. |

Sign-off: the hash function (*proposed*: BLAKE2b-256 from the standard library); string normalisation
(*proposed*: none — bytes as stored, UTF-8); float handling (*proposed*: exact IEEE-754 bits with `-0.0`
made canonical); NaN and null (*revised*: one value by default, because pandas cannot tell them apart
in a float column; an option keeps them distinct); rounding (*revised*, replacing "N significant
digits": an opt-in number of decimal places per column, documented as unstable at rounding boundaries —
the recommended route for floats is a frozen copy with tolerances, Phase 4); timestamps (*revised*:
zone-aware values are hashed as UTC instants with the zone recorded beside the schema hash; naive and
aware never match each other; one fixed integer unit); decimals (*revised*: the numeric value is hashed,
the scale is recorded beside the schema hash); column order (*proposed*: recorded, not hashed unless
asked); per-column fingerprints in the baseline file (*revised*: on by default, with an option to leave them
out, since they reveal more about low-cardinality columns); the baseline file's JSON layout with a
sample; the `.icecrown/` layout; the signatures of `freeze` and `verify`; the throughput target
(*revised*: set at sign-off from a short spike, before commit 3 fixes the design).

Agreed design:

- A soul never holds cell values. Row hashes are kept in the frozen copy only, never in the baseline
  file and never in output.
- Baseline files are small text files meant to be committed to the user's repository; frozen copies are
  ignored by default, and committing small ones is a documented, supported choice. The layout keeps the
  two apart so one `.gitignore` line does it.
- The fingerprint depends on the data and the capture options only — not on the file it came from, the
  capture time or the machine.
- A capture option that changes the fingerprint (a declared schema, rounding, order sensitivity, NaN
  handling, index handling) is recorded in the baseline file. `verify` uses the recorded options; an
  explicit argument that conflicts with them is an error, never a silent override.
- `freeze` creates a baseline and refuses to replace an existing one; replacing is `accept` (Phase 2).

Decided (owner, 2026-12-23):

- **Declared schema.** `freeze` takes an optional schema, because without one numpy-backed pandas does
  not always agree with nullable pandas and Arrow: an integer column with a null becomes float, and some
  columns that are empty or hold only nulls lose their type (dates, times, decimals and binary among
  them). A schema can hide a column that turned from integer to float, so `verify` reports, as
  information, each column whose incoming type the schema changed.
- **The cross-source test (commit 10).** It always declares a schema, and keeps integers within ±2^53,
  the range a float holds exactly, in columns that hold a null. A second test pins what happens without a
  schema.
- **Time zone and decimal scale.** Recorded, not hashed, so equal instants and equal amounts match across
  sources; a change in either is reported as information.
- **A column of Arrow type `null`.** An empty or all-null column can arrive as `null`: from pandas
  objects, from a Parquet file pandas wrote from them, or from a SQLite query. `null` is a logical type
  of its own and matches only itself. Such a column therefore reads as retyped when it is empty on one
  run and not on the other, unless a declared schema gives its type.
- **Floats.** After widening, 0.5 matches in every width and 0.1 does not, because the stored values
  differ.
- **Column fingerprints.** Each is the same order-insensitive sum as the content fingerprint. A value
  swapped between two rows therefore moves the content but no column. When the baseline holds column
  fingerprints, `verify` says so: "the same values, paired differently across rows". In an
  order-sensitive snapshot, reordered rows also move the content and no column, so its message names both
  causes.
- **Frozen copy name.** With rounding on, or with NaN and null treated as one, two datasets with
  different values can share a content fingerprint, so a copy named by it could hold another snapshot's
  values. Named after its snapshot, an ignored copy can be out of date after a branch switch; the check
  on reading reports that unless the two fingerprints are equal.
- **An old frozen copy.** When a baseline is replaced and no new copy is requested, the old copy is
  deleted. Left in place, it would hold the values of the old baseline and fail its check at the next
  read, unless the two fingerprints are equal. A deleted copy that was not committed cannot be recovered.

Confirmed at sign-off (owner, 2026-12-23):

- **The fingerprint.** The accepted defaults above, in the concrete form of the
  [specification](docs/reference/fingerprint-spec.md), version 1. A column fingerprint covers the
  column's own name, type and values, not the table's schema. Timestamps and durations are whole seconds
  and nanoseconds, because nanoseconds in 64 bits cannot hold the year 9999. Rounding takes 0 to 15
  places, on float columns only. NaN counts as missing by default.
- **What a declared schema may convert.** Only the lossless conversions the specification lists. Anything
  else is refused at `freeze`; at `verify` the column is reported as unfit and the result never matches.
  A declared schema may name only some of the columns.
- **Layout.** `.icecrown/snapshots/<name>.json` and, on request, `.icecrown/frozen/<name>.parquet`.
  Icecrown writes `.icecrown/.gitignore`, holding `/frozen/`, when it creates the folder and never
  touches it again. A name has 1 to 100 characters from `a-z`, `0-9`, `_`, `-` and `.`, starts with a
  letter or digit and does not end in a dot; Windows device names are refused.
- **Baseline file.** JSON with a two-space indent. Top level: `columns`, `content_fingerprint`,
  `fingerprint_spec`, `name`, `options`, `row_count`, `schema_fingerprint`, `store_format`. Each column,
  in table order: `name`, `type` (the logical type hashed), `storage` (the Arrow type that arrived),
  `has_nulls`, `fingerprint` unless left out, and `scale` or `time_zone` where they apply. Options:
  `column_order`, `index`, `nan_is_null`, `rounding`, `row_order`, `schema`. A declared schema is recorded
  as type names, one per column, such as `"amount": "decimal128(12, 2)"`.
- **Frozen copy.** The values before rounding, with an `icecrown.row_hash` column; a table that already
  has a column of that name is refused.
- **Signatures.** `freeze(table, name, *, schema=None, rounding=None, row_order=False,
  column_order=False, nan_is_null=True, index=None, column_fingerprints=True, frozen_copy=False,
  directory=".icecrown")` returns a `Soul`. `verify(table, name, *, schema=None, rounding=None,
  row_order=None, column_order=None, nan_is_null=None, index=None, directory=".icecrown")` returns a
  `VerifyResult`; `None` means the recorded option. Drift is a result, not an exception, and the library
  prints nothing. If the baseline records no `index`, `verify` accepts the one passed. `Soul` has the
  fields of the baseline file, with `to_json()` and `from_json()`; `Column` and `CaptureOptions` are
  exported with it.
- **`VerifyResult`.** `matches`, `baseline`, `actual`, `changed_columns`, `added_columns`,
  `removed_columns`, `retyped_columns`, `unfit_columns` and `notes`; it is true only when it matches.
- **Exceptions**, under `IcecrownError`: `UnsupportedDataError`, `DeclaredSchemaError`, `OptionError`,
  `SnapshotNameError`, `BaselineExistsError`, `BaselineNotFoundError`, `BaselineFormatError` and
  `FrozenCopyError`.
- **pandas.** An object column that holds more than one Python type, missing values aside, is refused:
  the conversion to Arrow accepts some mixtures silently. An index other than the default one is refused
  unless the caller says whether it is data.
- **Throughput target.** One million rows by ten columns on one core within 10 seconds, and within 3
  without column fingerprints. The spike took 7.4 and 1.5 seconds on Python 3.11 with pyarrow 18.0.0, and
  5.3 and 1.3 on Python 3.13 with pyarrow 26.0.1 (2.1 GHz Xeon). A target, not a CI gate.

Decided before the pull request (owner, 2026-12-23):

- **Extension types that pyarrow does not know.** A column whose field metadata names an extension type is
  refused, as it is by a pyarrow that knows the type.
- **Time zones.** A zone that is a file path is refused, in a table and in a declared schema: a baseline
  records the zone, and a path can hold a user name.
- **Times too large.** A `time` that does not fit in 64 bits as nanoseconds is refused.
- **Times outside a day.** A `time` that is negative, or of 24 hours or more, is accepted and hashed as the
  number it is.

### Phase 2 — Gunship Battle: sources, the command and the basic gate

After this phase the command line can freeze, verify and accept at fingerprint level, with exit codes,
in CI.

| Commit | Content |
|---|---|
| 1 | Source registry and the adapter contract: a source turns a reference into Arrow record batches with logical types. |
| 2 | File sources: Parquet, and CSV read with pinned parsing options (no implicit null strings, no silent type inference): column types are declared and every other column is read as text; the resulting schema is recorded in the baseline at `freeze` and re-applied at `verify`, where a value that no longer fits is a finding. |
| 3 | SQL source behind the optional extra: a table name or a query file, read inside one transaction; the connection URL comes only from an environment variable (`ICECROWN_DB_URL`, unless the snapshot names another) and is never written to a baseline, a log or an error message. An order-sensitive snapshot of a query without a stated order is refused. Tested on in-memory SQLite and on synthetic typed result sets for the types SQLite lacks; an opt-in CI job, outside the `CI gate`, tests against a real PostgreSQL. |
| 4 | Minimal `icecrown.toml`: each snapshot declared once (name, source, capture options and, for SQL, optionally the name of the environment variable that holds its URL). No secrets. |
| 5 | `accept` in the API: replace an existing baseline with the current state. The `icecrown` command: `freeze`, `verify` (fingerprint match or drift, naming the columns whose fingerprint moved), `accept` and `status` (the declared snapshots and whether each has a baseline, without reading any source); shared flags; `--quiet`; banners on a terminal only. |
| 6 | Exit codes, documented and tested, an unexpected internal error included. |
| 7 | Docs and changelog entry. |

Sign-off: the adapter contract; the `icecrown.toml` schema with a sample file; CSV parsing options; the
command and flag names; the CLI library (*proposed*: `argparse`, no new dependency); the exit-code table
(*proposed*: 0 match, 1 drift, 2 usage or configuration error, 3 missing baseline; *revised*: 4 when a
source cannot be read, so CI can tell drift from an infrastructure failure; 5 on an unexpected internal
error (owner, 2026-12-23)); behaviour on a first run with no baseline (*proposed*: fail, and say how to
freeze); *revised*, replacing `sql:<query>` with `--url`: no inline query and no URL flag, because both
end up in shell history, process lists and CI logs.

Decided (owner, 2026-12-23):

- **`accept` comes in this phase.** `freeze` refuses to replace a baseline, so without `accept` the only
  way to update one would be to delete its file by hand. Phase 5 keeps the pytest flag and the final
  output.
- **CSV types.** They are declared in `icecrown.toml` or through the schema argument of `freeze` (Phase
  1), and applied while the file is parsed, because a later cast cannot bring back `001` once it was read
  as the integer 1. No value is lost, but an undeclared number column does not match its DataFrame.
- **Exit code 5: unexpected internal error.** Python exits with 1 on an uncaught exception, and 1 means
  drift here. Codes 0 to 4 stay as they are. One gap remains: a failure while the package itself loads,
  such as a broken `pyarrow`, happens before the command can catch it and still exits with 1. The
  exit-code table says so.
- **More than one database.** A single variable would allow one database per run, so a snapshot in
  `icecrown.toml` may name another environment variable, never a URL. Without one, `ICECROWN_DB_URL`
  applies.
- **A real PostgreSQL.** SQLite has no native decimal, date or timestamp type, and synthetic result sets
  do not show what a driver returns. The opt-in job needs a new workflow, a PostgreSQL driver among the
  development dependencies, and an exception to R5; the commit that adds the job writes that exception
  into the rule and every place that repeats it.

Decided (delegated, 2026-12-31):

- **References.** A source reference is one string: `orders.parquet`, `orders.csv`, `monthly.sql` (a
  query file) or `sql:orders` (a table or view, `sql:sales.orders` with its schema). `parquet:`, `csv:`
  and `sql:` name the source where the suffix does not. A reference with a URI scheme (`s3://…`) is
  refused. The API takes a reference, as a string or a path, wherever it takes a table. A relative path
  starts at the working directory in the API and at the folder of `icecrown.toml` in the command.
- **Adapter contract.** An adapter is one module, `_sources/_<name>.py`, with one function
  `read(target, request) -> pyarrow.Table`; the registry in `_sources/__init__.py` maps its name and its
  file suffix to it, and imports it when it is first used. The table carries the record batches: a
  fingerprint needs whole columns, so an iterator would only be collected again. `request` holds what
  an adapter may need: the declared types, whether the row order counts, and the name of the environment
  variable with the URL. An adapter raises `SourceError` for what it cannot read, and
  `UnsupportedDataError` for a type that it cannot represent.
- **CSV parsing.** Fixed, with no options: UTF-8 (a byte-order mark is skipped), comma, double quotes
  doubled inside a value, line breaks allowed inside quotes, a header row with the column names. Every
  field is read as text, and a declared column is then parsed from its text. An empty field is the empty
  string in a text column and a missing value in a column declared as another type; no other text means
  "missing". A blank line is a row with one empty field, so it is refused in a file with more columns
  instead of being skipped. Text after a closing quote and a quote that is never closed are refused as
  well, and a row longer than 16 MiB may be. Another dialect is read with pyarrow or pandas and passed as
  a table. The baseline already records the declared types, and every other column is text, so the format
  of the baseline file does not change.
- **SQL.** The types follow the values that the driver returns, for a table as for a query. A column whose
  values have more than one type, or a type with no Arrow counterpart, is refused with the advice to
  cast it in the query. The transaction is always rolled back. A snapshot with `row_order` needs a query
  file with an `ORDER BY` outside any parenthesis. An error of the driver is reported by its class and
  its code alone, because its text can hold the URL or a cell value.
- **`icecrown.toml`.** Read from the working directory or from `--config`. The file is the whole
  declaration: an option that it leaves out has its default, and one that disagrees with the baseline is
  an error until the snapshot is accepted again. An unknown key is an error. The baselines are in
  `.icecrown/` beside the file.

  ```toml
  [snapshots.orders]
  source = "exports/orders.csv"
  schema = { order_id = "int64", amount = "decimal128(12, 2)", day = "date32[day]" }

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

- **Command.** `icecrown freeze NAME`, `icecrown verify NAME`, `icecrown accept NAME` and
  `icecrown status`, each with `--config PATH` and `--quiet`/`-q`; `icecrown --version`. `NAME` is a
  snapshot of `icecrown.toml`. `--quiet` leaves only errors, so drift shows in the exit code alone.
  `--format` and `--output` come with the reports (Phase 6), and a run without a name in Phase 7.
- **`accept`.** It takes the arguments of `freeze` and returns the new soul. An option that is left out
  keeps the value of the baseline it replaces; without a baseline it raises `BaselineNotFoundError`.
- **Errors.** Two new classes: `ConfigError` (exit code 2) for `icecrown.toml`, a malformed reference, an
  environment variable that is not set and a missing extra; `SourceError` (exit code 4) for a source that
  cannot be read. `UnsupportedDataError` also exits with 4. Every other `IcecrownError` exits with 2,
  apart from the missing baseline.

### Phase 3 — Lord Marrowgar: findings and schema diff

| Commit | Content |
|---|---|
| 1 | The finding model shared by every diff and by `verify` (kind, severity, column, before, after) and its console rendering: summary first, bounded in length. `verify` from Phase 2 moves onto it. |
| 2 | Schema comparison of two souls: columns added, removed, retyped, reordered; storage width, time zone, decimal scale and nullability changes reported as information. |
| 3 | `icecrown diff --schema` and the API `diff_schema`. |
| 4 | Docs and changelog entry. |

Sign-off: the finding model's fields; the console layout with sample output; which schema changes are
breaking by default (*proposed*: removed and retyped columns break; added and reordered columns warn);
rename detection (*proposed*: not in v0.1 — a rename reads as one removed and one added column);
*revised*: warnings exit 0 unless `--strict` is given.

Decided (delegated, 2026-12-31):

- **The finding.** `Finding` has a `kind` and a `severity` (both string enumerations), the `column` it is
  about or None for the whole table, what was there `before` and `after`, and a `detail`: a sentence for
  what the other fields cannot say, such as why a column does not fit its declared type. It never holds a
  cell value or a hash.
- **Severity.** `breaking`, `warning` or `info`. In a schema diff a removed, retyped or unfit column
  breaks, an added column and another column order warn, and a change of storage type, time zone, decimal
  scale or of whether a column holds nulls is information. In `verify` every difference that the
  fingerprints cover is breaking, because the gate asks for equality; the fingerprints, not the findings,
  decide whether a table matches.
- **`verify` on findings.** `VerifyResult` stores `findings`; the tuples of column names and the notes are
  derived from them. `verify` says nothing of a changed storage type or of nulls, which no fingerprint of
  the schema covers: `diff --schema` does.
- **Console layout.** The outcome with a count of each severity, then one line for each kind of change with
  at most ten columns, then at most ten notes, those of breaking findings first; nothing marks a breaking
  change, and a warning is marked:

  ```text
  schema: breaking. 2 breaking changes, 2 warnings, 1 note.
    added (warning): channel
    removed: discount
    retyped: amount (was integer, now float)
    warning: the columns are in another order
    note: id storage was int32, now int64
  ```

  Without a breaking change the outcome is `compatible`, and without any finding `equal`.
- **API.** `diff_schema(before, after, *, index=None, url_env=None) -> SchemaDiff`. Each side is a soul, a
  table or a reference. A table beside a soul is captured with the options of that soul, so that both have
  the same declared types; two tables are captured with the defaults. A `SchemaDiff` has `findings`, is
  true when none of them breaks, and its text is the report.
- **Command.** `icecrown diff --schema NAME` compares the baseline of a snapshot with its source, and
  `icecrown diff --schema BEFORE AFTER` compares two references, relative to the working directory and
  without reading `icecrown.toml`. Phase 4 keeps both forms and drops the need for `--schema`. A breaking
  change exits 1, as drift does; a warning exits 1 only with `--strict`, a flag of `diff` alone.
- **Column order.** A table is reordered when the columns that both sides have are in another order, so an
  added column alone never reorders. A schema diff says so whatever the option `column_order` is.
- **Renames.** Not detected: a rename reads as one removed and one added column.

### Phase 4 — Blood Prince Council: row and value diff

| Commit | Content |
|---|---|
| 1 | Keyed reconciliation of two tables: rows added, removed, changed. Computed as an Arrow join on key and row hash, so only changed rows are materialised. Duplicate or null keys are an error by default. |
| 2 | Value diff per changed row and column, with absolute and relative tolerances declared per column in `icecrown.toml` (numeric, decimal and timestamp columns). |
| 3 | Summary statistics of a diff: counts per kind and per column, the largest moves. |
| 4 | Keyless fallback: when no key is declared, the diff reports how many rows appeared and disappeared — counts only. |
| 5 | `icecrown diff` in two forms — a snapshot against its frozen copy, and any two sources against each other (for CI: the base branch's output against the pull request's) — and the API `diff`. |
| 6 | A scaled memory test with an assertion in CI, and the full-size case in the opt-in benchmark suite. |
| 7 | `thaw`: the API function that returns the table of a frozen copy. |
| 8 | A section of the user guide, "Keeping one state per period". |
| 9 | Docs and changelog entry. |

Sign-off: how keys and tolerances are declared; tolerance semantics (*proposed*: a value passes when it
is within the absolute *or* the relative tolerance; NaN equals NaN; null differs from zero; *revised*:
the relative tolerance is measured against the baseline value, and infinities are equal only with the
same sign); what a diff does without a frozen copy (*proposed*: it reports that only match / no-match
and the moved columns are available, and names the freeze option and the two-source form); the size it
must handle (*proposed*: 5 million rows × 50 columns on 8 GB — in the benchmark suite, not in CI).

Decided (owner, 2026-12-23):

- **The diff follows the capture options.** By default the fingerprint treats NaN and null as one value,
  and a snapshot may round, so a diff that ignored both could report a change that `verify` calls a
  match. In a diff against a frozen copy, two values are equal when they match under the NaN and rounding
  options recorded in the baseline, *or* when the unrounded values are within tolerance. A diff of two
  sources has no baseline, so it uses the defaults unless flags say otherwise.

Decided (owner, 2026-12-31):

- **`thaw` (commit 7).** `thaw(name: str, *, directory: str | os.PathLike[str] = ".icecrown") ->
  pyarrow.Table` reads the baseline, then the frozen copy with the check that `read_copy` makes, and drops
  the column `icecrown.row_hash`. The copy is always verified. `thaw` writes nothing, changes no format and
  raises only errors that exist: `SnapshotNameError`, `BaselineNotFoundError`, `BaselineFormatError` and
  `FrozenCopyError`. The docs state what the check cannot notice (a change below the declared rounding, NaN
  against null when `nan_is_null` is on, -0.0 against 0.0, the order of the rows unless `row_order` is on,
  and another time zone, decimal scale or storage type) and what a copy does not keep (NOT NULL, and the
  metadata of the fields and the table). Writing the data back to a source stays later.
- **One state per period (commit 8).** The guide shows `freeze(table, "orders", frozen_copy=True,
  directory="history/2026-11")`. It warns that a folder that already exists gets no `.gitignore`, so that
  `git add` stages cell values, and advises `frozen/` in `history/.gitignore`. It says that Icecrown
  records no time, and that two simultaneous freezes of one new name can both succeed.

Decided (delegated, 2026-12-31): the owner delegated the open sign-offs to the session that does the work;
these are open to the owner's review in the pull request. The proposed and revised defaults above are kept.

- **Declaring keys and tolerances.** In `icecrown.toml`, per snapshot:

  ```toml
  key = ["order_id"]
  tolerances = { amount = { absolute = 0.01 }, rate = { relative = 1e-6 } }
  ```

  A baseline records neither, so the store format does not change, and editing them needs no `accept`.
  Tolerances without a key are an error, because without a key no two values belong together.
- **Tolerances.** `Tolerance(absolute=0, relative=0)`, both finite and not negative, for integer, float,
  decimal and timestamp columns. For a timestamp `absolute` is in seconds and `relative` is refused. A
  tolerance on another type, on a key column or on a column that neither side has is an error. Integers,
  decimals and timestamps are compared exactly; floats in float64, so a difference that lies exactly on the
  limit may go either way. Null, NaN and the infinities never pass by tolerance.
- **The API.**

  ```python
  diff(
      before: Soul | pyarrow.Table | pandas.DataFrame | str | os.PathLike[str],
      after: pyarrow.Table | pandas.DataFrame | str | os.PathLike[str],
      *,
      key: str | Sequence[str] | None = None,
      tolerances: Mapping[str, Tolerance] | None = None,
      schema: pyarrow.Schema | None = None,
      rounding: Mapping[str, int] | None = None,
      nan_is_null: bool | None = None,
      index: bool | None = None,
      url_env: str | None = None,
      directory: str | os.PathLike[str] = ".icecrown",
  ) -> TableDiff
  ```

  A `Soul` stands for its frozen copy in `directory`; it records `schema`, `rounding` and `nan_is_null`, so
  giving one of them as well is an error. `TableDiff` holds the findings, the counts of rows, the keys of
  the rows added, removed and changed, and one `ColumnChange` per changed column with its largest `Move`s.
  It is true when no row differs and no finding is breaking. Its `repr` and its text hold no key and no
  cell value, so that a failed assertion does not write data into a CI log.
- **Keys.** A null key or a duplicate key is an error that gives the count, never the value. A key column
  that one side lacks, or whose type changed, is a breaking finding: the rows are then not compared.
- **Matching.** Rows are matched by looking up the hash of the key, then compared by the hash of the row,
  instead of through an Arrow join: same result, less memory, and no thread pool. Only changed rows are
  materialised, as commit 1 asks.
- **The command.** `--schema` becomes optional and keeps its meaning, the schema alone.

  ```text
  icecrown diff NAME [--schema] [--strict] [--config PATH]
  icecrown diff BEFORE AFTER [--schema] [--strict] [--key COLUMN]...
                [--absolute-tolerance COLUMN=NUMBER]... [--relative-tolerance COLUMN=NUMBER]...
                [--rounding COLUMN=PLACES]... [--nan-is-value]
  ```

  The flags of the second line on are refused with `NAME`, whose options `icecrown.toml` declares, and with
  `--schema`. Exit codes stay: 0 without a difference, 1 with one, 2 for a usage error, which includes a
  snapshot without a frozen copy.
- **Sample output.** The size of the largest move is shown; it is derived from the values, and the guide
  says so. No key and no cell value is shown: `--show-values` stays in Phase 6.

  ```text
  diff: different. 1 row added, 1 row removed, 2 rows changed. 120 rows before, 120 rows after.
    changed amount: 2 rows, largest move 4.5
    changed status: 1 row
  ```

  Without a key: `diff: different. 3 rows appeared, 3 rows disappeared. 120 rows before, 120 rows after.`
  and a note that a key tells which rows changed.
- **Memory (commit 6).** The target is missed by about 4 %: a diff of 5 million rows × 50 columns peaks at
  8.3 to 8.4 GB. Both tables are held whole, which takes 5.4 GB. The figures are in
  [tests/README.md](tests/README.md#memory). Open to the owner: accept this, or read the tables in parts
  later.

### Phase 5 — Deathbringer Saurfang: the full gate

| Commit | Content |
|---|---|
| 1 | `icecrown verify` with tolerances: an equal fingerprint passes; otherwise, with a frozen copy, the tolerance diff decides; without one, it is drift, and `verify` says that any declared tolerances were not applied. `freeze` warns when a snapshot declares tolerances and has no frozen copy. |
| 2 | The final output of `icecrown accept` (the command itself comes in Phase 2). The change to the baseline file, and the commit message the user writes for it, are the history. |
| 3 | The pytest plugin, registered through the standard entry point: a `frostmourne` fixture (`frostmourne.verify(table)`), a default snapshot name derived from the test id, an `--icecrown-accept` flag, safe under parallel test runs, and a report of baselines no test used. Tested with pytest's own plugin-testing fixture. |
| 4 | A documented GitHub Actions example that runs `verify` on a pull request with a read-only token and writes the result to the job summary; on pull requests from forks it works for snapshots of files and of data built in the run. |
| 5 | Docs and changelog entry. |

Sign-off: the fixture's name and signature (*revised*: `frostmourne`, replacing `icecrown`, which would
shadow `import icecrown` inside a test module); *revised*, replacing the in-store history with a required
reason: no history file — it would conflict on every merge, and git already records who changed a
baseline, when and why; the `status` and `accept` output.

Decided (owner, 2026-12-23):

- **When tolerances cannot apply.** They need a frozen copy, and git ignores frozen copies by default, so
  in CI a fresh checkout reports any float difference as drift. Committing a small copy (Phase 1) solves
  this, at the price of cell values in git. For data too large to commit, the guide points to the
  two-source diff of Phase 4, which runs the pipeline twice.
- **Forks (commit 4).** On the `pull_request` event GitHub passes no secrets to a run from a fork, so a
  snapshot that needs a database URL cannot run there. The example says so, and says that switching to
  `pull_request_target` to reach the secret is unsafe: the example has to check out the pull request, so
  the fork's code would run with the secret.

Decided (delegated, 2027-01-01): the owner delegated the open sign-offs to the session that does the work;
these are its decisions, for the owner to review in the pull request.

- **Tolerances in `verify` (commit 1).** `verify` gains two keyword arguments, `key` and `tolerances`, as
  `diff` has them. `icecrown verify NAME` passes what `icecrown.toml` declares. One without the other is an
  error in Python; in the file a `key` alone stays valid, because `icecrown diff` uses it.
  - Equal fingerprints are a match, and the frozen copy is not read.
  - When the content differs, the rows of the frozen copy decide. The gate stays stricter than `diff`: a
    change of the schema that `diff` only warns of, such as an added column, is drift whatever the rows say,
    and so is another order of the columns or rows where the baseline declares that order.
  - When the rows cannot be compared, it is drift, and a note gives the reason: the copy is missing, damaged
    or of another baseline, or the key is null or repeated in the data. None of these is an exception,
    because the data did differ from the baseline. The note is a finding of the new public `FindingKind`
    `tolerances_unapplied`. It is `breaking` and stands first, so that other notes cannot push it out of the
    report.
  - `VerifyResult` gains `diff`, the `TableDiff` that decided, or `None`. `changed_columns` then names only
    the columns that moved beyond their tolerance. The baseline does not record key or tolerances, so the
    store format does not change. Exit codes stay.

  ```text
  orders: match. 120 rows.
    within tolerance: 3 rows
  ```

  ```text
  orders: drift. 1 row added, 2 rows changed. 120 rows before, 121 rows after.
    changed amount: 2 rows, largest move 4.5
    within tolerance: 3 rows
  ```

  ```text
  orders: drift. 120 rows, as in the baseline.
    changed: amount
    note: the tolerances were not applied. No frozen copy for snapshot "orders": ...
  ```

- **The warning of `freeze`.** `icecrown freeze` and `icecrown accept` add a line that starts with
  `warning:` when the file declares tolerances without `frozen_copy = true`. The exit code stays 0. It is
  part of the report on standard output, so `--quiet` hides it.
- **`accept` (commit 2).** It says what moved from the earlier baseline to the new one. Values are compared
  only when both were captured with the same options; otherwise a note names the options that changed. The
  last line reminds the user of the commit, which is the history. An unchanged baseline says so and has no
  such line. The Python function still returns the new `Soul`.

  ```text
  orders: accepted. 1200 rows, 3 columns. The earlier baseline had 1200 rows.
    changed: amount
    baseline: .icecrown/snapshots/orders.json
    Commit the baseline file, and say in the message why the data changed.
  ```

  ```text
  orders: accepted. 1200 rows, 3 columns. The baseline is the same as before.
    baseline: .icecrown/snapshots/orders.json
  ```

- **The copy in the output.** `icecrown freeze` and `icecrown accept` add a line `frozen copy: PATH` after
  the `baseline:` line when they wrote one.
- **`status`.** The two lines of Phase 2 stay. A snapshot that declares `frozen_copy` or `tolerances` and has
  a baseline but no copy reads `orders: has a baseline, no frozen copy`. The exit code stays 0.
- **The fixture (commit 3).** `frostmourne` has one method:

  ```python
  frostmourne.verify(
      table, name=None, *, key=None, tolerances=None, schema=None, rounding=None, row_order=None,
      column_order=None, nan_is_null=None, index=None, column_fingerprints=None, frozen_copy=None,
      url_env=None,
  ) -> VerifyResult
  ```

  - Drift fails the test with the text of the result, which holds no cell value. A missing baseline fails it
    too, and the message names the flag that records one. Nothing is ever recorded without the flag.
  - `--icecrown-accept` records the baseline of each snapshot that the run verifies, new or not. An option
    left at `None` is the recorded one, or the default of `freeze` for a new baseline.
    `column_fingerprints` and `frozen_copy` have an effect only then. A name that the same run has already
    recorded is verified instead, so two tests that share a name cannot overwrite each other unnoticed.
  - While recording, `key` and `tolerances` are checked as a later `verify` checks them, before anything is
    written, but not applied.
  - The end of the output counts the new, changed and unchanged baselines, and names the new and changed
    ones.
  - The store is `.icecrown/` in the root directory of pytest.
  - The default name is the test id in the letters that a name may have: `tests/test_orders.py::test_daily`
    becomes `tests.test_orders.test_daily`. When that loses something, as for capitals, parameters or a long
    id, a short hash of the id is added, so that two tests do not share a name by accident. A test that
    verifies two tables names at least one of them; a second default name in one test is an error.
  - `--icecrown-unused` lists the baselines that no test of the run used, without those that `icecrown.toml`
    declares for the command. It is asked for, and not printed by itself, because a run of some tests would
    call most baselines unused. It changes no exit code and deletes nothing.
  - With pytest-xdist the workers hand the names that they used and recorded to the main process, which
    reports them once. They go with the report of each test, so a crash loses at most the test that it
    hit, and a name that two workers recorded, a replacement worker included, gives a warning. Each file
    is written atomically. Tests that share a name and record it belong in one worker. pytest-xdist
    becomes a development dependency, to test this; neither it nor pytest becomes a runtime dependency.
  - The class is `icecrown.pytest_plugin.Frostmourne`, for the annotation of a test argument. `import icecrown`
    imports neither pytest nor the plugin.
- **The Actions example (commit 4)** is a section of the user guide and not a workflow of this repository.

### Phase 6 — Lady Deathwhisper: reports

| Commit | Content |
|---|---|
| 1 | The report model: one structure built from the findings of Phases 3 to 5. |
| 2 | Markdown report sized for a pull request, with every piece of data-derived text escaped. |
| 3 | JSON report with a versioned, documented schema. |
| 4 | `--format` and `--output` on `verify` and `diff`; the console rendering of Phase 3 stays the default. |
| 5 | Docs and changelog entry. |

Sign-off: the two layouts with sample output; whether a report may show cell values (*proposed*: yes
in the console, off by default in Markdown and JSON, behind `--show-values`); the length bounds.

Decided (delegated, 2027-01-01): the owner delegated the open sign-offs to the session that does the
work; these are its decisions, for the owner to review in the pull request.

- **Flags (commit 4).** `verify` and `diff` get three flags, which mean the same on both:

  ```text
  --format {console,markdown,json}  the form of the report (default: console)
  --output PATH                     write the report to a file, and the console report to the terminal
  --show-values                     show keys and cell values in the report
  ```

  Without `--output`, standard output holds the report in the chosen form and nothing else: no banner.
  With it, the file holds that report, in UTF-8, and standard output the console report, so that one
  run fills both the log and a file. The file is replaced, not appended to, and its folder must exist;
  a file that cannot be written is a usage error (exit code 2), after the console report. `--quiet`
  silences standard output and not the file. A run that ends in an error writes no report and leaves
  an older file as it is, so the exit code comes first. `freeze`, `accept` and `status` get no flag, and
  there is no new Python API.
- **Cell values are off by default in every form**, the console included, and `--show-values` switches
  them on in every form. This differs from the proposal, which had them on in the console: a console
  report in CI is a log, and Phases 3 to 5 kept keys and values out of it. The size of the largest move
  is shown as before. `--show-values` with `--schema` is a usage error, since a schema has no values.
  The text of a result in Python, and so that of a failed assertion, never holds a value.
- **How a value is written.** A null is `null`, a string has JSON quotes, bytes are `0x` and hexadecimal
  digits, an aware timestamp is in UTC with a `Z`. In JSON a null is `null` and every other value a
  string, without the added quotes, because a JSON number holds neither a NaN nor every 64-bit integer.
- **The console report with values** has the three largest moves under each column, then the keys of
  added and removed rows:

  ```text
  orders: drift. 1 row added, 2 rows changed. 3 rows before, 4 rows after.
    changed amount: 2 rows, largest move 4.5
      id=17: 10.0 -> 14.5
      id=42: 3.0 -> 3.5
    rows added: id=1001
    added: discount, region
  ```

- **The Markdown report (commit 2)** has a heading, the counts, a table of changed columns and a list of
  findings; `--show-values` adds the second table and the keys:

  ```markdown
  ### `orders` verify: drift

  1 row added, 2 rows changed. 3 rows before, 4 rows after.

  | Column | Rows changed | Largest move |
  |---|---:|---:|
  | `amount` | 2 | 4.5 |

  | Column | Key | Before | After |
  |---|---|---|---|
  | `amount` | `id=17` | `10.0` | `14.5` |
  | `amount` | `id=42` | `3.0` | `3.5` |

  - rows added: `id=1001`
  - added: `discount`, `region`
  ```

  The heading names the snapshot if there is one, then the check (`verify`, `diff` or `schema`), then the
  outcome. Two references are never named, because one can be a URL. Every text that can come from the
  data is a code span, which GitHub scans for no mention, issue number, link, emoji or HTML. Backslash
  escapes would not do: GitHub looks for mentions after it has removed them.
- **Bounds.** Both text reports name ten columns, ten findings of a kind and ten keys, each cut in the
  middle at 300 characters, with a count of the rest. A Markdown report holds at most 60,000
  characters, because a comment on GitHub holds 65,536: whole lines go from its end, and a last line
  says so. JSON lists every column and finding in full, at most ten moves of a column and the first
  100 keys of each list, with a value or a key cut at 300 characters.
- **The JSON report (commit 3)** has its version in `_versions.py`, a page under `docs/reference/`, and
  a list of results, so that the combined report of Phase 7 needs no other version:

  ```json
  {
    "schema_version": 1,
    "icecrown_version": "0.1.0",
    "passed": false,
    "values_shown": true,
    "results": [
      {
        "check": "verify",
        "snapshot": "orders",
        "outcome": "drift",
        "passed": false,
        "key": ["id"],
        "rows": {
          "before": 3, "after": 4, "added": 1, "removed": 0, "changed": 2, "within_tolerance": 0
        },
        "columns": [
          {
            "name": "amount",
            "rows_changed": 2,
            "largest_move": 4.5,
            "unit": null,
            "moves": [{"key": {"id": "17"}, "before": "10.0", "after": "14.5", "size": 4.5}]
          }
        ],
        "keys": {"added": [{"id": "1001"}], "removed": [], "changed": [{"id": "17"}, {"id": "42"}]},
        "findings": [
          {
            "kind": "added", "severity": "breaking", "column": "discount",
            "before": null, "after": "integer", "message": null
          }
        ]
      }
    ]
  }
  ```

  Every field is always there. `moves` and `keys` are null without `--show-values`, a count is null when
  it is unknown, and `rows` is null for a schema. `passed` is whether the exit code is 0, so `--strict`
  counts. `unit` is `s` for a timestamp. A move that is infinite is the string `Infinity`, since JSON has
  no such number. The output is ASCII, so that no terminal encoding breaks it. A new field or a new word
  in `kind`, `check` or `outcome` keeps the version; a field that goes or changes its meaning raises it.

### Phase 7 — The Lich King: suite and release

| Commit | Content |
|---|---|
| 1 | `icecrown verify`, `freeze` and `accept` with no argument run every snapshot in `icecrown.toml`; one combined report and exit code. |
| 2 | An end-to-end example project under `examples/`, exercised by a test under `tests/`. |
| 3 | Documentation pass on the site: quick start, user guide, the fingerprint spec and store-format reference, the compatibility promise, a comparison with related tools. |
| 4 | Release preparation: the v0.1.0 entry in `CHANGELOG.md`, version `0.1.0`, the workflow change that publishes the documentation site on GitHub Pages, the Status row of this phase set to "In review". |

Release steps, after the pull request merges, each by or with the owner: tag `v0.1.0` → the release
workflow builds and waits at the approval gate → the owner approves → PyPI publish with attestations and
the GitHub Release. The owner switches on GitHub Pages with the release. A follow-up commit then removes
the v0.1 section from this file.

Sign-off: the combined report's layout; the go / no-go for publishing v0.1.0 — a public release is
never made without the owner's explicit confirmation.

Decided (owner, 2026-12-23):

- **Where the documentation is published.** On GitHub Pages, switched on with the release, because the
  fingerprint is called a published specification and CI only keeps the built site as an artifact. Pages
  serves one site, so keeping the pages of an older version is extra work.

Decided (delegated, 2027-01-01):

- **Every snapshot runs.** Without a name, `verify`, `freeze` and `accept` take the snapshots in the order
  of the file. One that drifts or ends in an error stops none of the others. A file that is not valid
  still fails before anything runs, and Ctrl+C ends the run without a report; what was frozen or
  accepted until then stays.
- **The exit code** is the highest one that any snapshot gave. So 0 means that all match, and 1 that all
  were compared and at least one drifted. An error outranks drift, because it leaves a question open.
- **`freeze` without a name leaves a snapshot that has a baseline as it is**, says so, and counts it as
  success: freezing what is new is the reason to run it. With a name it stays an error.
- **A file without snapshots is an error** of these three commands (exit code 2). A gate that checks
  nothing must not pass.
- **The combined report** has one result for each snapshot, in the order of the file, and with more than
  one a summary. On the console the summary is the last line and names what did not pass:

  ```text
  orders: match. 1200 rows.
  ledger: drift. 1200 rows, as in the baseline.
    changed: amount
  customers: error, exit code 3.
  3 snapshots: 1 match, 1 drift (ledger), 1 error (customers).
  ```

  In Markdown it comes first, so that the cut at 60,000 characters never hides that one drifted:

  ```markdown
  ### 3 snapshots: 1 match, 1 drift, 1 error

  | Snapshot | Outcome |
  |---|---|
  | `orders` | match |
  | `ledger` | drift |
  | `customers` | error |
  ```

- **An error of one snapshot is a result of the combined report**, which is therefore written, also with
  `--output`. Its message goes to standard error with the name of the snapshot, as every error does, and
  into the Markdown and the JSON report. A run that names its snapshot still writes no report on an
  error. JSON has a new outcome, `error`, and a new field, `error`, with `exit_code` and `message`, null
  in every other result. Both are additions, so its version stays 1.
- **The flags** stay those of Phase 6, and there is no new Python API.
- **The documentation site is published by the release workflow**, from the tag and after the GitHub
  Release, so that it always describes the latest release. A pre-release leaves it as it is, and a push to
  `main` publishes nothing.

### After v0.1

Not planned in detail. Candidates, in no agreed order, each a codename from the table above: Valithria
Dreamwalker (writing a thawed table back to a source), Festergut and Rotface (drift and rot checks that
need no row-level baseline), Blood-Queen Lana'thel (lineage), Professor Putricide (fault injection),
Sindragosa (retention and a remote store), and further Gunship sources (polars, DuckDB). The owner picks
the v0.2 scope when v0.1 is tagged.

A note for Sindragosa, not a plan: accepted states kept under a label. The hazards to settle first:

- each entry needs one exclusive step that creates it, so that two runs cannot both succeed;
- a foreign folder among the entries must not hide the good ones;
- the ignore rule for frozen copies has to apply also when the folder existed before;
- "the same state" has to be defined, as equal fingerprints or as equal values;
- a label lengthens every path, and Windows limits their length;
- a time comes only from the caller, never from the clock.
