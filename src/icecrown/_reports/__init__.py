"""The reports: one model of a result, and the forms that one or several are shown in."""

from icecrown._reports._console import as_console, error_line
from icecrown._reports._json import as_json
from icecrown._reports._markdown import as_markdown
from icecrown._reports._model import Report, error_report, report_of, summary

__all__ = [
    "Report",
    "as_console",
    "as_json",
    "as_markdown",
    "error_line",
    "error_report",
    "report_of",
    "summary",
]
