"""The JSON report. Its form is the published one, `docs/reference/json-report.md`."""

from __future__ import annotations

import json
import math
from dataclasses import asdict
from typing import TYPE_CHECKING, Any

from icecrown import __version__
from icecrown._findings import sentence
from icecrown._reports._values import first_keys, value_text
from icecrown._value_diff import unit_of
from icecrown._versions import REPORT_SCHEMA_VERSION

if TYPE_CHECKING:
    from collections.abc import Sequence

    import pyarrow as pa

    from icecrown._reports._model import Report
    from icecrown._value_diff import ColumnChange, Move

_MOST_KEYS = 100


def as_json(reports: Sequence[Report], *, values: bool) -> str:
    """Return the JSON form of reports, in ASCII so that no encoding of a terminal breaks it.

    Args:
        reports: The reports.
        values: Whether it shows keys and other cell values.
    """
    data = {
        "schema_version": REPORT_SCHEMA_VERSION,
        "icecrown_version": __version__,
        "passed": all(report.passed for report in reports),
        "values_shown": values,
        "results": [_result(report, values=values) for report in reports],
    }
    return json.dumps(data, ensure_ascii=True, allow_nan=False, indent=2)


def _result(report: Report, *, values: bool) -> dict[str, Any]:
    return {
        "check": report.check,
        "snapshot": report.snapshot,
        "outcome": report.outcome,
        "passed": report.passed,
        "error": asdict(report.error) if report.error else None,
        "key": report.key,
        "rows": asdict(report.rows) if report.rows else None,
        "columns": [_column(change, report.key, values=values) for change in report.columns],
        "keys": _keys(report) if values else None,
        "findings": [
            {
                "kind": finding.kind,
                "severity": finding.severity,
                "column": finding.column,
                "before": finding.before,
                "after": finding.after,
                "message": sentence(finding),
            }
            for finding in report.findings
        ],
    }


def _column(change: ColumnChange, key: Sequence[str], *, values: bool) -> dict[str, Any]:
    return {
        "name": change.column,
        "rows_changed": change.count,
        "largest_move": _size(change.moves[0].size),
        "unit": unit_of(change),
        "moves": [_move(move, key) for move in change.moves] if values else None,
    }


def _move(move: Move, key: Sequence[str]) -> dict[str, Any]:
    return {
        "key": _key(key, move.key),
        "before": value_text(move.before),
        "after": value_text(move.after),
        "size": _size(move.size),
    }


def _keys(report: Report) -> dict[str, Any] | None:
    """Return the first keys of each kind of row, or None if no key matched the rows."""
    tables = {"added": report.added, "removed": report.removed, "changed": report.changed}
    lists = {
        kind: [_key(report.key, key) for key in first_keys(keys, _MOST_KEYS)]
        for kind, keys in tables.items()
        if keys is not None
    }
    return lists or None


def _key(names: Sequence[str], key: Sequence[pa.Scalar]) -> dict[str, str | None]:
    return dict(zip(names, map(value_text, key), strict=True))


def _size(size: float | None) -> float | str | None:
    # JSON has no number for it, and it is never negative.
    return "Infinity" if size == math.inf else size
