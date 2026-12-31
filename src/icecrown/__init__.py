"""Project Icecrown: snapshot testing for tabular data.

Freeze a dataset's fingerprint, verify it on every run or pull request, and see which columns and
rows changed. Naming the values that moved is planned.
"""

from importlib.metadata import version as _version

from icecrown._errors import (
    BaselineExistsError,
    BaselineFormatError,
    BaselineNotFoundError,
    ConfigError,
    DeclaredSchemaError,
    FrozenCopyError,
    IcecrownError,
    OptionError,
    SnapshotNameError,
    SourceError,
    UnsupportedDataError,
)
from icecrown._findings import Finding, FindingKind, Severity
from icecrown._gate import VerifyResult, accept, freeze, verify
from icecrown._row_diff import TableDiff, diff
from icecrown._schema_diff import SchemaDiff, diff_schema
from icecrown._soul import CaptureOptions, Column, Soul

__version__: str = _version("icecrown")
"""The installed version of the package, read from its distribution metadata."""

__all__ = [
    "BaselineExistsError",
    "BaselineFormatError",
    "BaselineNotFoundError",
    "CaptureOptions",
    "Column",
    "ConfigError",
    "DeclaredSchemaError",
    "Finding",
    "FindingKind",
    "FrozenCopyError",
    "IcecrownError",
    "OptionError",
    "SchemaDiff",
    "Severity",
    "SnapshotNameError",
    "Soul",
    "SourceError",
    "TableDiff",
    "UnsupportedDataError",
    "VerifyResult",
    "__version__",
    "accept",
    "diff",
    "diff_schema",
    "freeze",
    "verify",
]
