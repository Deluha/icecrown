"""The flags of `icecrown diff`: how those for the rows are read, and which go together."""

from __future__ import annotations

import argparse
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any

from icecrown._errors import OptionError
from icecrown._soul import CaptureOptions
from icecrown._value_diff import Tolerance

if TYPE_CHECKING:
    from collections.abc import Callable

# Each flag, by the attribute that argparse gives its value.
_ROW_FLAGS = {
    "key": "--key",
    "absolute_tolerance": "--absolute-tolerance",
    "relative_tolerance": "--relative-tolerance",
    "rounding": "--rounding",
    "nan_is_value": "--nan-is-value",
}


class ByColumn(argparse.Action):
    """Collect the values of a repeated flag by their column, each column once."""

    def __call__(
        self,
        parser: argparse.ArgumentParser,  # noqa: ARG002  # what argparse passes
        namespace: argparse.Namespace,
        values: Any,
        option_string: str | None = None,  # noqa: ARG002
    ) -> None:
        """Add a pair of a column and its value to those that were given before."""
        column, value = values
        found = getattr(namespace, self.dest) or {}
        if column in found:
            raise argparse.ArgumentError(self, f"the column {column!r} is given twice")
        setattr(namespace, self.dest, {**found, column: value})


def absolute_tolerance(text: str) -> tuple[str, Decimal]:
    """Read `COLUMN=NUMBER`, an absolute tolerance."""
    column, number = _split(text, Decimal, "COLUMN=NUMBER, such as amount=0.01")
    _check(Tolerance, absolute=number)
    return column, number


def relative_tolerance(text: str) -> tuple[str, Decimal]:
    """Read `COLUMN=NUMBER`, a relative tolerance."""
    column, number = _split(text, Decimal, "COLUMN=NUMBER, such as rate=0.001")
    _check(Tolerance, relative=number)
    return column, number


def places(text: str) -> tuple[str, int]:
    """Read `COLUMN=PLACES`, the decimal places to round a column to."""
    column, number = _split(text, int, "COLUMN=PLACES, such as amount=2")
    _check(CaptureOptions, rounding={column: number})
    return column, number


def _split(text: str, read: Callable[[str], Any], form: str) -> tuple[str, Any]:
    # At the last one, because the name of a column can hold the sign, and a number cannot.
    column, sign, number = text.rpartition("=")
    try:
        if sign:
            return column, read(number)
    except (InvalidOperation, ValueError):
        pass  # Not a number is the same mistake as no sign, so both get the message below.
    msg = f"{text!r} is not of the form {form}"
    raise argparse.ArgumentTypeError(msg)


def _check(option: Callable[..., object], **given: object) -> None:
    """Refuse what the option refuses, as an error that argparse puts the flag in front of."""
    try:
        option(**given)
    except OptionError as err:
        raise argparse.ArgumentTypeError(str(err)) from err


def misplaced(args: argparse.Namespace, *, config_given: bool) -> str | None:
    """Return what is wrong with the arguments of `diff` together, or None."""
    if args.after is not None and config_given:
        return "--config goes with the name of a snapshot, not with two references"
    given = ", ".join(flag for name, flag in _ROW_FLAGS.items() if getattr(args, name))
    if given and args.after is None:
        return f"{given}: only for two references; for a snapshot, icecrown.toml declares these"
    if given and args.schema:
        return f"{given}: not with --schema, which compares no rows"
    if args.show_values and args.schema:
        return "--show-values: not with --schema, which reads no values to show"
    return None


def row_options(args: argparse.Namespace) -> dict[str, Any] | None:
    """Return the options of `diff` that the flags give, or None to compare the schemas alone."""
    if args.schema:
        return None
    absolute, relative = args.absolute_tolerance or {}, args.relative_tolerance or {}
    return {
        "key": args.key,
        "tolerances": {
            column: Tolerance(absolute=absolute.get(column, 0), relative=relative.get(column, 0))
            for column in {**absolute, **relative}
        },
        "rounding": args.rounding,
        "nan_is_null": False if args.nan_is_value else None,
    }
