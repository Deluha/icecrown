"""The reports: one model of a result, and the forms that it is shown in."""

from icecrown._reports._console import as_console
from icecrown._reports._json import as_json
from icecrown._reports._markdown import as_markdown
from icecrown._reports._model import Report, report_of

__all__ = ["Report", "as_console", "as_json", "as_markdown", "report_of"]
