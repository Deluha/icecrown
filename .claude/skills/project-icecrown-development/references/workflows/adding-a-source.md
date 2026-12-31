# Adding a source

A source turns a reference into an Arrow table (Gunship Battle). Its adapter is one private module
with one function, `read(target, request) -> pyarrow.Table`:

- `target` is the path to read, already resolved, without the name of the source in front of it. A source
  that the registry marks with `has_tables` also gets the name of a table, as a string.
- `request` is the `Request` of `_sources/__init__.py`: the declared types, whether the row order counts,
  and the name of the environment variable that holds a URL.
- It raises `SourceError` for what it cannot read, `ConfigError` for a missing extra or environment
  variable, and `UnsupportedDataError` for a type that it cannot represent. Wrap or drop the original
  error as in [conventions.md](../conventions.md#error-handling).

1. **Ask first** if the source needs a new runtime dependency; an optional extra is the default.
2. Read the source registry and one existing adapter in `src/icecrown/_sources/`
   ([architecture.md](../architecture.md#module-map)).
3. Add one module, `_sources/_<name>.py`, and register its name and suffix in the registry
   (R1); never branch on a source name elsewhere.
4. Import an optional dependency lazily; a missing extra raises an error naming the extra
   ([conventions.md](../conventions.md#module-layout)).
5. Map every native type to a logical type, or refuse it with a clear error. The fingerprint must not
   depend on the source: add a test that the same logical data through this source and through Arrow
   gives the same fingerprint.
6. A file source reads through an opened local file or an explicit `pyarrow.fs.LocalFileSystem`,
   never a string that pyarrow would resolve; a reference with a URI
   scheme (`s3://`, `gs://`, `hdfs://`) is refused, so no source reaches the network (R5).
7. Tests are offline (R5): files under `tmp_path`, SQLite databases, synthetic result sets.
   The one exception is the opt-in PostgreSQL job, `ci-postgres.yml`, which is never part of the
   `CI gate`: a test that needs the real server goes to `tests/postgres/`
   ([qa-and-ci.md](../qa-and-ci.md#tests)).
8. Document the source and its options under `docs/` and add a changelog entry (R7).
9. Run [the verify command](../qa-and-ci.md#verify), then the `reviewer`.
